---
name: bench-architecture-contract
description: >
  Architecture contract for the v2 benchmark engine in bench/ — the system map
  (registry, runner, store, sandbox, EventBus, web), the load-bearing design
  decisions and why they were made, the invariants that must hold (immutable
  Node config vs mutable Context, sandbox-only code execution, SQLite WAL
  per-thread connections, task fingerprinting, pass@k semantics, frozen
  legacy/), and the known weak points. Load this before changing anything in
  bench/, before reviewing a bench/ diff, when asked "how does the runner /
  pipeline / store / SSE work", "is it safe to change X", "why is there no
  cache", or when orienting a new engineer or agent to the codebase.
---

# bench-architecture-contract

The contract for `bench/` — what the engine is, which decisions are
load-bearing, which invariants keep concurrent runs safe, and where the design
is honestly weak. Everything below was read from source on 2026-07-03; every
constant cites its file.

Jargon used once, defined once:

- **Task**: a module in `tasks/` exporting `DESCRIPTION`, `TAGS`, and one or
  more `Test*` attributes bound to a Node pipeline (`bench/registry.py`).
- **Node**: an immutable pipeline stage (`bench/core/nodes.py:Node`); pipelines
  are built with `>>`, `&`, `|`, `~`.
- **Attempt**: one execution of one task's pipeline for a run; a run holds
  `attempts` attempts per task (rows in the `attempts` table).
- **Step**: one recorded node action inside an attempt (row in `steps`).
- **Context**: the per-attempt mutable state object
  (`bench/core/context.py:Context`).
- **Sandbox**: one docker/podman container per attempt
  (`bench/core/sandbox.py:Sandbox`).

## When NOT to use this skill

This skill explains *what must stay true and why*. It deliberately does not
duplicate its siblings:

- Changing code and passing the gates → `bench-change-control`.
- Diagnosing a failing run/attempt → `bench-debugging-playbook`,
  `bench-diagnostics-and-tooling`.
- The incidents behind these rules → `bench-failure-archaeology`.
- Config keys and flags (`config.yaml`, model specs, hparams) →
  `bench-config-and-flags`.
- Writing/editing task files and DSL usage from the task side →
  `bench-task-authoring`.
- Install, deps, docker image, environment → `bench-build-and-env`.
- Starting/operating runs → `bench-run-and-operate`.
- Test strategy and QA → `bench-validation-and-qa`.
- Scoring philosophy, judge design, eval theory → `llm-eval-reference`,
  `bench-positioning-and-reproducibility`.
- Analyzing results → `bench-analysis-toolkit`.

## 1. System map

| Module | Responsibility | Key classes / functions |
|---|---|---|
| `bench/__main__.py` | CLI: `serve`, `run` (headless), `list-tasks` | `main()` |
| `bench/config.py` | Load `config.yaml`, legacy-format migration | `Config`, `SandboxConfig`, `Defaults`, `load_config()` |
| `bench/registry.py` | Discover tasks in `tasks/`, fingerprint sources | `Registry.load()`, `Registry.select()`, `TaskDef`, `_fingerprint_source()` |
| `bench/dsl.py` | Star-import surface for task files + test-builder helpers | `make_python_test`, `make_swift_test`, `make_c_test`, re-exports of all nodes |
| `bench/core/nodes.py` | The pipeline DSL: combinators, LLM/extract/run/eval nodes, pipeline entry | `Node`, `ThenNode`, `LLMRun`, `ExtractCode`, `PythonRun`..., `run_pipeline()`, `requires_sandbox()`, `requires_vision()` |
| `bench/core/context.py` | Per-attempt mutable state; step recording; abort | `Context`, `LLMHandle`, `Conversation`, `StepRecord`, `AttemptAborted` |
| `bench/core/extract.py` | Thinking-strip, fenced-block/code/JSON candidate extraction, normalization | `strip_thinking()`, `extract_code_candidates()`, `extract_json_candidates()`, `extract_final_answer()` |
| `bench/core/sandbox.py` | One container per attempt via docker/podman CLI | `Sandbox`, `InteractiveJob`, `detect_backend()`, `ensure_image()` |
| `bench/core/agent.py` | Claude-Code-style tool-use loop for `AgentRun` | `run_agent()`, `_dispatch_tool()`, `TOOLS_DOC` |
| `bench/llm/client.py` | Sync OpenAI-compatible HTTP client with retry/backoff | `ChatModel.chat()`, `build_model()`, `LLMResult`, `LLMError` |
| `bench/llm/dummy.py` | Scriptable no-network model for framework tests | `DummyModel` |
| `bench/runner.py` | Run orchestration: dispatcher thread, thread pool, pause/resume/sync | `Runner`, `RunControl`, `_dispatch()`, `_run_attempt_inner()`, `sync_run()` |
| `bench/store.py` | SQLite persistence (runs/attempts/steps), aggregates | `Store`, `SCHEMA`, `run_summary()`, `compare()`, `mark_interrupted()` |
| `bench/events.py` | Thread→asyncio pub/sub bridge for SSE | `EventBus.publish()`, `EventBus.subscribe()` |
| `bench/web/app.py` | FastAPI REST + SSE + static SPA | `create_app()`, `/api/runs*`, `/api/attempts*`, `/api/events` |
| `bench/web/static/index.html` | Single-file SPA (513 lines): live dashboard, compare view | client-side pass@k rendering |

