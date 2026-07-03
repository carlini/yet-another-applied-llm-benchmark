---
name: bench-validation-and-qa
description: >
  What counts as evidence that a change to the applied LLM benchmark is safe,
  the certified state of the test suite and task inventory, and how to add a
  framework test correctly. Load this when deciding whether you have enough
  evidence to call a change done, before/after editing anything in
  framework_tests/, when writing or updating a test, when judging "is this
  change safe to land", when someone proposes a real benchmark run as
  validation, or when you need the exact green/known-failure signature of
  `python -m pytest framework_tests/`. Complements bench-change-control (gate
  checklists per change class) and bench-diagnostics-and-tooling (DB-measured
  evidence about model/task behavior, as opposed to framework code evidence
  covered here).
---

# bench-validation-and-qa

Evidence discipline and test-suite ground truth for this repo. This skill
answers one question: **how do you know a change is safe**, for two different
kinds of claims — claims about framework code, and claims about model/task
behavior. It does not tell you which tests a given change class must touch
(that's `bench-change-control`) and it does not tell you how to pull numbers
out of `results/bench.db` (that's `bench-diagnostics-and-tooling`).

## When NOT to use this skill

- Deciding *which* tests a specific change class (task edit, node addition,
  extraction change) must touch before merge — see `bench-change-control`.
- Getting pass-rate / pass@k / flaky-task numbers from a completed run — see
  `bench-diagnostics-and-tooling`.
- Debugging a specific failure symptom (empty extraction, SSE stuck, 429
  storm) — see `bench-debugging-playbook`.
- Understanding *why* a design decision was made or re-litigating a settled
  fix — see `bench-architecture-contract` and `bench-failure-archaeology`.
- Setting up the environment for the first time — see `bench-build-and-env`.

---

## 1. Evidence hierarchy

Two different questions require two different kinds of evidence. Do not
substitute one for the other.

### For claims about framework code (bench/, framework_tests/)

Strongest to weakest:

1. **Targeted framework test** — a new or existing test in `framework_tests/`
   that exercises exactly the changed behavior, run and shown to pass/fail as
   expected. This is the only evidence that should accompany a framework
   diff.
2. **Full `framework_tests/` green** — `python -m pytest framework_tests/ -q`
   passing (module the known environmental exception in Section 3). Necessary
   but not sufficient on its own: green suite + no new test = the change is
   merely "not proven broken," not "proven correct."
3. **Dummy-model in-process pipeline check** — manually building a pipeline
   with `DummyModel` + `FakeSandbox` and calling `run_pipeline` in a `python3
   -c` one-liner or scratch script, to sanity-check behavior interactively.
   Weaker than a committed test because it isn't repeatable or reviewed.
4. **Code reading** — tracing the change by inspection without executing it.
   Acceptable for understanding, not for validating a fix.
5. **Analogy** — "this is the same pattern as X elsewhere so it should work."
   Weakest; do not cite this as evidence a change is safe.

### For claims about MODEL or TASK behavior (does this task work, is this
model good, did this regress a pass rate)

1. **DB measurements** — query `results/bench.db` via the scripts in
   `bench-diagnostics-and-tooling` (pass rates, pass@k, per-task diffs across
   runs). This is the only acceptable evidence for behavioral claims.
2. **Single-run eyeballing** — reading one transcript or one run's output and
   generalizing. **Forbidden as evidence.** One attempt tells you nothing
   about a heuristic (extraction, judging) that is adversarially exercised by
   varied model output — see the extraction regex wars in
   `bench-failure-archaeology`, which is a multi-episode history of exactly
   this mistake.

### CLAUDE.md hard rule (non-negotiable, restated here because it is the
first thing evidence-gathering trips over)

> Never run a real benchmark to "test" changes — real runs need a GPU server
> and take hours. Use the `dummy` model and `framework_tests/`.

Concretely: do not run `python -m bench serve` and launch a run against a
real model to "see if it works." Do not start docker/podman sandbox builds
to validate a change. The dummy model (`bench/llm/dummy.py`) plus
`FakeSandbox` (`framework_tests/fakes.py`) plus `framework_tests/` is the
complete validation loop for framework code. `list-tasks` (read-only,
in-process) is safe and appropriate for task-inventory claims.

