---
name: bench-build-and-env
description: >
  Recreate the working environment for the applied LLM benchmark from scratch
  and verify it. Load this skill for: fresh checkout / first-time setup,
  dependency or venv problems (pip, uv, PEP 668, missing pytest), docker or
  podman sandbox-image problems (backend detection, llm-benchmark-image build),
  "it works on my machine" discrepancies (network-mount test failures, port
  8123 conflicts, config.yaml vs config.example.yaml), and any "how do I get
  this running?" question. Stops at "environment verified" — actually running
  benchmarks lives in bench-run-and-operate.
---

# bench-build-and-env — environment setup and verification

Goal: from a bare machine to a checkout where the CLI answers, all framework
tests pass, and (optionally, for real runs) the container sandbox works.
Everything below is verified against the code — file references are
repo-relative.

**When NOT to use this skill:**
- Runtime failures during an actual benchmark run (attempts erroring, model
  API problems) → `bench-debugging-playbook`.
- What each `config.yaml` key means / how to configure models → `bench-config-and-flags`.
- Starting the server, launching and managing runs → `bench-run-and-operate`.
- Making code changes safely (dummy-model dev loop rules) → `bench-change-control`.
- Writing new tasks → `bench-task-authoring`.

## 1. Prerequisites

| Requirement | Version / detail | Needed for | Verified where |
|---|---|---|---|
| Python | >= 3.10 (`requires-python` in `pyproject.toml`; 3.10.12 confirmed working) | everything | `pyproject.toml` |
| `uv` | any recent — README's preferred installer; plain `pip` inside a venv works identically | dep install | `README.md` quick start |
| git | any | clone | — |
| docker **or** podman | daemon/machine actually running | **only real sandboxed runs** — NOT framework tests (they monkeypatch `Sandbox` with `framework_tests/fakes.py:FakeSandbox`) | `bench/core/sandbox.py`, `framework_tests/` |
| GPU / model server | none for dev | see section 5 | — |

Jargon, defined once:
- **sandbox** — a docker/podman container (one per attempt) where LLM-generated
  code executes. Implemented in `bench/core/sandbox.py`, pure CLI, no docker SDK.
- **FakeSandbox** — in-memory stand-in used by `framework_tests/`; this is why
  tests need no container backend.
- **dummy model** — built-in scripted model (`provider: dummy` in config) for
  exercising the stack without a GPU.

## 2. Setup runbook

Run every command **from the repo root** — task discovery imports the `tasks`
package relative to the working directory (`bench/registry.py`), and config is
resolved against `os.getcwd()` (`bench/config.py`).

```bash
# 1. Clone (substitute your remote)
git clone <repo-url> yet-another-applied-llm-benchmark
cd yet-another-applied-llm-benchmark

# 2. Virtual environment (uv path, per README)
uv venv                            # creates .venv
source .venv/bin/activate          # .\.venv\Scripts\activate on Windows

# 3. Install runtime deps
uv pip install -r requirements.txt

# 4. Install pytest — it is COMMENTED OUT in requirements.txt (dev group
#    in pyproject.toml). Without this, step (c) of the gauntlet fails.
uv pip install pytest

# 5. Config file (the app reads config.yaml / config.yml, never the example)
cp config.example.yaml config.yaml
# Edit models[].api_base etc. — key meanings: see bench-config-and-flags.
# The example already includes the no-GPU `dummy` model entry.
```

