---
name: bench-debugging-playbook
description: >
  Symptom-to-triage playbook for debugging the applied LLM benchmark (bench/).
  Use when a run misbehaves: extracted code is empty or mangled, the judge
  gives a wrong verdict, HTTP 429 / rate-limit storms, hangs or endless
  generation, every attempt errors instantly, tasks missing from list-tasks,
  SQLite "database is locked", the web UI stops updating (SSE), sandbox /
  docker / podman container failures, framework_tests failing, or
  pause/resume/task-sync acting strangely. Contains verified module paths,
  timeout and backoff constants, discriminating experiments that isolate a
  fault without a real benchmark run, and a log-reading guide.
---

# Bench debugging playbook

A symptom -> first-command -> interpretation runbook for this repo's real
failure modes. Every module path, function name, and constant below was read
from the code (date-stamped in "Provenance and maintenance").

**Hard rules (from CLAUDE.md — non-negotiable):**

- **Never run a real benchmark to test a fix.** Real runs need a GPU server
  and hours. Debug with the `dummy` model (`bench/llm/dummy.py`) and
  `framework_tests/` (`timeout 120 python3 -m pytest framework_tests/ -q`,
  runs in ~6 s).
- LLM-generated code executes **only** inside the docker/podman sandbox
  (`bench/core/sandbox.py`). Never add a host-execution path while "fixing"
  a sandbox problem.
- Node classes are immutable config; all mutable per-attempt state lives in
  `bench/core/context.py:Context`. Any fix that adds mutable state to a Node
  reintroduces the concurrency races this rewrite exists to kill.
- Results DB: `results/bench.db` (SQLite, WAL). Open it **read-only** from
  external tools (recipe E4 below).

## When NOT to use this skill