### Dataflow (each arrow verified in source)

1. **Discovery** — `web.app.create_app()` (or `__main__` for headless) calls
   `Registry().load()`: iterates `tasks/` with `pkgutil.iter_modules`, imports
   each module (import errors are collected in `Registry.errors`, never fatal),
   collects `Test*` attributes that are `Node` instances, and stamps each
   `TaskDef.fingerprint = sha256(source file bytes)[:16]`
   (`bench/registry.py:_fingerprint_source`).
2. **Run creation** — `Runner.create_run()` selects tasks via
   `Registry.select(names, tags)` and calls `Store.create_run()`, which inserts
   one `attempts` row per (task, attempt idx), each stamped with the task's
   fingerprint.
3. **Dispatch** — `Runner.start()` spawns one daemon dispatcher thread per run
   (`_dispatch`). It builds models (`_build_models` → `llm.build_model`), then
   loops: read `Store.queued_attempts()`, wait for a slot under
   `RunControl.concurrency` (a `threading.Condition`), submit
   `_run_attempt` to the **shared** `ThreadPoolExecutor(max_workers=32)`
   (`bench/runner.py:MAX_WORKERS`). After each wave it `_drain()`s (waits for
   active→0) before re-reading the queue, to avoid double-submitting attempts
   whose status hasn't flipped yet.
4. **Attempt execution** — `_run_attempt_inner()` builds a fresh `Sandbox` if
   `task.needs_sandbox`, then a fresh `Context(model, eval_model,
   vision_model, sandbox, on_step, abort_event)`, then calls
   `run_pipeline(task.pipeline, ctx)` (`bench/core/nodes.py`): the pipeline
   passes iff **any** candidate path yields truthy. Status becomes
   `passed`/`failed`; exceptions → `error`; `AttemptAborted` → `interrupted`.
   The sandbox is stopped in a `finally`.
5. **Recording** — every node calls `ctx.record(StepRecord)`; the runner's
   `on_step` closure writes it via `Store.add_step()` (clipped, see §4) and
   publishes a `step` event with a 600-char preview
   (`bench/runner.py:STEP_PREVIEW = 600`).
6. **Events → UI** — `EventBus.publish()` is callable from any worker thread;
   it hops into each subscriber's asyncio loop via
   `loop.call_soon_threadsafe(q.put_nowait)` (`bench/events.py`). The
   `GET /api/events` SSE endpoint (`bench/web/app.py`) streams the queue with
   a 15 s keepalive comment; the SPA also polls REST, so SSE is advisory, not
   the source of truth.
7. **Restart recovery** — at boot `Store.mark_interrupted()` flips any
   `running` attempt to `interrupted` and running runs to `paused`; resuming a
   run is just re-dispatching whatever is still `queued`/`interrupted`.

## 2. Invariants