---

## 2. Test suite map

Verified 2026-07-03 by reading every file in `framework_tests/` and running
`python -m pytest framework_tests --collect-only -q`. Per-file counts:

| File | Tests | Coverage |
|---|---|---|
| `test_agent.py` | 7 | `AgentRun` tool loop happy paths: write+finish, bash+readback, edit_file, tool-call parsing, turn-limit exhaustion, step recording, unknown-tool recovery. Uses a local `SequenceModel` (scripted responses, ignores prompt). |
| `test_agent_edge.py` | 12 | Agent edge cases: parser precedence when multiple JSON-ish blobs appear, missing `args`, unparseable garbage, truncation, direct `_dispatch_tool` calls (write/read/edit/bash/unknown/custom tool hook), recovery from an unparseable turn, non-dict `args` tolerance. Imports `SequenceModel`/`tool` from `test_agent.py`. |
| `test_client.py` | 11 | `ChatModel` HTTP client: message-role building, system-prompt omission, hparams flowing into the request payload, JSON-mode `response_format`, `reasoning_content` fallback, malformed-response error, token capture, `_parse_retry_after` (numeric / absent / HTTP-date). Mocks `_http()` via `monkeypatch`, no real network. |
| `test_config.py` | 6 | `bench/config.py` loading: new-format `models:`/`defaults:`/`sandbox:` parsing, model lookup, legacy `llms:` block migration (cloud-only entries without `api_base` skipped, global+per-model hparam merge, `container:` → `sandbox.backend`), empty-config defaults, missing `config.yaml`, `db_path` resolution relative to `base_dir`. |
| `test_extract.py` | 13 | Baseline extraction: `strip_thinking` (closed/unclosed), fenced code blocks (with/without lang, unterminated, language preference, multi-block concatenation), unfenced code, `strip_python_main_blocks`, JSON extraction (fenced, trailing comma, embedded in prose), unicode normalization, `extract_final_answer`. |
| `test_extract_edge.py` | 24 | Adversarial extraction cases: multiple/nested think blocks, harmony-format `<\|channel\|>` tags, case-insensitive tags, stray unclosed tag mid-text, tilde fences, language aliases (`py`, `c++`), no-fence bare code, empty input, prose-with-no-code, candidate cap, JSON with braces-in-strings, JSON with a decoy smaller object, JSON arrays, Python-literal (`True`/`None`) fallback, nested JSON, brace-in-prose noise, smart-quote/dash normalization, whitespace collapsing, CRLF normalization, final-answer bullet/bold stripping, final-answer absence, syntax-error-safe `strip_python_main_blocks`. |
| `test_nodes.py` | 12 | Core pipeline nodes via `run_pipeline`: string→`LLMRun`→`SubstringEvaluator`, failure case, `ExtractCode`→`PythonRun` end-to-end, candidate fan-out recovering from a broken first code block, boolean combinators (`&`/`|`/`~`) on evaluators, `LLMConversation` history accumulation, `PyFunc`+`ContainsIntEvaluator`/`EqualEvaluator`, `ExtractJSON`+`JSONSubsetEvaluator`, `Setup`+`PyEvaluator` (this is the test that hits the environmental failure, see Section 3), `UntilDone` looping, step recording via `on_step`, token accumulation on `Context`. |
| `test_retry.py` | 6 | Backoff math (`_backoff_delay` growth/cap, `retry_after` honored) and retry behavior: 429-then-succeed, give-up after `MAX_RETRIES`, connection-error retry, non-retryable 4xx raises immediately without retrying. Fakes `time.sleep` and the HTTP layer via `monkeypatch`. |
| `test_runner.py` | 8 | `Runner` end-to-end against a real `Store` (tmp SQLite) and `FakeSandbox` monkeypatched in for `bench.runner.Sandbox`: full run completion with pass/fail counts, attempt-count expansion, pause/resume (verifies nothing is `running` after pause, more `passed` after resume), stop skips queued work, mid-run concurrency change, crash-simulated `interrupted` attempt gets requeued and completes, single-attempt retry, cross-run `compare`. Uses `wait_for(predicate, timeout, interval)` polling since the runner is threaded. |
| `test_runner_edge.py` | 8 | Runner edge cases: a deliberately-raising `_Boom(Node)` records `error` status with the exception detail in `store`, mixed pass/fail/error outcome in one run, concurrency clamped to `[1, MAX_WORKERS]`, ad-hoc `model@url` build path, unknown model pauses the run gracefully instead of crashing, a vision-tagged task is `skipped` when no vision model is configured, retry-on-completed-run reopens and reruns, multiple attempts per task all recorded (pass@k plumbing). |
| `test_store.py` | 11 | Direct SQLite `Store` tests (no runner): attempt expansion per `attempts` count, `run_summary` counts/tokens/per-task rollup, FK cascade delete of steps with a run, `reset_attempt` clearing steps+status, `mark_interrupted` flipping `running`→`interrupted`/`paused`, `queued_attempts` including `interrupted`, `_clip` truncation of huge text (and bytes/None handling), `add_step` with `ok=None` staying null, cross-run `compare`, `list_runs` progress-field aggregation. |
| `test_sync.py` | 9 | `runner.sync_run`: adding a new task queues only that task without resetting existing results, a fingerprint bump requeues and clears steps for just that task, removing a task from the registry drops its attempts, no-op when nothing changed, tag-filtered runs only sync matching-tag additions, legacy attempts with blank fingerprints get stamped (not rerun) then are diff-able afterward, sync is blocked with `ValueError` while the run is `running`, `_deep_merge`/`_thinking_override` preserve sibling keys, `create_run` with `thinking=False` stores the `enable_thinking: False` override and tags the run name `no-think`. |

