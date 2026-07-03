---
name: bench-run-and-operate
description: >
  Run and operate the applied LLM benchmark: start the web server, launch
  headless or UI runs, pause/resume/stop/force-stop semantics, live SSE view,
  syncing tasks into an existing run, comparing runs, adjusting concurrency
  mid-run, and where results/logs/artifacts land on disk. Load this when
  starting or operating a benchmark run, using the web UI at :8123, scripting
  the REST API, resuming after a crash or Ctrl-C, running the dummy model as a
  safe demo, or answering "where did my results go".
---

# Running and operating the benchmark

Everything here is verified against the source as of the date in
"Provenance and maintenance" below. All commands run from the repo root with
the venv active (`source .venv/bin/activate`). Setup itself (venv, deps,
config.yaml, docker image) lives in **bench-build-and-env** — do that first.

Vocabulary: a **run** is one (model, task-set, attempts, concurrency)
execution; an **attempt** is one try of one task (pass@k = `attempts` tries
per task, task passes if any attempt passes); a **step** is one pipeline node
execution inside an attempt (LLM call, code extraction, sandbox exec,
evaluator verdict).

## When NOT to use this skill

- Changing config knobs / what a flag *means* semantically → **bench-config-and-flags**
- Environment setup, requirements, docker image build → **bench-build-and-env**
- Querying `results/bench.db`, scoring analysis → **bench-diagnostics-and-tooling** / **bench-analysis-toolkit**
- A run misbehaves (hangs, errors, weird verdicts) → **bench-debugging-playbook**
- Writing or editing tasks → **bench-task-authoring**
- How the runner/store/pipeline work internally → **bench-architecture-contract**
- Reviewing/committing changes → **bench-change-control**

**Hard rule (CLAUDE.md):** never run a real benchmark to "test" changes. Real
runs need a GPU-backed OpenAI-compatible endpoint and take hours. Use the
`dummy` model and `framework_tests/` for verification.

## 1. Command anatomy

Entry point: `bench/__main__.py`. Two **global** flags go *before* the
subcommand:

| Flag | Default | Effect |
|---|---|---|
| `--config PATH` | `None` → tries `config.yaml`, then `config.yml` in cwd | Which config file to load (serve and run) |
| `-v` / `--verbose` | off | Log level DEBUG instead of INFO (stderr) |

### `python -m bench serve`

| Flag | Default | Effect |
|---|---|---|
| `--host` | `127.0.0.1` | Bind address |
| `--port` | `8123` | Bind port |

Starts uvicorn (its own log level is hardcoded to `warning`) and prints the
UI URL. That is the complete flag set — there is no `--reload`, no workers
flag. On boot the store runs `mark_interrupted()`: any attempt still
`running` from a previous session becomes `interrupted`, and any
`running`/`pausing` run becomes `paused` (i.e. resumable).

```bash
python -m bench serve                       # http://127.0.0.1:8123
python -m bench --config other.yaml serve --port 9000
```

Do not start this as an unattended long-running process from an agent
session; a human runs it in a terminal.

### `python -m bench run` (headless)

| Flag | Default | Effect |
|---|---|---|
| `--model NAME` | **required** | Model `name:` from config.yaml, or ad-hoc `name@http://host:port/v1` |
| `--attempts N` | `defaults.attempts` from config | Attempts per task (pass@k) |
| `--concurrency N` | `defaults.concurrency` from config | Parallel attempts |
| `--tags a,b` | none | Only tasks having at least one of these tags |
| `--tasks a,b` | none | Only these tasks; matches full name (`print_hello.TestPrintHello`) or module short name (`print_hello`) |

There is **no** thinking-mode, eval-model, or hparams flag on the CLI —
those exist only via the UI / `POST /api/runs`. The command creates the run,
starts it, and prints a 2-second status ticker. **Ctrl-C pauses** (in-flight
attempts finish, run status → `paused`); resume later from the web UI or
`POST /api/runs/{id}/resume`. Results land in the same `results/bench.db`
the server uses.

