---
title: Fix serve-mode shutdown ignoring SIGINT/Ctrl+C during LLM backoff
date: 2026-07-07
status: implemented
implemented_date: 2026-07-20
implemented_commit: 87715ca
depth: standard
origin: in-session diagnostic (ce-debug root-cause analysis, 2026-07-02 session log)
approach_altitude: true
---

# Plan: Fix serve-mode shutdown ignoring SIGINT/Ctrl+C

## 1. Problem frame

`python -m bench serve` does not respond to Ctrl+C while LLM HTTP requests
are in their exponential-backoff retry loop. In the reported incident the
user pressed Ctrl+C six times over several minutes; the process kept
issuing `POST …/chat/completions` calls and printing `backing off NNs`
logs, and only exited long after the LLM endpoint recovered.

**Symptom in the log**: a stream of `HTTP/1.1 200 OK` lines continuing
across six Ctrl+C presses, with backoff sleeps up to ~120 s. The
dispatcher and worker threads never observed the interrupt.

**Scope of this fix**: make `python -m bench serve` (and any pipeline
that hits a retrying LLM call) shut down within seconds of Ctrl+C, while
preserving the existing backoff/retry semantics for normal operation.

## 2. Scope boundaries

**In scope**
- Interruptible backoff inside `ChatModel.chat()` retry loop.
- Passing `abort_event` from per-attempt `Context` into the LLM client.
- Process-level SIGINT/SIGTERM handling for the `serve` subcommand.

**Out of scope (non-goals)**
- Changing retry policy constants (`RETRY_BASE`, `RETRY_CAP`,
  `MAX_RETRIES`, `RETRYABLE_STATUS`). Tuning is a separate decision.
- Switching the LLM client from sync `httpx.Client` to async, or
  migrating the runner from `ThreadPoolExecutor` to asyncio. Both are
  large architectural rewrites unrelated to the bug.
- Hardening the `run` subcommand — it already has an explicit
  `except KeyboardInterrupt` path (`bench/__main__.py:94`) that pauses
  the run cleanly. Leave it alone.
- Any change under `legacy/` (per project CLAUDE.md: never modify).
- Running a real benchmark to validate — explicitly forbidden by
  project CLAUDE.md. All verification is via `framework_tests/` with
  the `dummy` model and `FakeSandbox`.

## 3. Root cause (already diagnosed, carrying forward)

Causal chain, no gaps:

1. `python -m bench serve` calls `uvicorn.run(app, …)` in the main
   thread (`bench/__main__.py:45`). No SIGINT handler is installed —
   Python's default SIGINT behavior raises `KeyboardInterrupt` in the
   main thread only.
2. CPython delivers signals to the main thread only. Worker threads in
   `bench.runner.Runner.executor` (a `ThreadPoolExecutor` with up to
   `MAX_WORKERS = 32` non-daemon threads, `bench/runner.py:33,76`) never
   receive `KeyboardInterrupt`.
3. When the LLM endpoint returns a retryable status (e.g. HTTP 502),
   `ChatModel.chat()` enters its retry loop and calls
   `time.sleep(delay)` for up to `RETRY_CAP = 120.0` s per sleep, up to
   `MAX_RETRIES + 1 = 9` attempts (`bench/llm/client.py:23-26,126-153`).
   Worst case per attempt ≈ 16 min of uninterruptible sleeping.
4. `bench.core.context.LLMHandle.__call__` checks
   `self.ctx.check_abort()` *before* calling `self.model.chat(...)`
   (`bench/core/context.py:55`), but does not thread `abort_event` into
   `chat()`. So even the existing Force-Stop UI button — which sets
   `RunControl.abort_event` — cannot interrupt a backoff in progress.
5. Even if uvicorn stops accepting connections and the dispatcher
   thread exits, the interpreter's `atexit` handler calls
   `ThreadPoolExecutor.shutdown(wait=True)`, which joins every non-daemon
   worker. The process literally cannot exit until every in-flight retry
   chain finishes its current sleep.
6. Repeated Ctrl+C only re-raises `KeyboardInterrupt` in the main
   thread; it has no effect on workers in C-level `time.sleep`.

**Predictions confirmed by the log**:
- Workers continued HTTP calls during the Ctrl+C siege (200 OK lines
  continue between Ctrl+C presses). ✅
- The dispatcher did not exit until retries drained. ✅

## 4. Approach (two layers, both required)

### Layer 1 — Interruptible backoff (root cause)

Replace `time.sleep(delay)` with `abort_event.wait(delay)` inside
`ChatModel.chat()`'s retry loop. `Event.wait(delay)` returns `True` when
the event is set and `False` on timeout — same blocking semantics as
`time.sleep(delay)` for the normal path, but wakeable from any thread.