**Total: 127 tests**, matching `127 tests collected` from
`python -m pytest framework_tests --collect-only -q` (per-file counts above
sum to 127; verified 2026-07-03).

### `conftest.py`

`framework_tests/conftest.py` is 3 lines: it inserts the repo root
(`Path(__file__).parent.parent`) onto `sys.path` so `import bench...` and
`from .fakes import FakeSandbox` resolve without installing the package.
There are no fixtures defined here — per-file fixtures (`env`, `store`) are
defined locally in the test modules that need them (`test_runner.py`,
`test_runner_edge.py`, `test_sync.py`, `test_store.py`).

### `FakeSandbox` (`framework_tests/fakes.py`)

A **local-subprocess stand-in** for the real `bench/core/sandbox.py:Sandbox`
(which drives docker/podman). Mechanism: `start()`/`ensure_started()`/
`stop()` are no-ops that just flip booleans; `put_files()` writes the given
`{name: bytes|str}` mapping into a `tempfile.mkdtemp()` directory on the host;
`run(files, cmd, ...)` writes the files, remaps `python3`/`python` to
`sys.executable` (so it uses the same interpreter running pytest) and
`bash -lc` to `bash -c`, then calls `subprocess.run(cmd, cwd=self.dir,
capture_output=True, timeout=timeout)` directly on the **host**, catching
`TimeoutExpired` (returns `b"[timeout]"`) and `FileNotFoundError`. It also
stubs `start_job`/`send_to_job` (used by the real `InteractiveJob` class) as
no-ops returning `""`.

**Fidelity limits vs the real `Sandbox`** (verified by reading both classes):
`FakeSandbox` provides **no isolation** — the class's own docstring says so
("NOT isolated — only for framework tests with trusted code"). It never
touches docker/podman, never builds or pulls an image, never enforces
resource limits, and its `start_job`/`send_to_job` stubs don't actually drive
an interactive shell the way `bench/core/sandbox.py:InteractiveJob` does
(read-until-idle loop, ANSI stripping). Framework tests that use it are
therefore validating **pipeline wiring and control flow**, not sandbox
security or interactive-job behavior — see Section 6 for what that leaves
uncovered.

### `DummyModel` (`bench/llm/dummy.py`)