| # | Invariant | Where enforced / NOT enforced | What breaks if violated | Background |
|---|---|---|---|---|
| a | Node classes are immutable config; **all** mutable per-attempt state lives in `bench/core/context.py:Context` | **Convention only.** Nothing freezes nodes — no `dataclass(frozen=True)`, no `__setattr__` guard. `run(ctx, value)` receives everything mutable via `ctx` (LLM handles, `Conversation` history, sandbox, abort event, token counters). Documented in the module docstrings of `nodes.py` and `context.py`; stated as a rule in `CLAUDE.md`. | A node writing `self.*` during `run()` is shared by every concurrent attempt of that task (the registry holds ONE pipeline object per task) → cross-attempt data bleed, nondeterministic results. | This is the single rule that makes 32-way concurrency safe. See `bench-failure-archaeology` for the incidents that motivated it. |
| b | LLM-generated code executes only inside the container sandbox, one container per attempt | Structural: every exec node calls `ctx.require_sandbox()`; `Sandbox` shells out to docker/podman CLI (`detect_backend()` prefers podman on `auto`), copies files via `cp -` tar stream into `/usr/src/app`, runs `exec -w /usr/src/app` with `timeout=EXEC_TIMEOUT` (**90 s**, `bench/core/sandbox.py`; container start/copy use `SETUP_TIMEOUT = 60`). The runner tears the container down in `finally` (`Sandbox.stop()` — async `rm -f` in a daemon thread). **Exception, by design:** `SeleniumDraw` (`bench/core/nodes.py`) runs headless Chrome host-side to render model-written HTML. **Not sandboxed at all:** nothing stops a new node from calling `exec()` on the host — `CLAUDE.md` forbids adding such paths; review is the enforcement. | Model-written code runs on the host: security hole plus non-reproducible results. | `CLAUDE.md` rule; `bench-change-control` gates. |
| c | SQLite in WAL mode + per-thread connections | Enforced in `bench/store.py:Store._conn()` — `threading.local()` connection cache, `PRAGMA journal_mode=WAL`, `synchronous=NORMAL`, `foreign_keys=ON`, `sqlite3.connect(timeout=30)`. **Single-writer expectation:** SQLite still serializes writers; up to 32 worker threads write steps concurrently and rely on WAL + the 30 s busy timeout to absorb contention. Every write helper opens its own short transaction (`with conn`). | Sharing one connection across threads → `sqlite3` thread errors; long transactions or a second *process* writing the DB → `database is locked` errors under load. | Design: one process owns `results/bench.db`. |
| d | Task fingerprinting detects source changes | `bench/registry.py:_fingerprint_source()` = first 16 hex chars of sha256 of the task file's **bytes**. Stamped on every attempt row at creation; `Runner.sync_run()` compares stored vs current per task: new task → add attempts, changed hash → `reset_task_attempts` (delete steps, requeue), missing task → delete, empty stored hash (pre-fingerprint runs) → stamp without re-running. | Any byte change — including a comment — requeues the whole task. **Blind spot (honest):** the hash covers only the task module file; edits to shared helpers (`bench/dsl.py`, `bench/core/*`) change task behavior without changing any fingerprint, so sync reports "unchanged". | Enables incremental re-runs, the v2 replacement for v1's response cache (§3.4). |
| e | pass@k: a task passes if ANY attempt passes | Computed in SQL, not in the runner: `Store.list_runs()` → `COUNT(DISTINCT task) ... WHERE status='passed'` as `passed_tasks` (`bench/store.py` lines 138–140); `Store.run_summary()` returns per-task `SUM(status='passed')`; the SPA renders `summary.tasks.filter(t=>t.passed>0).length` as "tasks passed (pass@N)" (`bench/web/static/index.html` line 295). Also note `run_pipeline()` itself is any-candidate-passes *within* one attempt. | Changing attempt statuses or the aggregate queries silently changes every historical score displayed. | Scoring semantics discussion → `llm-eval-reference`. |
| f | `legacy/` is frozen, reference-only | **Convention only** (`CLAUDE.md`). No CI guard. v1 lives there untouched: `legacy/main.py`, `legacy/llm_cache.py` (pickle-based cache), `legacy/create_results_html.py`. | Diffs against v1 become meaningless; v1 is the behavioral reference for ported heuristics (e.g. `ExtractCode`'s "battle-tested" filters). | `CLAUDE.md` rule. |

## 3. Load-bearing decisions and why

1. **Live SQLite persistence instead of v1's pickle + generated HTML.**
   v1 accumulated results in pickles (`legacy/evaluator.py`,
   `legacy/llm_cache.py`) and rendered a static report
   (`legacy/create_results_html.py`) — feedback arrived after a multi-hour
   run finished. v2 writes every step to `results/bench.db` as it happens
   (`bench/store.py` docstring: "a run survives restarts and can be inspected
   while it is still going"), so feedback latency is seconds and
   `mark_interrupted()` makes server restarts equivalent to pause/resume.
2. **Thread pool + synchronous workers, bridged to async web by `EventBus`.**
   Pipelines are plain synchronous Python (simple node code, sync `httpx`
   client — `bench/llm/client.py` docstring says exactly this). Concurrency
   comes from one shared `ThreadPoolExecutor(max_workers=32)` plus a per-run
   dispatcher thread with a `Condition`-guarded live-adjustable `concurrency`
   (`Runner.set_concurrency` clamps to 1..32). The only thread↔asyncio
   crossing is `EventBus.publish()` → `loop.call_soon_threadsafe` into
   per-subscriber `asyncio.Queue(maxsize=2000)` (`bench/events.py`). No async
   contagion in node or task code.
3. **One-shot pipelines as immutable DSL graphs with generator fan-out.**
   Task files build a Node graph once at import; `ThenNode.run` iterates
   candidates from the left node and tries the rest of the pipeline on each
   (`bench/core/nodes.py` docstring), so an extractor can yield several
   plausible code blocks and the attempt passes if any path succeeds. Loops
   are bounded: `UntilDone` defaults to `MAX_ITERATIONS = 100`
   (`bench/core/nodes.py`).
4. **No LLM response cache in v2 — deliberate.** Verified by grep: the only
   "cache" in `bench/` is an HTTP `Cache-Control` header in `web/app.py`. v1
   had `legacy/llm_cache.py`. Trade-off: re-runs cost real tokens, but there
   is no stale-cache contamination of scores and no cross-run identity
   confusion; the fingerprint-based `sync_run()` (§2d) recovers most of the
   savings by re-running only new/changed tasks.
5. **OpenAI-compatible-only client with exponential backoff.** One code path
   for vLLM, llama.cpp server, OpenAI, OpenRouter (`bench/llm/client.py`).
   Retry parameters (all in that file): `RETRY_BASE = 2.0` s,
   `RETRY_CAP = 120.0` s, `MAX_RETRIES = 8` (so 9 total attempts),
   full-jitter delay `uniform(0, min(2·2ⁿ, 120))`, honors `Retry-After`,
   retryable statuses `{408, 409, 425, 429, 500, 502, 503, 504}`, request
   timeout `DEFAULT_TIMEOUT = 1800` s (connect 30 s). Also reads vLLM
   `reasoning_content` when `content` is empty. Provider-native APIs
   (Anthropic, Gemini) are intentionally unsupported; `AgentRun` likewise uses
   a JSON-in-fenced-block tool protocol instead of function-calling APIs
   because local vLLM builds often don't expose them (`bench/core/agent.py`
   docstring).
6. **Sandbox via CLI, not the docker SDK.** `bench/core/sandbox.py` shells out
   so docker and podman work identically with zero SDK dependency; the image
   (`llm-benchmark-image`) is auto-built from the repo `Dockerfile` once per
   process under `_build_lock`.

## 4. Known weak points (stated plainly)

- **Regex/heuristic code extraction.** `bench/core/extract.py` +
  `ExtractCode` are stacked heuristics: fence parsing (including unterminated
  fences), "looks like code/prose" line classifiers, language-specific
  scoring, AST validation for Python, capped at `MAX_CANDIDATES = 6`. When
  heuristics fail, `ExtractCode` falls back to asking `ctx.eval_llm` to
  isolate the code — an LLM inside the *grading* path. Misextraction can fail
  a correct answer or pass a wrong one.
- **LLM-judge reliability.** `LLMRun(llm=EVAL_LLM)` tasks are graded by a
  model. If `defaults.eval_model` is unset, the model under test judges
  itself — `/api/state` in `bench/web/app.py` emits an explicit warning and
  counts affected tasks, but nothing blocks the run.
- **Text clipping constants.** Step fields are clipped at
  `MAX_TEXT = 400_000` chars per field in `bench/store.py:_clip` (verified;
  bytes are stored as `<N bytes>` placeholders). Additional truncation layers:
  node input previews at 100 000 chars (`bench/core/nodes.py:_preview`), SSE
  step previews at 600 chars (`bench/runner.py:STEP_PREVIEW`), agent tool
  observations at `OBS_LIMIT = 6000` chars (`bench/core/agent.py`), attempt
  error tracebacks at the last 2000 chars (`bench/runner.py`). Debugging
  evidence beyond these limits is gone.
- **EventBus/SSE edge cases.** `publish()` drops events when a subscriber
  queue is full (`asyncio.QueueFull` → pass, maxsize 2000) and swallows
  `RuntimeError` from closed loops; there is no replay. Correct behavior
  depends on the SPA reconciling via REST polling — any consumer treating SSE
  as complete will miss events.
- **Thread-pool sizing.** `MAX_WORKERS = 32` (`bench/runner.py`) is one
  global executor shared by **all** runs; per-run concurrency is clamped to
  it, but two concurrent runs still compete for the same 32 threads.
  Dispatch is wave-based: after submitting a wave the dispatcher drains fully
  before re-reading the queue, so one slow attempt stalls the next wave
  (accepted throughput cost to avoid double-submission).
- **Interactive jobs are timing-heuristic.** `InteractiveJob`
  (`bench/core/sandbox.py`) detects a REPL by the substring `"sqlite3"` in
  the command, and reads output until EOS marker or idle timeouts
  (`select` with 10 s reads / 3 idle rounds). Slow programs can be cut off;
  fast ones over-waited.
- **Sandbox cleanup is fire-and-forget.** `Sandbox.stop()` runs
  `docker/podman rm -f` in a daemon thread; if the process dies first,
  containers leak. Sandbox network access defaults to **on**
  (`SandboxConfig.network = True`, `bench/config.py`) unless
  `sandbox.network: false` is set — key details in `bench-config-and-flags`.
- **Fingerprint blind spot.** Only the task file is hashed; shared-helper
  edits don't trigger re-runs (§2d).
- **`/api/tasks/reload` uses `importlib.reload`.** Module-level state in task
  files can survive in stale references; the sync endpoint reloads the
  registry, which mostly masks this, but it is not a clean re-import.
- **Environment quirk (this mount):** 6 framework tests fail on this session's
  mounted copy with `OSError` from `inspect.getsource` (used by
  `nodes._fn_source` for `Setup`/`PyEvaluator`); 127/127 pass on a normal
  checkout. Not a code bug — see `bench-build-and-env`.

## 5. Extension seams (one line each; details in siblings)

- **New model provider** — `bench/llm/client.py:build_model()` dispatches on
  `spec["provider"]`; add a class with a `chat(conversation, json_mode,
  image, max_tokens) -> LLMResult` method (see `DummyModel`). Config side →
  `bench-config-and-flags`.
- **New node type** — subclass `Node` in `bench/core/nodes.py`, implement
  generator `run(ctx, value)`, keep all state in `ctx`, call `ctx.record()`;
  export it in `bench/dsl.py.__all__`; if it executes code, add it to
  `requires_sandbox()`'s type tuple.
- **New task** — drop a module in `tasks/`; discovery is automatic →
  `bench-task-authoring`.
- **New API route** — add inside `create_app()` in `bench/web/app.py`; state
  hangs off `app.state.{runner,store,registry,config,bus}`.
- **New web feature** — the whole SPA is `bench/web/static/index.html`
  (single file, no build step); live updates via `/api/events` SSE + REST.
- **New agent tool** — `AgentRun(extra_tools={...})` maps tool name →
  `fn(sandbox, args)` (`bench/core/agent.py:_dispatch_tool`).
- **Schema change** — extend `SCHEMA` and add an additive migration in
  `Store._migrate()` (`bench/store.py`); never rewrite existing rows' meaning
  (pass@k reads them forever, §2e).

## Provenance and maintenance

Written 2026-07-03 against the working tree at that date by reading every file
under `bench/` (`__main__`, `config`, `dsl`, `registry`, `runner`, `store`,
`events`, `core/{nodes,context,extract,sandbox,agent}`, `llm/{client,dummy}`,
`web/app`, `web/static/index.html`) plus `CLAUDE.md` and spot-checks of
`legacy/`. Environment facts verified same day: `python3 -m bench list-tasks`
→ "Registry: 152 tasks from tasks (0 module errors)"; `python3 -m pytest
framework_tests/` → 121 passed + 6 mount-specific `inspect.getsource`
failures.

Re-verify quickly:

- Constants: `grep -n "MAX_WORKERS\|STEP_PREVIEW" bench/runner.py; grep -n "MAX_TEXT" bench/store.py; grep -n "EXEC_TIMEOUT\|SETUP_TIMEOUT" bench/core/sandbox.py; grep -n "RETRY_BASE\|RETRY_CAP\|MAX_RETRIES\|DEFAULT_TIMEOUT" bench/llm/client.py; grep -n "DEFAULT_MAX_TURNS\|OBS_LIMIT" bench/core/agent.py; grep -n "MAX_ITERATIONS" bench/core/nodes.py; grep -n "MAX_CANDIDATES" bench/core/extract.py`
- Still no v2 cache: `grep -rin cache bench/` (expect only the HTTP header in `web/app.py`).
- Task count: `python3 -m bench list-tasks 2>&1 | tail -1`
- Tests: `python3 -m pytest framework_tests/ -q`
- pass@k sites: `grep -n "COUNT(DISTINCT" bench/store.py; grep -n "t.passed>0" bench/web/static/index.html`