When `wait()` returns `True`, the loop aborts: it stops retrying and
raises a new `LLMAborted` exception (subclass of the existing
`LLMError`) so callers can distinguish "shut down" from "exhausted
retries".

`abort_event` is optional. `None` (the default) preserves current
behavior bit-for-bit (`time.sleep` path) — this matters because
`ChatModel` is also constructed in tests, in the `dummy` provider, and
in `bench.runner.Runner._build_models` without an event readily at hand.
The event is threaded through the *call site*, not the constructor.

### Layer 2 — Serve-mode SIGINT handler (defense in depth)

Even with Layer 1, a future regression (a new long-sleep call path, a
buggy third-party lib, a stuck sandbox subprocess) could leave the
process unresponsive. Install an explicit signal handler in the `serve`
subcommand that:

1. **First signal**: sets a module-level shutdown flag, calls
   `runner.shutdown()` (new method — sets every active run's
   `abort_event` and `pause_requested`, then signals uvicorn to stop).
2. **Second signal** (or grace timeout of e.g. 10 s): `os._exit(0)`.
   This bypasses `atexit` and the ThreadPoolExecutor join. It is safe
   because `Store` uses SQLite in WAL mode and already calls
   `store.mark_interrupted()` on next startup (`bench/web/app.py:44`),
   which re-queues in-flight attempts.

The handler is installed in the main thread right before
`uvicorn.run(...)`. It is `serve`-only; the `run` subcommand keeps its
existing `KeyboardInterrupt` path.

## 5. Files to modify (with intent)

### `bench/llm/client.py` — Layer 1 core
- Add `abort_event: threading.Event | None = None` parameter to
  `ChatModel.chat()` (signature change, backward-compatible default).
- Add `LLMAborted(LLMError)` exception class.
- In the retry loop, replace both `time.sleep(delay)` sites (HTTP retry
  at line 151, connection-error retry at line 137) with:
  ```python
  if abort_event is not None and abort_event.wait(delay):
      raise LLMAborted("aborted during backoff")
  time.sleep(0)  # only when no event — preserves old path
  ```
  (i.e. event path uses `wait`, no-event path uses `time.sleep`).
- Keep `_backoff_delay`, `_parse_retry_after`, `RETRY_*` constants
  untouched.

### `bench/core/context.py` — pass event through LLMHandle
- In `LLMHandle.__call__` (`bench/core/context.py:54-59`), pass
  `abort_event=self.ctx.abort_event` into `self.model.chat(...)`.
- This is the single boundary where the per-attempt `abort_event`
  crosses from the orchestrator into the LLM client.

### `bench/runner.py` — orchestrator shutdown
- Add `Runner.shutdown()` that iterates `self._controls`, sets both
  `abort_event` and `pause_requested` on each `RunControl`, and notifies
  the condvars so dispatcher threads parked in pause-detection also wake
  up promptly.
- The existing `force_stop(run_id)` is per-run; `shutdown()` is the
  process-wide variant for signal-driven exit.
- Note: `RunControl.abort_event` already exists (`bench/runner.py:61`).

### `bench/__main__.py` — SIGINT handler for `serve` only
- In the `args.cmd == "serve"` branch (line 39), after `create_app`
  returns the FastAPI app (which puts `runner` on `app.state.runner`),
  install a SIGINT/SIGTERM handler with the escalation policy from
  Layer 2 above. Then call `uvicorn.run(...)` as before.
- Use `signal.signal()` in the main thread (allowed — main thread
  owns SIGINT). Use `os._exit(0)` for escalation, not `sys.exit(0)`
  (the latter raises `SystemExit` and may be caught by uvicorn/atexit).
- Keep the `run` subcommand's existing `KeyboardInterrupt` block
  unchanged.

### `bench/web/app.py` — expose runner for shutdown
- No new endpoint. The handler in `__main__.py` reaches the runner via
  `app.state.runner` (already set at `bench/web/app.py:54`).

## 6. Test scenarios

All new tests live in `framework_tests/` and use the same
`monkeypatch.setattr(C.time, "sleep", …)` convention as
`framework_tests/test_retry.py:48`. They do **not** make real HTTP calls
or hit a GPU — consistent with project CLAUDE.md.

### `framework_tests/test_retry.py` (extend)

**`test_backoff_aborts_on_event_set`** — *covers Layer 1 happy path*
- Build a `ChatModel` via the existing `_model(monkeypatch, script)`
  helper (line 34).
- Script: `[_Resp(502), _Resp(502)]` (always retryable).
- Create `evt = threading.Event()`. Spawn a thread that calls
  `m.chat("hi", abort_event=evt)` and another that sleeps 0.1 s then
  sets `evt`.