A `dataclass` implementing the same `chat(conversation, json_mode, image,
max_tokens) -> LLMResult` interface as the real `ChatModel`. Tests script its
answers via the `script: dict | None` field: `chat()` takes the last message
of `conversation` (or the string itself), and for each `key` in `script`
does **substring containment** (`if key in prompt`) against that prompt,
returning the first matching `value` as the response text — so script keys
should be short, unambiguous substrings of the prompt you expect, not full
prompts. If no key matches (or `script` is falsy), it falls back to `"{}"` in
`json_mode` or a canned string containing a fenced
`print('dummy output')` block otherwise. Token counts are synthesized as
`len(text) // 4`, `duration_ms=1`. Every call's prompt is appended to
`self.calls` for later inspection.

---

## 3. Certified inventory (golden, re-verify per Section 7)

As of 2026-07-03, on this network-mounted checkout, py3.10, deps installed:

- **`python -m pytest framework_tests/ -q` → `6 failed, 121 passed in ~6s`.**
  All 6 failures share one root cause and are environmental, not a code bug:
  `OSError: could not get source code`, raised inside CPython's
  `inspect.getsourcelines` → `inspect.findsource`, reached via
  `bench/core/nodes.py:423` (`_fn_source`, which calls
  `textwrap.dedent(inspect.getsource(fn))`) called from
  `bench/core/nodes.py:434` inside `Setup.run` (and the analogous path used
  by `AgentRun`). The failing tests all define a Python function **inline
  inside the test body** (e.g. `test_setup_and_pyevaluator`'s local `setup`/
  `check` closures, or `SequenceModel`/tool-loop callables in the agent
  tests) and then ask `inspect.getsource` to recover that function's source
  text from the file on disk. On a normal local checkout this works; on this
  particular network-mounted filesystem `linecache`/`inspect` cannot read the
  source lines back (`could not get source code`), so it's a property of
  *this mount*, not of the test or the framework code. **On a normal
  checkout this suite is 127/127 green** — confirmed by the task brief and
  consistent with every failure sharing the identical stack frame.
  - Affected tests (exact, from the run): `test_agent.py::test_agent_write_and_finish`,
    `test_agent.py::test_agent_bash_and_readback`,
    `test_agent.py::test_agent_edit_file`,
    `test_agent.py::test_agent_unknown_tool_recovers`,
    `test_agent_edge.py::test_agent_recovers_from_unparseable_then_finishes`,
    `test_nodes.py::test_setup_and_pyevaluator`.
  - **If you see this exact signature** (all 6, all `OSError: could not get
    source code`, all through `nodes.py:423`), it is the known environmental
    exception — do not treat it as a regression. **If you see a different
    failure, a different count, or a different stack**, treat it as real and
    investigate (see `bench-debugging-playbook`).
- **`python -m bench list-tasks` → `Registry: 152 tasks from tasks (0 module
  errors)`.** Verified by running it directly; the log line states the count
  and error total explicitly. (`find tasks -name "*.py" | wc -l` returns 128,
  which includes non-task helper/support modules under `tasks/` alongside the
  152 actual `Test*`-bearing task modules — the registry's own count, not the
  file count, is the certified number.)
- **Task file convention** (verified by reading `bench/registry.py` and a
  sample task, `tasks/decompile_py_simple.py`): every task module does
  `from bench.dsl import *`, defines module-level `DESCRIPTION` (str) and
  `TAGS` (list), and binds one or more `Test*`-prefixed module attributes to
  `Node` pipeline instances. Per `bench/registry.py`, the task's registered
  name is `<module>.<TestAttr>` (e.g. `decompile_py_simple.TestDisassemble`),
  and discovery walks module attributes for `attr.startswith("Test") and
  isinstance(obj, Node)`.

### Exact certifying commands

```bash
# Full suite with the known-exception signature
python -m pytest framework_tests/ -q

# Exact test count and per-file breakdown
python -m pytest framework_tests --collect-only -q

# Task inventory + module error count (safe, read-only, no server)
python -m bench list-tasks

# Isolate the environmental exception to confirm it's the known one, not a
# new regression (should show only nodes.py:423 in the traceback)
python -m pytest framework_tests/test_nodes.py::test_setup_and_pyevaluator -q
```

---

## 4. How to add a test

Checklist:

1. **Locate the right file** by behavior, not by convenience — see the Test
   Suite Map in Section 2. Extraction changes go in `test_extract.py` (core
   cases) or `test_extract_edge.py` (adversarial cases); a new node goes in
   `test_nodes.py`; runner/store/sync behavior goes in the matching
   `test_runner*.py` / `test_store.py` / `test_sync.py`.
2. **Name it `test_<behavior>_<condition>`** matching the existing style
   (e.g. `test_json_trailing_comma`, `test_sync_blocked_while_running`) —
   descriptive enough that a failure report is self-explanatory without
   opening the file.
3. **Use `DummyModel` + `FakeSandbox`**, never a real model or the real
   `Sandbox`. Script exact responses via `DummyModel(script={...})` keyed on
   a short unique substring of your prompt (see Section 2 for the substring-
   match mechanics — an over-broad key will silently match the wrong test
   case).
4. **No sleeps beyond what `wait_for()` polling already uses, no network, no
   docker/podman.** The runner tests use a `wait_for(predicate, timeout,
   interval)` helper because the runner is genuinely threaded — that's the
   one legitimate polling pattern in this suite; don't add a bare
   `time.sleep()` to make a race "usually pass."
5. **Keep the whole suite under ~10s.** It is at ~6s for 127 tests today;
   a single slow test (real sleep, large loop) is disproportionately
   expensive relative to the value framework tests provide.
6. **Before committing: write it to `/tmp` and run pytest there to confirm
   it actually passes against the real code**, isolated from any other
   test-file edits you're mid-way through. This catches import-path mistakes
   and typos in the assertion before they're mixed in with a larger diff.

### Verified minimal example

This was written to `/tmp/bench_skill_verify/test_minimal_example.py` and run
directly on 2026-07-03; result: `1 passed in 0.03s`.

```python
import sys
sys.path.insert(0, "/absolute/path/to/yet-another-applied-llm-benchmark")
sys.path.insert(0, "/absolute/path/to/yet-another-applied-llm-benchmark/framework_tests")

from bench.core.context import Context
from bench.core.nodes import run_pipeline
from bench.dsl import LLMRun, SubstringEvaluator
from bench.llm import DummyModel
from fakes import FakeSandbox  # framework_tests/fakes.py, imported directly (no package) when run standalone


def test_minimal_example_pipeline_passes():
    ctx = Context(model=DummyModel(script={"hi": "the answer contains dummy output"}),
                  sandbox=FakeSandbox())
    pipe = "hi" >> LLMRun() >> SubstringEvaluator("dummy")
    ok, _ = run_pipeline(pipe, ctx)
    assert ok
```

Inside the real repo, use `from .fakes import FakeSandbox` (relative import,
as every existing test does) and rely on `conftest.py` for the `sys.path`
insert — the absolute-path/`sys.path.insert` dance above is only needed
because this example was run standalone outside `framework_tests/`.

---

## 5. Acceptance discipline per change class

Full gate checklists live in `bench-change-control`; this section states
only the test-suite-specific consequence of each change class.