```bash
python -m bench run --model dummy --tasks aws_ipv6            # sandbox-free
python -m bench run --model qwen3.6-27b --attempts 2 --concurrency 6 --tags agent
```

### `python -m bench list-tasks`

Prints one line per discovered task: marker column, name, tags.

- `🐳` = task needs the container sandbox (docker/podman must be running)
- `👁` = task needs a vision eval model (`defaults.vision_eval_model`), else it is skipped
- import errors in task modules are listed on stderr at the end

## 2. Web UI tour

Single-file SPA at `bench/web/static/index.html`, served at `/`. Hash
routing: `#/` home, `#/run/{id}`, `#/attempt/{id}`, `#/tasks`,
`#/compare?ids=1,2`.

**Starting a run (home page).** Form fields: model (dropdown populated from
config.yaml), optional run name (auto: `model · YYYY-MM-DD HH:MM`, plus
`· thinking`/`· no-think` if forced), attempts per task (input clamped
1–10), concurrency (input clamped 1–16), thinking mode (model default /
thinking on / no-think — sends vLLM `chat_template_kwargs.enable_thinking`
via `extra_body`; harmless for models that ignore it), and an optional
multi-select **tag** filter. Explicit task-name subsets are API/CLI only —
the UI form filters by tags. Warnings shown here: no judge model configured
(judge tasks self-grade), no vision model (vision tasks will be skipped).

**Live view.** The whole UI listens to one SSE stream (`/api/events`).
Event types published by the backend: `run` (status/concurrency/sync
changes), `attempt` (queued/running/passed/failed/error/skipped, duration),
`step` (kind, node, ok, 600-char output preview), `log` (e.g. model setup
failure). Attempt pages update step-by-step as pipeline nodes finish; slow
consumers just miss events and reconcile via REST on refresh.

**Pause / resume — exact semantics** (from `bench/runner.py`):

- **Pause** stops dispatching new attempts. In-flight attempts run to
  completion (status `pausing` while they drain, then `paused`). Nothing is
  killed.
- **Resume** (same endpoint as start) picks the queue back up. Completed
  attempts are **never** re-run — only `queued` and `interrupted` ones run.
- **Killing the server mid-run = a resumable pause.** On next boot,
  `mark_interrupted()` flips still-`running` attempts to `interrupted`
  (they re-queue with cleared steps on resume) and the run to `paused`.
- **Stop** (`■ Stop` button): graceful — every still-queued attempt is
  marked `skipped` ("run stopped"), in-flight attempts finish, run status →
  `stopped`.
- **Force-stop** (API only — there is no UI button): sets an abort event;
  in-flight attempts abort at the next pipeline-node boundary, get status
  `interrupted`, and will re-run on resume.

**Mid-run concurrency.** The run page has a live concurrency input (1–16 in
the UI; the backend clamps to 1–32). Takes effect on the next dispatch —
running attempts are unaffected.

**Retry.** Any attempt's detail page has `↻ Retry`: re-queues that single
attempt (steps cleared) and resumes the run.

**⟳ Sync tasks** (run page; run must be paused/completed/stopped, the
endpoint rejects `running`/`pausing`). Reloads the task registry, then
reconciles the run against the current task set using per-task source-file
SHA-256 fingerprints:

- **new** tasks matching the run's original filter → attempts added, queued
- **changed** fingerprint → all that task's attempts re-queued (old steps deleted)
- **deleted** tasks → attempts removed from the run
- **unchanged** completed tasks → results kept, untouched
- a `completed`/`stopped` run with deltas is re-opened as `paused`; sync
  never auto-starts — press Resume to run just the delta (the UI offers this
  in a confirm dialog).

**Tasks page** (`#/tasks`): browsable list of discovered tasks. Task reload
without restart: `POST /api/tasks/reload` (also implied by sync).

**Compare page** (`#/compare`): check any set of runs → task-by-task matrix
of `passed/total` attempts per run, updating live while runs execute, with an
"only tasks where results differ" checkbox filter.

**Delete run**: allowed only when not `running`/`pausing`; cascades to
attempts and steps.

## 3. API quick reference

