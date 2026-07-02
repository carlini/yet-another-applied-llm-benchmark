# Project instructions — Applied LLM Benchmark v2

## What this is

A live-web-app LLM benchmark. FastAPI + SQLite + thread-pool runner in
`bench/`, ~150 task definitions in `tasks/`, framework tests in
`framework_tests/`. The old implementation lives untouched in `legacy/` —
never modify it, it is reference-only.

## Environment

- Plain `python3` with `pip install -r requirements.txt` (no conda needed).
- Start the app: `python -m bench serve` → http://127.0.0.1:8123
- Framework tests: `python -m pytest framework_tests/` — fast (<10 s), no
  GPU/docker needed (uses the dummy model + FakeSandbox).

## Rules

- **Never run a real benchmark to "test" changes** — real runs need a GPU
  server and take hours. Use the `dummy` model and `framework_tests/`.
- LLM-generated code executes only inside the docker/podman sandbox
  (`bench/core/sandbox.py`, one container per attempt). Don't add code paths
  that execute model output on the host.
- Task files in `tasks/` follow the `from bench.dsl import *` +
  `DESCRIPTION` / `TAGS` / `Test* = pipeline` convention; discovery is
  automatic (`bench/registry.py`).
- Node classes are immutable config; all mutable per-attempt state belongs in
  `bench/core/context.py:Context`. This invariant is what makes concurrent
  attempts safe — keep it.
- Results DB: `results/bench.db` (SQLite, WAL). Schema in `bench/store.py`.