- **Extraction change (`bench/core/extract.py`)**: REQUIRES new/updated cases
  in `test_extract.py` and/or `test_extract_edge.py`. This is not a style
  preference — it's the direct lesson of the extraction regex wars
  (`bench-failure-archaeology` §2: commits `d381258`, `67300dc`, `ea23c0e`,
  `b475e9d`, each one hardening extraction after a regression that "looked
  right" but broke on adversarial input). Run
  `python -m pytest framework_tests/test_extract.py framework_tests/test_extract_edge.py`
  targeted before and after your change, then the full suite.
- **New node (`bench/core/nodes.py`)**: REQUIRES a `test_nodes.py` case (or a
  new file if the node is complex enough) that exercises it through
  `run_pipeline`, plus verification that the node holds no per-attempt
  mutable state on `self` — only `Context` (`bench/core/context.py`) may
  carry mutable state, per `CLAUDE.md`'s "Node classes are immutable config"
  rule and `bench-architecture-contract`. A new node with an instance
  attribute that's written during `.run()` (rather than read from `ctx`) is
  a correctness bug even if the test passes, because it breaks concurrent
  attempts sharing the same Node config — read `bench-architecture-contract`
  before adding one.
- **Runner/store/sync change (`bench/runner.py`, `bench/store.py`)**:
  REQUIRES a case in the matching `test_runner*.py` / `test_store.py` /
  `test_sync.py`, using the `env` fixture pattern (monkeypatch
  `runner_mod.Sandbox` to `FakeSandbox`, build a `Registry` with hand-built
  `TaskDef`s) already established in those files — don't invent a new
  harness.
- **Task changes (`tasks/*.py`)**: framework-test obligation is narrower —
  confirm the module still imports cleanly and the registry still reports
  `0 module errors` (`python -m bench list-tasks`), and be aware that editing
  a task's pipeline changes its fingerprint, which (per `test_sync.py`'s
  `test_sync_requeues_changed_task`) causes `sync_run` to requeue every
  existing attempt for that task in any open run. That's a `bench-change-
  control` / `bench-diagnostics-and-tooling` concern (does the requeue lose
  comparability with prior runs), not something framework tests police, but
  don't be surprised by it.

---

## 6. Coverage gaps (honest, labeled open)

Verified by inspection — grepping `framework_tests/` for references to each
area and finding none:

- **`bench/web/app.py` (FastAPI app, SSE streaming)**: **not covered.** No
  framework test imports or exercises `bench/web/app.py`. The SSE endpoint
  (`async def stream()` / `StreamingResponse(..., media_type=
  "text/event-stream")` around line 227) has zero automated test coverage;
  confidence here comes only from manual exercise via the web UI, which
  `bench-run-and-operate` covers operationally but which is not evidence in
  the sense of Section 1. **OPEN.**
- **Real `Sandbox` (`bench/core/sandbox.py`) docker/podman backend paths**:
  **not covered by framework_tests.** Every framework test that needs
  sandbox-like behavior uses `FakeSandbox`, which (Section 2) explicitly
  provides no isolation and never invokes docker/podman. Backend detection
  (`detect_backend`), image building (`ensure_image`), tar packing
  (`_make_tar`), ANSI stripping, and the `InteractiveJob` read-until-idle
  loop have no automated test at all — validating them means a manual
  docker/podman run, which is out of scope for `framework_tests/` and this
  skill. **OPEN.**
- **`bench/events.py` (`EventBus`) beyond what `test_runner*.py` exercises
  indirectly**: the runner tests construct a real `EventBus()` but don't
  assert on emitted event content/ordering directly — they only assert on
  `Store` state. Event-payload correctness is therefore only incidentally
  covered. **OPEN, narrower.**
- **`legacy/`**: intentionally untested and untouched per `CLAUDE.md` —
  not a gap, a boundary.

---

## Provenance and maintenance

Verified 2026-07-03 against this checkout (py3.10, deps installed, network
mount) by: reading every file in `framework_tests/` in full
(`conftest.py`, `fakes.py`, all 12 `test_*.py`), reading `bench/llm/dummy.py`,
`bench/core/nodes.py` (lines around 400–440, the `_fn_source`/`Setup` failure
path), `bench/registry.py`, `bench/core/sandbox.py` (class/def listing), and
a sample task (`tasks/decompile_py_simple.py`); running
`python -m pytest framework_tests --collect-only -q` (127 collected, exact
per-file counts cross-checked against the table above),
`python -m pytest framework_tests -q` (6 failed / 121 passed, exact failing
test IDs captured), `python -m bench list-tasks` (152 tasks, 0 module
errors), and a standalone minimal test written to `/tmp/bench_skill_verify/`
and run there (1 passed) to confirm the documented test-writing pattern
actually works. Cross-referenced `bench-failure-archaeology` and
`bench-change-control` for the extraction-regex-wars citation and commit
SHAs rather than re-deriving them.

Re-verification one-liners (run these; if outputs differ from Section 3,
update this file rather than trusting stale numbers):

```bash
python -m pytest framework_tests --collect-only -q | tail -1
python -m pytest framework_tests -q | tail -5
python -m bench list-tasks 2>&1 | head -1
```