All routes defined in `bench/web/app.py`. JSON in/out unless noted.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/state` | Models, defaults, tags, task count, import errors, config warnings |
| GET | `/api/tasks` | All discovered tasks (name, tags, needs_sandbox, needs_vision, fingerprint) |
| POST | `/api/tasks/reload` | Re-import task modules, reload registry |
| GET | `/api/runs` | All runs with progress counts |
| POST | `/api/runs` | Create run. Body: `{model, name?, attempts?, concurrency?, tasks?, tags?, eval_model?, hparams?, thinking?, autostart?}` (autostart default true) |
| GET | `/api/runs/{id}` | Run + summary + attempts + live dispatcher state |
| POST | `/api/runs/{id}/start` | Start / resume (same handler) |
| POST | `/api/runs/{id}/resume` | Alias of start |
| POST | `/api/runs/{id}/pause` | Stop dispatching, let in-flight finish |
| POST | `/api/runs/{id}/stop` | Skip queued, finish in-flight, status `stopped` |
| POST | `/api/runs/{id}/force-stop` | Abort in-flight at next node boundary (re-queued as `interrupted`) |
| PATCH | `/api/runs/{id}` | Body `{concurrency: N}` — live adjust |
| POST | `/api/runs/{id}/sync` | Reconcile vs current task files; returns `{added, changed, removed, unchanged}` |
| DELETE | `/api/runs/{id}` | Delete run (400 if running/pausing) |
| GET | `/api/attempts/{id}` | Attempt + task + full step list |
| POST | `/api/attempts/{id}/retry` | Re-queue one attempt (then resume the run to execute it) |
| GET | `/api/compare?runs=1,2,3` | Cross-run per-task pass matrix |
| GET | `/api/events` | SSE stream; optional `?run_id=N` filter; 15 s keepalives |
| GET | `/` | The SPA |

Scripting example (create a paused run with an explicit task subset —
something the UI form doesn't expose):

```bash
curl -s -X POST localhost:8123/api/runs -H 'Content-Type: application/json' \
  -d '{"model":"dummy","tasks":["print_hello"],"attempts":2,"autostart":false}'