Plain-pip alternative for steps 2–4 (must still be a venv — see trap (b)):

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
pip install pytest
```

Optional extras (only for vision/HTML-rendering tasks, otherwise skip):
`pip install selenium pillow` and set `vision_eval_model` in config —
vision tasks are skipped when it's unset (`README.md`).

## 3. Verification gauntlet

Run all four in order; each has an exact expected shape (observed 2026-07-03).

**(a) CLI answers**

```bash
python -m bench --help
```
Expect usage listing the three subcommands: `{serve,run,list-tasks}` plus
`--config` and `-v/--verbose` flags.

**(b) Task discovery**

```bash
python -m bench list-tasks
```
Expect an INFO log line
`bench.registry: Registry: 152 tasks from tasks (0 module errors)`
followed by one line per task (🐳 = needs sandbox, 👁 = needs vision).
The count drifts as tasks are added — 152 as of 2026-07-03; what matters is
**`0 module errors`** and no "module(s) failed to import" block on stderr.
No `config.yaml` is needed for this step.

**(c) Framework tests — no GPU, no docker**

```bash
python -m pytest framework_tests/ -q
```
Expect all tests passing in under 10 s (currently 127 tests, 2026-07-03) on a
normal local checkout. If you see exactly a handful of `OSError: could not get
source code` failures, read trap (a) before touching any code.

**(d) Container backend — only if you will do real sandboxed runs**

```bash
docker info      # or: podman info — exit code 0 means the backend is usable
```
`bench/core/sandbox.py:detect_backend()` does exactly this: for
`sandbox.backend: auto` it tries **podman first, then docker**, accepting the
first whose `<backend> info` exits 0. Set `sandbox.backend: docker` (or
`podman`) in `config.yaml` to force one.

The image is **built automatically on first sandbox use**: `ensure_image()`
checks `<backend> images -q llm-benchmark-image` and, if empty, runs
`<backend> build -t llm-benchmark-image <repo-root>` using the repo
`Dockerfile` (ubuntu:22.04 + Python 3.12 + numpy/scipy/torch/jax + Rust +
Swift — a large one-time build). To prebuild manually so the first run isn't
slow:

```bash
docker build -t llm-benchmark-image .      # or podman build ...
```

The image name is configurable as `sandbox.image` (default
`llm-benchmark-image`, `bench/config.py`).

Environment verified. To actually run anything, hand off to
`bench-run-and-operate`.

## 4. Known traps

| Trap | Signature | Fix |
|---|---|---|
| (a) Network-mounted / unusual checkout | `python -m pytest framework_tests/` fails ~6 tests (test_agent, test_agent_edge, test_nodes) with `OSError: could not get source code` from `inspect.getsource` — reached via `bench/core/nodes.py:423`, which serializes `Setup`/`PyEvaluator` callables by source | **Environmental, not a code bug.** All 127 pass on a normal local-disk checkout. Don't "fix" the code; move the checkout to local disk or ignore exactly these failures on mounts |
| (b) PEP 668 "externally-managed-environment" | `pip install` refuses outside a venv on modern OS Pythons | Always use `uv venv` or `python3 -m venv .venv` first (runbook step 2) |
| (c) Docker daemon / podman machine not running | `SandboxError: No working container backend found. Install docker or podman and make sure the daemon/machine is running (sandbox.backend in config.yaml).` — raised because `<backend> info` failed, timed out (20 s), or the binary isn't on PATH | Start Docker Desktop / `podman machine start`; re-check with `docker info` / `podman info` |
| (d) Port 8123 already in use | `python -m bench serve` dies with an "address already in use" bind error. 8123 is also **Home Assistant's default port** — a common collision on home-lab machines | `python -m bench serve --port 8124` (`--port` verified in `bench/__main__.py`) |
| (e) Edited `config.example.yaml` instead of `config.yaml` | Changes silently ignored; app runs with defaults/empty model list | `bench/config.py` loads only `config.yaml` / `config.yml` (or `--config PATH`). Copy the example, edit the copy |
| (f) pytest missing after "installing everything" | `No module named pytest` right after a clean `pip install -r requirements.txt` | It's deliberately commented out in `requirements.txt` (dev-only). `pip install pytest` (runbook step 4) |
| (g) Commands run outside the repo root | `list-tasks` reports the `tasks` package failed to import; config not found | `cd` to the repo root; the `tasks` package and `config.yaml` resolve relative to cwd |
| (h) `auto` backend picks podman unexpectedly | Both backends installed; runs use podman while you were debugging docker images | `auto` order is podman → docker (`detect_backend`). Pin `sandbox.backend: docker` in `config.yaml` |

## 5. What needs the GPU server

Nothing in development. The dev loop is `dummy` model + `FakeSandbox` +
`framework_tests/` — that is a hard rule (root `CLAUDE.md`: never run a real
benchmark to "test" changes; see `bench-change-control`). Real benchmark runs
need only an OpenAI-compatible endpoint (vLLM, llama.cpp server, ollama `/v1`,
OpenRouter, OpenAI) configured under `models:` in `config.yaml`
(`bench-config-and-flags` for details) plus a working container backend
(section 3d). The GPU lives behind that endpoint, never on the machine running
the benchmark.

## Provenance and maintenance

Written 2026-07-03 against the code at that date. Verified by executing:
`python -m bench --help`, `python -m bench list-tasks` (152 tasks, 0 errors),
`python -m pytest framework_tests/ -q` (127 tests; 6 environment-only failures
on a network mount, all pass locally), and by reading `README.md`,
`requirements.txt`, `pyproject.toml`, `Dockerfile`, `bench/config.py`,
`bench/__main__.py`, `bench/registry.py`, `bench/core/sandbox.py`.

Re-verify after significant changes:

```bash
python -m bench --help                     # subcommands still {serve,run,list-tasks}?
python -m bench list-tasks 2>&1 | head -1  # task count + "0 module errors"
python -m pytest framework_tests/ -q       # all pass, <10 s
grep -n requires-python pyproject.toml     # Python floor still >=3.10?
grep -n DEFAULT_IMAGE bench/core/sandbox.py  # image name still llm-benchmark-image?
```