| You actually want to… | Use instead |
|---|---|
| Understand *why* a trap exists — the full commit-by-commit history | `bench-failure-archaeology` |
| Make a change safely (tests, review gates, what's frozen) | `bench-change-control` |
| Check an architectural invariant before refactoring | `bench-architecture-contract` |
| Look up config keys, flags, hparams | `bench-config-and-flags` |
| Set up the environment, deps, Docker image | `bench-build-and-env` |
| Start/operate a real run (GPU host) | `bench-run-and-operate` |
| Run SQL/scripts to *measure* results | `bench-diagnostics-and-tooling` |
| Write or fix a task definition | `bench-task-authoring` |
| Validate task quality at scale | `bench-validation-and-qa` |

## Vocabulary (defined once)

- **Task** — a module in `tasks/` exporting `DESCRIPTION`, `TAGS`, and one or
  more `Test*` attributes bound to a **pipeline** (a tree of `Node` objects
  chained with `>>`, `&`, `|`, `~`; see `bench/core/nodes.py`).
- **Attempt** — one execution of one task's pipeline for one run. A run has
  `attempts` attempts per task (pass@k). DB row in `attempts` table.
- **Step** — one recorded node execution inside an attempt (`steps` table;
  `kind` is one of `llm | extract | run | eval | setup | logic | job`).
- **Candidate fan-out** — extractors `yield` several plausible outputs
  (best-first); `ThenNode` tries the rest of the pipeline on each until one
  path yields truthy (`run_pipeline` in `bench/core/nodes.py`).
- **Judge / eval model** — a second model used by `LLMRun(llm=EVAL_LLM)` to
  grade free-form answers. Configured as `defaults.eval_model` in
  `config.yaml`; `null` means the model grades itself (the UI warns).
- **Fingerprint** — `sha256(source file)[:16]` of a task module
  (`bench/registry.py:_fingerprint_source`), stored per attempt; **task
  sync** (`Runner.sync_run`) compares stored vs current fingerprints to
  re-run only changed tasks.
- **Sandbox** — one docker/podman container per attempt
  (`bench/core/sandbox.py:Sandbox`), torn down after the attempt.

## 1. Master symptom table

Work top-down: run the first command, read the interpretation, branch.

| # | Symptom | First command (repo root) | Interpretation -> next branch |
|---|---------|---------------------------|------------------------------|
| a | **Extracted code empty / wrong / mangled** | Recipe **E1** — call `extract_code_candidates` on the raw LLM text (get it from the `llm`-kind step, recipe E4) | Candidates list empty -> the reply had no fenced block and failed the unfenced heuristics (`_looks_like_code_line` / `_looks_like_prose_line` in `bench/core/extract.py`); check for exotic fences or thinking tags `strip_thinking` doesn't know. Candidates present but wrong one won -> inspect `ExtractCode._score` / `_is_valid` in `bench/core/nodes.py` (python candidates must `ast.parse`). A step named `ExtractCode(fallback)` means heuristics failed and the **eval model** was asked to isolate the code — judge-model outages corrupt extraction here. See Trap 1. |
| b | **Judge gives wrong verdict** | Recipe E4: read the judge step (`kind='llm'`, node `LLM[eval]`) — check `input_text` for the exact prompt sent | `<A>` in the check prompt is replaced with the student answer, and for `EVAL_LLM` a "Student answer (verbatim)" + "Extracted final answer candidate" block is appended (`_augment_judge_prompt` / `_format_judge_context`, `bench/core/nodes.py`). Wrong final-answer candidate -> test `extract_final_answer` (recipe E1; it takes the **last** "answer:" / "final answer:" match). No `LLM[eval]` step at all -> `eval_model` is null and the run self-judged (check `/api/state` warnings). Fix judge prompts in the task file, not the extractor. |
| c | **HTTP 429 / rate limiting** | `grep -n "backing off" <server log>` or watch stderr | `bench/llm/client.py`: full-jitter exponential backoff — `RETRY_BASE=2.0` s, `RETRY_CAP=120.0` s, `MAX_RETRIES=8` (total 9 tries), delay = `uniform(0, min(2*2^n, 120))`, honors `Retry-After`. Retryable statuses: 408, 409, 425, 429, 500, 502, 503, 504. Log line: `LLM overloaded (429) (try N/9), backing off Xs`. Persistent 429 -> lower run concurrency live (`PATCH /api/runs/{id}` with `{"concurrency": N}` or the UI slider); the change applies without restart (`Runner.set_concurrency`, cap `MAX_WORKERS=32`). After 9 failures the attempt errors with `LLM request failed after 9 attempts`. |
| d | **Hang / endless generation / timeout** | Recipe E4: find the attempt's last step and its `created_at`; check which node it's stuck after | Know the ceilings: LLM HTTP timeout `DEFAULT_TIMEOUT=1800` s (connect 30 s, per-model `timeout:` in config.yaml) — a "hung" LLM call can legitimately sit 30 min; sandbox exec `EXEC_TIMEOUT=90` s (output gets `[timeout: command exceeded 90s and was killed]` appended); container setup `SETUP_TIMEOUT=60` s; `UntilDone` loop cap `MAX_ITERATIONS=100`; agent loop `DEFAULT_MAX_TURNS=18`. Thinking models burning the whole budget on reasoning -> empty `content`; the client falls back to `reasoning_content` (`client.py`, in `chat()`). See Trap 3. Stuck run with no progress at all -> check dispatcher liveness via `GET /api/runs/{id}` -> `live.dispatcher_alive`. |
| e | **All attempts error instantly** | Read the run's log event / server log for `Model setup failed:` | `Runner._build_models` raises before any attempt starts; the run flips to `paused` and publishes `Model setup failed: …`. Usual causes: `model 'NAME' not found in config.yaml` (name in the run != `models[].name`), bad `api_base` (then every attempt errors with connection errors after retries instead). Ad-hoc models are allowed as `name@http://host:port/v1`. Non-200/non-retryable HTTP (401/404) raises `LLMError: HTTP …` immediately — check `api_key` and `model:` id. Verify config parses: `python3 -c "from bench.config import load_config; c=load_config(); print(c.model_names(), c.defaults)"`. |
| f | **Task not discovered / "module errors"** | `python3 -m bench list-tasks` (errors print to **stderr**; registry line logs `Registry: N tasks from tasks (M module errors)`) | A broken task module never kills discovery — it lands in `Registry.errors` (`bench/registry.py:load`, warning `Task module tasks.X failed to import: …`) and shows in the UI via `/api/state.task_errors`. Zero errors but task still missing -> the module must define a module-level `Test*` attribute that **is a `Node` instance** (plain functions/classes are ignored), and modules starting with `_` are skipped. Filter misses -> `Registry.select` matches full name `module.TestAttr` or bare module name, and tags must intersect `TAGS`. |
| g | **SQLite "database is locked" / WAL weirdness** | `python3 -c "import sqlite3; c=sqlite3.connect('file:results/bench.db?mode=ro', uri=True); print(c.execute('PRAGMA journal_mode').fetchone())"` | `bench/store.py` uses WAL + per-thread connections (`connect(timeout=30)`, `synchronous=NORMAL`). Locking almost always means an **external writer**: a second server on the same DB, or a CLI/tool that opened the DB read-write. Always open external connections with `mode=ro` (recipe E4). `bench.db-wal` / `bench.db-shm` sitting next to the DB is normal WAL operation, not corruption; don't delete them while the server runs. Attempts stuck in `running` after a crash are healed at next boot by `Store.mark_interrupted` (running->interrupted, run->paused). |
| h | **UI not updating / SSE dead** | `curl -N 'http://127.0.0.1:8123/api/events'` — expect `retry: 2000` then `: keepalive` every 15 s | Event path: worker threads -> `EventBus.publish` -> `loop.call_soon_threadsafe` -> per-subscriber `asyncio.Queue(maxsize=2000)` -> `/api/events` SSE (`bench/web/app.py`, `bench/events.py`). Queue full -> events are **silently dropped** ("slow consumer: drop; UI reconciles via REST") — the run state is still correct in the DB; refresh / `GET /api/runs/{id}` is ground truth. No keepalives at all -> the request never reached the app (proxy buffering — note `X-Accel-Buffering: no` header — or wrong port). Events flowing but UI frozen -> front-end issue in `bench/web/static/index.html`, not the backend. |
| i | **Sandbox container failures** | `podman info` and `docker info`; then `docker images -q llm-benchmark-image` (or podman) | `detect_backend` (`bench/core/sandbox.py`) probes **podman first, then docker** when `sandbox.backend: auto`, requiring `<backend> info` to exit 0 within 20 s — a daemon that's installed-but-down is skipped. Both dead -> `SandboxError: No working container backend found…`. Missing image -> `ensure_image` auto-builds from the repo `Dockerfile` (one-time, logged `Image … not found — building …`); build failure surfaces as `Image build failed:` with stderr tail. One container per attempt: leaked containers after a crash come from the async `rm -f` in `Sandbox.stop`; clean with `docker ps -a | grep llm-benchmark`. Tasks needing a sandbox are marked with the whale icon in `list-tasks` (`requires_sandbox` walks the pipeline for exec-node types). |
| j | **framework_tests failing** | `timeout 120 python3 -m pytest framework_tests/ -q` | **Known environmental signature** (mounted/sandboxed checkouts): exactly 6 failures, all `OSError: could not get source code` raised from `inspect.py` (`inspect.getsource`) — 4 in `test_agent.py`, 1 in `test_agent_edge.py`, 1 in `test_nodes.py::test_setup_and_pyevaluator`. Cause: `inspect.getsource` on functions defined in test files fails on this mount; on a normal dev checkout all 127 pass. If your failures match that exact signature and count, they're environmental — ignore. Any **other** failure is real: the suite uses only `DummyModel` + `FakeSandbox` (`framework_tests/fakes.py`), no GPU/docker, so it reproduces deterministically. Narrow with recipe E3. |
| k | **Pause/resume/task-sync surprises** | `curl http://127.0.0.1:8123/api/runs/{id}` — read `run.status` + `live` | State machine (`bench/runner.py`): `pause` lets in-flight attempts finish (`pausing` -> `paused`); `resume` == `start` (dispatcher re-reads the queue — completed attempts are never re-run); `stop` marks queued attempts `skipped` ("run stopped"); `force-stop` sets `abort_event` -> `AttemptAborted` at the next node boundary -> attempt `interrupted` and **re-queued** on the next dispatch (`queued_attempts` includes `interrupted`). Sync (`POST /api/runs/{id}/sync`): refuses while `running`/`pausing` ("pause the run before syncing tasks"); reloads the registry first; added tasks get new attempts, changed fingerprints requeue that task (steps wiped), removed tasks are deleted, legacy empty fingerprints are stamped **without** re-running. A `completed` run reopens to `paused` after a sync that changed something — that's by design, hit Resume. |

## 2. The traps (historically expensive)

Full chronicles with diffs live in `bench-failure-archaeology` — these are the
one-paragraph field guides.

**Trap 1 — Extraction regex wars** (`ea23c0e`, `67300dc`, `d381258`).
The costliest failure class in this project's history: extraction regexes
tuned for one model's markdown quietly mis-scored every other model — grading
formatting, not ability. `ea23c0e` fixed extraction robustness, `67300dc`
fixed an extractor that destroyed Python indentation (extracted code failed
`ast.parse` and silently failed the task), `d381258` hardened extraction and
judge evaluation together. The v2 armistice: `extract.py` yields **ranked
candidates** and the pipeline fans out over all of them; the LLM fallback
only fires when zero candidates validate. Debug rule: never "just tweak the
regex" — reproduce with recipe E1, add a case to
`framework_tests/test_extract*.py`, and confirm all 37 extraction tests still
pass.

**Trap 2 — Parallel scheduling & logging races** (`ea23c0e`, `991dc72`).
Legacy parallel runs corrupted shared state and produced interleaved status
logging nobody could read; `ea23c0e` fixed parallel scheduling and `991dc72`
had to strip noisy parallel status logging. v2's structural answer: immutable
Nodes + per-attempt `Context`, wave-based dispatch (`Runner._dispatch` drains
each wave before re-reading the queue, avoiding double-submission), and
per-thread SQLite connections. Debug rule: if a concurrency bug appears, look
for mutable state that leaked onto a Node or a module global — don't add
locks around symptoms.

**Trap 3 — Endless generation** (`b95801b`, legacy-era; hardened again in
`b475e9d`, also legacy-era). Thinking models generated unboundedly or spent
the entire token budget on reasoning and returned empty `content`; runs
"hung" for hours. `b95801b` ("Try to fix endless generation") was the first
attempt; `b475e9d` raised max_tokens 16384->65536, raised the hang-detect
threshold 120 s->600 s (LLM calls routinely take minutes — aggressive hang
detection caused false kills), and added `reasoning_content` stream parsing.
v2 carries the lessons: 1800 s client timeout, the `reasoning_content`
fallback in `client.py`, `strip_thinking` before every extraction, and
per-model `max_tokens` via `hparams`. Debug rule: before calling something a
hang, check it against the actual ceilings in symptom row (d).

**Trap 4 — Thinking-token handling & the deep-merge bug** (`88632a9`).
The thinking-mode toggle must set
`extra_body.chat_template_kwargs.enable_thinking` **without wiping sibling
keys** (e.g. a configured `thinking_budget`); a naive `dict.update` does
exactly that. Hence `_deep_merge` in `bench/runner.py` (dicts merge
recursively, scalars replace), used for both the thinking override and
per-run `hparams_override`. Related: `strip_thinking`
(`bench/core/extract.py`) knows `<think>`, `<thinking>`, `<seed:think>`,
`<reasoning>`, Harmony `<|channel|>analysis` blocks, and unclosed-tag
truncation. A new model family with a new reasoning wrapper shows up as
symptom (a) — extend `strip_thinking`, with a test.

## 3. Discriminating experiments (no real run needed)

All snippets verified working in this repo (see Provenance). Run from repo
root.

**E1 — Run the real extractor on captured text** (isolates extraction from
everything else):

~~~bash
python3 - <<'EOF'
from bench.core.extract import extract_code_candidates, extract_final_answer, strip_thinking
text = """Here is my solution:

```python
def add(a, b):
    return a + b
```

Hope that helps!"""
print(extract_code_candidates(text, lang="python"))
# -> ['def add(a, b):\n    return a + b']
print(extract_final_answer("Some reasoning...\nFinal answer: **42**"))  # -> 42
print(repr(strip_thinking("<think>secret plan</think>hello")))          # -> 'hello'
EOF
~~~

Paste the *actual* model output (from the `llm` step's `output_text`, E4) in
place of `text`. Empty list = extraction bug or a genuinely codeless reply;
non-empty but wrong first item = ranking (`ExtractCode._score`) territory.

**E2 — Run a whole pipeline in-process with the dummy model** (isolates
pipeline logic from network, sandbox, DB, and web):

~~~bash
python3 - <<'EOF'
from bench.core.context import Context
from bench.core.nodes import run_pipeline, LLMRun, ExtractCode, SubstringEvaluator
from bench.llm.dummy import DummyModel
model = DummyModel(script={"hello": "```python\nprint('hello world')\n```"})
ctx = Context(model=model, on_step=lambda s: print(f"[{s.kind}] {s.node} ok={s.ok}"))
pipe = LLMRun("Say hello") >> ExtractCode(lang="python") >> SubstringEvaluator("print")
print(run_pipeline(pipe, ctx))   # -> (True, True)
EOF
~~~

`DummyModel(script={...})` matches keys as substrings of the prompt and
returns the pinned response — pin the exact pathological output you're
chasing. For sandbox nodes, pass `framework_tests.fakes.FakeSandbox()` as
`Context(sandbox=...)` (executes locally in a temp dir — trusted code only).
To reproduce a real task's pipeline:
`from bench.registry import Registry;
t = Registry().load().get("module_name.TestX"); run_pipeline(t.pipeline, ctx)`.

**E3 — Targeted framework test** (locks the fix in):

~~~bash
timeout 120 python3 -m pytest framework_tests/test_extract.py framework_tests/test_extract_edge.py -q
# verified: 37 passed in <1s
~~~

Files map cleanly to subsystems: `test_extract*` (extraction), `test_client`
+ `test_retry` (LLM client/backoff), `test_runner*` + `test_sync`
(dispatch/pause/sync), `test_store` (DB), `test_nodes` (pipeline),
`test_agent*` (agent loop), `test_config` (config loading). Add your
regression case to the matching file.

**E4 — Query attempt steps in the DB read-only** (what actually happened,
step by step):

~~~bash
python3 - <<'EOF'
import sqlite3
ATTEMPT_ID = 1  # set me; find ids via: SELECT id, task, idx, status, detail FROM attempts WHERE run_id=?
conn = sqlite3.connect("file:results/bench.db?mode=ro", uri=True)
conn.row_factory = sqlite3.Row
for r in conn.execute("""
    SELECT s.idx, s.kind, s.node, s.ok, substr(s.output_text,1,120) AS out
    FROM steps s WHERE s.attempt_id = ? ORDER BY s.idx""", (ATTEMPT_ID,)):
    print(dict(r))
EOF
~~~

`mode=ro` guarantees you can't cause row (g)'s lock errors. Note
`output_text` is clipped at `MAX_TEXT=400_000` chars per field
(`bench/store.py`). Ready-made analysis queries live in
`bench-diagnostics-and-tooling` — don't reinvent them here.

**E5 — Confirm live backoff/timeout constants** (drift check before quoting
them in a diagnosis):

~~~bash
python3 -c "from bench.llm.client import RETRY_BASE, RETRY_CAP, MAX_RETRIES, DEFAULT_TIMEOUT, RETRYABLE_STATUS; print(RETRY_BASE, RETRY_CAP, MAX_RETRIES, DEFAULT_TIMEOUT, sorted(RETRYABLE_STATUS))"
# verified: 2.0 120.0 8 1800 [408, 409, 425, 429, 500, 502, 503, 504]
~~~

## 4. Log-reading guide

**Where logs come from.** `bench/__main__.py:main` calls
`logging.basicConfig(level=INFO, format="%(asctime)s %(levelname)-7s
%(name)s: %(message)s")`; `-v/--verbose` switches to DEBUG. Every module logs
under its dotted name (`bench.registry`, `bench.runner`, `bench.llm.client`,
`bench.core.sandbox`, `bench.web.app`). Under `serve`, uvicorn's own logging
is set to `warning`, so what you see is almost entirely bench's. There is no
log file — logs go to the console; the durable record is the steps table
(E4).

**A healthy run, in log lines:**

~~~
... INFO    bench.registry: Registry: 152 tasks from tasks (0 module errors)
... INFO    bench.web.app: Marked 3 in-flight attempts as interrupted from previous session   (only after a restart)
(quiet while attempts execute — per-step data goes to the DB/SSE, not the log)
~~~

**Pathological lines and what they mean:**

| Log line (pattern) | Meaning | Go to |
|---|---|---|
| `Task module tasks.X failed to import: …` | task excluded from registry | row (f) |
| `LLM overloaded (429) (try N/9), backing off Xs` | backoff working as designed; worry only if it reaches 9/9 | row (c) |
| `LLM connection error (try N/9), retrying in Xs: …` | endpoint down/unreachable; all attempts will stall then error | row (e) |
| `run N: model setup failed` + event `Model setup failed: …` | run paused before any attempt; config problem | row (e) |
| `attempt N crashed the worker` | exception escaped `_run_attempt_inner` — a framework bug, not a task failure; stack trace follows | file it with the trace |
| `Image llm-benchmark-image not found — building from …` | first-run image build (minutes); not an error unless followed by `Image build failed:` | row (i) |
| `sandbox started: <id> (podman)` (DEBUG only) | backend detection result — needs `-v` | row (i) |

Absence of evidence: a *silent* console with a stuck UI means check SSE (row
h) and dispatcher liveness (`GET /api/runs/{id}` -> `live`), in that order —
the DB is always the ground truth.

## Provenance and maintenance

Verified 2026-07-03 against this checkout (HEAD `88632a9`) by reading
`bench/core/extract.py`, `bench/core/nodes.py`, `bench/core/context.py`,
`bench/core/sandbox.py`, `bench/core/agent.py`, `bench/llm/client.py`,
`bench/llm/dummy.py`, `bench/runner.py`, `bench/store.py`,
`bench/registry.py`, `bench/config.py`, `bench/events.py`,
`bench/web/app.py`, `bench/__main__.py`, and by executing recipes E1–E5.
Environment note: in the sandboxed mount used for verification,
`framework_tests` showed the known environmental signature (6 failed / 121
passed, all `OSError: could not get source code`); all 127 pass on a normal
checkout.

Re-verify drift-prone facts before trusting them:

- Task/registry counts: `python3 -m bench list-tasks 2>&1 | grep Registry` (was: 152 tasks, 0 module errors)
- Backoff/timeout constants: recipe E5 one-liner (was: 2.0 / 120.0 / 8 / 1800)
- Sandbox timeouts: `grep -n "EXEC_TIMEOUT\|SETUP_TIMEOUT" bench/core/sandbox.py` (was: 90 / 60)
- Runner constants: `grep -n "MAX_WORKERS\|STEP_PREVIEW" bench/runner.py` (was: 32 / 600)
- Agent loop: `grep -n "DEFAULT_MAX_TURNS\|OBS_LIMIT" bench/core/agent.py` (was: 18 / 6000)
- Test suite size/signature: `timeout 120 python3 -m pytest framework_tests/ -q 2>&1 | tail -1` (was: 127 tests total)
- Extractor candidate cap: `grep -n "MAX_CANDIDATES" bench/core/extract.py` (was: 6)