- Assert: caller thread returns/raises within 1 s (not the
  multi-minute backoff ceiling), exception is `LLMAborted`, no
  additional HTTP call after the event is set.
- Do **not** monkeypatch `time.sleep` — the test must observe real
  (short) sleeps so we can verify the event interrupts them.

**`test_backoff_unchanged_without_event`** — *backward-compat guard*
- Same script, no `abort_event` argument.
- Monkeypatch `C.time.sleep` to a no-op as the existing tests do.
- Assert: `chat()` raises `LLMError` after `MAX_RETRIES + 1` HTTP
  attempts (i.e. existing `test_gives_up_after_max_retries` still
  holds, just re-asserted under the new code path).

**`test_abort_event_set_before_call`** — *boundary condition*
- Pre-set the event, then call `chat()`. Assert it raises
  `LLMAborted` without issuing an HTTP call (script is empty).

### `framework_tests/test_runner_shutdown.py` (new)

**`test_runner_shutdown_sets_all_abort_events`**
- Construct a `Runner` with a stubbed `Store` (or the in-memory pattern
  used by other framework tests). Create two fake `RunControl` objects
  in `runner._controls`.
- Call `runner.shutdown()`.
- Assert: both `abort_event.is_set()` and `pause_requested.is_set()` on
  each control; both condvars were notified (use a flag in a stub).

### `framework_tests/test_serve_signal.py` (new)

**`test_sigint_handler_escalates_to_os_exit`**
- Import the signal-handler function (extract it to a named function in
  `bench/__main__.py` so it is testable without firing `os._exit`).
- Use `monkeypatch.setattr("os._exit", fake_exit)` and call the handler
  twice (or once + advance a fake clock past the grace timeout).
- Assert: `fake_exit` was called with code `0`, and `runner.shutdown()`
  was invoked on the first call.
- Assert: a single call does **not** call `os._exit`; it calls
  `runner.shutdown()` and schedules escalation.

## 7. Risks and mitigations

| Risk | Severity | Mitigation |
|---|---|---|
| New `abort_event` parameter on `chat()` breaks an unknown caller | Low | Default of `None` preserves old behavior; signature is internal (not exported as a public API). Grep for `.chat(` across the repo before changing. |
| `LLMAborted` propagates up and is treated as a hard failure by `_run_attempt_inner`, masking the user's intent to shut down | Medium | In `_run_attempt_inner`'s `except` chain (`bench/runner.py:420-424`), catch `LLMAborted` and treat it like `AttemptAborted` — set status to `"interrupted"`, not `"error"`. Add a test. |
| SIGINT handler installed too late (after uvicorn binds socket) | Low | Install before `uvicorn.run()`. uvicorn does not install its own SIGINT handler when run via `uvicorn.run(app, …)` (it does only with `--reload`); verify with a quick test that pressing Ctrl+C after install but before the server is reachable still triggers our handler. |
| `os._exit(0)` skips WAL checkpoint and loses committed data | Low | SQLite WAL flushes commits on every transaction; `mark_interrupted()` is the recovery path. Document the assumption in a comment near the `os._exit` call. |
| A second Ctrl+C arrives while `runner.shutdown()` is mid-flight | Low | Make the handler idempotent: a module-level `_shutting_down` flag; second call straight to `os._exit`. |
| `dummy` model (`bench/llm/dummy.py`) does not use `chat()` retry path, so framework tests can't exercise end-to-end abort | Low | Layer 1 unit tests target `ChatModel` directly, not via the dummy. For Layer 2, exercise the handler in isolation (see `test_serve_signal.py`). |

## 8. Sequencing

The two layers are independent enough to land in either order, but the
recommended sequence is:

1. **Layer 1 first** — small, contained, fully unit-testable. Lands the
   `LLMAborted` type that Layer 2 also depends on for clean status
   reporting.
2. **`_run_attempt_inner` abort handling** — one-line `except` clause so
   aborted attempts are recorded as `interrupted`, not `error`. Must
   land with Layer 1.
3. **Layer 2 second** — `Runner.shutdown()` + SIGINT handler. Depends
   on Layer 1 to actually be useful (otherwise setting the abort event
   doesn't interrupt backoffs), but is independently testable.

Each step ends with `python -m pytest framework_tests/` — fast, no GPU.

## 9. Done criteria

- All new tests in §6 pass.
- Existing `framework_tests/` (127 tests as of last commit) still pass.
- `python -m bench serve`, started against a deliberately unreachable
  LLM endpoint, exits within 5 seconds of a single Ctrl+C on the
  developer's machine. (Manual verification — not part of automated
  suite because it requires a real terminal signal.)
- No changes under `legacy/`.
- No real benchmark run was executed during this work.
