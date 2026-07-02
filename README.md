# Yet Another Applied LLM Benchmark — v2

A benchmark of ~150 real-world programming and agentic tasks (originally by
Nicholas Carlini), rebuilt around a **live web app**: start a run, watch every
attempt as it happens, pause when you need your GPU, resume later, and compare
models side by side — all results stored in SQLite the moment they occur.

## Quick start

```bash
uv venv                               # create a virtual environment (.venv)
source .venv/bin/activate             # activate it (or .\.venv\Scripts\activate on Windows)
uv pip install -r requirements.txt    # faster drop-in replacement for pip install -r
cp config.example.yaml config.yaml   # point it at your vLLM/OpenAI-compatible server
python -m bench serve                # → http://127.0.0.1:8123
```

Docker or podman must be running — LLM-generated code executes in a container
built automatically from the repo `Dockerfile` on first use.

Sanity-check the whole stack without a GPU using the built-in `dummy` model:
start a run with model `dummy` in the UI.

## What you can do

- **Live view** — every LLM prompt/response, extracted code block, execution
  output and verdict appears in the UI the second it happens. No more waiting
  hours for a report.
- **Pause / resume** — pause stops dispatching new attempts; the few in-flight
  finish and your GPU is free. Resume continues exactly where it stopped.
  Killing the server mid-run is also fine: on restart the run is `paused` and
  resumable (completed attempts are never re-run).
- **Attempts per task (pass@k)** — run each task N times (1–10); a task counts
  as passed if any attempt passes. Per-attempt results stay visible.
- **Concurrency control** — 1–16 parallel attempts, adjustable live from the
  run page while the run is executing.
- **Compare** — select any runs on the Compare page for a task-by-task matrix
  (updates live while runs execute; "only tasks where results differ" filter).
- **Retry** — re-run any single attempt from its detail page.
- **Sync tasks** — after you add or edit task files, hit **⟳ Sync tasks** on a
  run: it fingerprints each task's source and queues *only* the new and changed
  ones (completed unchanged tasks keep their results), dropping tasks you
  deleted. Then Resume runs just the delta — no full re-run.
- **Thinking / no-think mode** — pick "thinking on" or "no-think" when starting
  a run (sends vLLM's `chat_template_kwargs.enable_thinking` for Qwen3-style
  models). Run the same tasks both ways and compare to see if reasoning helps.

## CLI

```bash
python -m bench serve --port 8123        # web app
python -m bench list-tasks               # discovered tasks
python -m bench run --model qwen3.6-27b --attempts 2 --concurrency 6
                                         # headless; same DB, inspect in UI later
```

## Configuration (config.yaml)

```yaml
models:
  - name: qwen3.6-27b                 # display name
    model: Qwen/Qwen3.6-27B           # id sent to the API
    api_base: http://localhost:8000/v1
    hparams: {temperature: 0.7, max_tokens: 8192}
defaults:
  attempts: 2
  concurrency: 4
  eval_model: null      # judge model; null = the model under test judges itself
sandbox:
  backend: auto         # docker | podman
```

Any OpenAI-compatible endpoint works (vLLM, llama.cpp server, ollama `/v1`,
OpenRouter, OpenAI). Vision tasks are skipped unless `vision_eval_model` is
set (and `pip install selenium pillow` for HTML-rendering tasks).

## Writing a task

Create `tasks/my_task.py`:

```python
from bench.dsl import *

DESCRIPTION = "What this checks."
TAGS = ["code", "python"]

TestMyTask = (
    "Write a python function foo() returning 42"
    >> LLMRun() >> ExtractCode() >> PythonRun("print(foo())")
    >> SubstringEvaluator("42")
)
```

Pipelines chain with `>>`; `&`, `|`, `~` combine evaluators. Extractors yield
several candidates and downstream nodes are tried on each until one path
succeeds. See `bench/dsl.py` for the full node list (LLMConversation for
multi-turn, StartDockerJob/SendStdoutReceiveStdin for interactive terminal
agents, Setup/PyEvaluator for container state, etc.). Use "Reload tasks" via
`POST /api/tasks/reload` or restart the server to pick up new files.

### Agentic (Claude-Code style) tasks

`AgentRun` gives the model a real tool-use loop in its sandbox —
`bash`, `read_file`, `write_file`, `edit_file`, `list_files`, `finish` — and
lets it work autonomously until done, graded on the workspace end-state:

```python
TestFixIt = (
    Setup(make_broken_repo)
    >> "Fix the bug in ./proj so `pytest` passes. Verify before finishing."
    >> AgentRun(max_turns=16)
    >> PyEvaluator(tests_now_pass)
)
```

Tool calls use a portable JSON-in-a-fenced-block protocol (no provider-specific
function-calling API needed), so any local model works. See the `agent_*`
tasks. Every turn and tool observation shows up live in the attempt view.

### Reliability

The LLM client retries `429` (overload) and transient `5xx`/connection errors
with **full-jitter exponential backoff**, honoring `Retry-After` — so a busy
vLLM server slows the run down instead of failing attempts.

## Architecture

```
bench/
  core/nodes.py      pipeline DSL (immutable nodes, per-attempt Context)
  core/agent.py      Claude-Code-style tool-use loop (AgentRun)
  core/extract.py    robust code/JSON/thinking-token parsers
  core/sandbox.py    docker/podman via CLI, one container per attempt
  llm/client.py      OpenAI-compatible client (httpx, 429 backoff, usage)
  registry.py        task discovery from tasks/
  store.py           SQLite (WAL): runs / attempts / steps
  runner.py          thread-pool orchestrator: concurrency, pause/resume
  events.py          thread→asyncio bridge for SSE
  web/app.py         FastAPI REST + SSE
  web/static/        single-file SPA (no build step)
tasks/               ~150 task definitions (+ prompts/ data)
framework_tests/     pytest suite for the framework itself
legacy/              the pre-v2 implementation, kept for reference
```

Run framework tests: `python -m pytest framework_tests/`

## License

GPL v3 — see LICENSE. Task content derives from Nicholas Carlini's
yet-another-applied-llm-benchmark.