curl -s -X POST localhost:8123/api/runs/1/start
```

## 4. Where things land

- **`results/bench.db`** — SQLite, WAL mode. Three tables: `runs` (one row
  per run: model, status, config JSON), `attempts` (one row per task×attempt:
  status, tokens, fingerprint, timestamps), `steps` (one row per pipeline node
  execution: input/output text capped at 400 k chars each). Schema in
  `bench/store.py`; querying it is **bench-diagnostics-and-tooling**'s job.
  Path comes from `db_path` in config.yaml (default `results/bench.db`)
  resolved **relative to the cwd** — always launch from the repo root or
  you'll silently create a second DB. WAL sidecars `bench.db-wal` /
  `bench.db-shm` appear next to it; they are normal, don't delete them.
- **Logs** — stderr/stdout only. `logging.basicConfig` in `__main__.py`
  (INFO, or DEBUG with `-v`); uvicorn access logs are suppressed
  (`log_level="warning"`). No log file is written anywhere.
- **Containers** — one sandbox container per attempt (image
  `llm-benchmark-image`, built from the repo `Dockerfile` on first use),
  removed with `rm -f` in a background thread when the attempt ends. A hard
  crash can leave strays: `docker ps` and clean up manually.
- **Host temp files** — only `SeleniumDraw` (vision tasks) writes a
  `NamedTemporaryFile(..., suffix=".html", delete=False)` to `$TMPDIR` for
  headless-Chrome rendering; these are not cleaned up. Nothing else in the
  run path writes outside `results/` and the containers.

## 5. Operational rules

**Safe demo (no GPU).** `config.example.yaml` ships a `dummy` model entry
(`provider: dummy`) — it must be present in your `config.yaml` for
`--model dummy` to work (model names are resolved against config; the dummy
is special-cased in `build_model`, not in config loading). The dummy answers
every prompt with canned text, so most tasks *fail* — the point is exercising
the machinery, not scoring.

```bash
# sandbox-free tasks (no 🐳 marker) — no docker needed at all:
python -m bench run --model dummy --tasks aws_ipv6,baking_help,base64_qanda
# full-stack smoke test incl. the container sandbox (docker/podman must run;
# print_hello is a 🐳 task — first use builds the image, which is slow):
python -m bench run --model dummy --tasks print_hello
```

If a selected task needs the sandbox (🐳 in `list-tasks`) and no
docker/podman daemon is reachable, that attempt ends in status **`error`**
("No working container backend found…") — it is *not* skipped; the run
itself continues. If docker *is* running, the first sandbox attempt triggers
a one-time image build (slow). To demo with zero docker involvement, pick
non-🐳 tasks via `--tasks`. Vision (👁) tasks are the only auto-skip:
skipped when no `vision_eval_model` is configured.

**Real run checklist** (human decision — hours of GPU time):

1. Inference endpoint up and OpenAI-compatible; `config.yaml` `models:` entry
   points at it (see **bench-config-and-flags** for knobs; the client retries
   429/5xx with backoff, so a busy server slows rather than fails).
2. Set `defaults.eval_model` to a *different* model than the one under test,
   or LLM-judged tasks self-grade (the UI warns about this).
3. Docker or podman daemon running; image built (first 🐳 attempt builds it).
4. Start from the repo root so results accumulate in the canonical
   `results/bench.db`.
5. Expect hours; pause any time to free the GPU, resume later.

**Mid-run interventions** — all safe by design: adjust concurrency (PATCH or
the run-page input), pause/resume, retry single attempts, sync tasks after
editing task files (pause first). Force-stop when in-flight attempts must die
now and you accept re-running them.

**What NOT to do:**

- Don't delete or move `bench.db` (or its `-wal`/`-shm` sidecars) while a
  server or headless run is up.
- Don't run **two dispatching processes** (two `serve`s, or `serve` +
  `run`) against the same DB. WAL handles concurrent SQLite access, but each
  process boot calls `mark_interrupted()` — it would mark the *other*
  process's in-flight attempts as interrupted — and two dispatchers can
  double-run attempts. Nothing in the code coordinates multiple processes.
  Read-only inspection from another process (e.g. `sqlite3 results/bench.db`)
  is fine under WAL.
- Don't start runs from a different cwd (creates a shadow DB).
- Don't "test" changes with a real model — dummy + `framework_tests/` only.

## 6. Headless + UI combo

`python -m bench run` and `python -m bench serve` load the same config and
therefore open the same `results/bench.db`; the run subcommand's help string
says exactly this ("results land in the same DB"). Standard pattern:

```bash
python -m bench run --model qwen3.6-27b --attempts 2   # overnight, no UI
# later (after the run finished or you Ctrl-C-paused it):
python -m bench serve                                   # inspect / resume / compare at :8123
```

Sequence them, don't overlap them (see rule above): while the headless run
is executing, don't also have a server dispatching. A Ctrl-C'd headless run
shows up as `paused` in the UI and resumes with one click.

## Provenance and maintenance

Written 2026-07-03 against the current source. Every flag, route, and
behavior above was verified by reading `bench/__main__.py`, `bench/runner.py`,
`bench/store.py`, `bench/config.py`, `bench/registry.py`,
`bench/core/sandbox.py`, `bench/llm/{client,dummy}.py`,
`bench/web/app.py`, `bench/web/static/index.html`, `config.example.yaml`,
and `README.md`, plus live `--help` output.

Re-verify after framework changes:

```bash
python -m bench --help && python -m bench run --help && python -m bench serve --help
grep -n '@app\.\(get\|post\|patch\|delete\)' bench/web/app.py          # route table
grep -n 'min="1" max=' bench/web/static/index.html                     # UI clamps (attempts 10, concurrency 16)
grep -n 'MAX_WORKERS\|STEP_PREVIEW' bench/runner.py                    # backend clamps/preview
grep -n 'db_path' bench/config.py config.example.yaml                  # artifact paths
python -m pytest framework_tests/ -q                                   # behavior still holds
```
