---
name: bench-change-control
description: >
  Load before making, reviewing, or merging ANY change in this repo — editing
  or renaming files under tasks/, modifying framework code in bench/, touching
  config.yaml / config.example.yaml / Dockerfile / requirements.txt, or being
  tempted to modify legacy/. Answers: "is this change safe?", "does editing a
  task break old results?", "what must be green before merge?", "which rules
  are hard vs just convention?". Symptoms that mean you need this: a task got
  re-queued after a cosmetic edit, cross-run comparisons look wrong after a
  task edit, someone proposes 'testing' a change with a real benchmark run,
  someone proposes running model output outside the container, or a PR/diff
  touches legacy/. Covers change classes, per-class gate checklists, the
  non-negotiables with rationale and incident history, and a pre-merge
  checklist.
---

# bench-change-control

How changes are classified, gated, and reviewed in this repo. Read this
before editing anything; use the pre-merge checklist at the bottom before
declaring a change done.

The repo is a live-web-app LLM benchmark: FastAPI + SQLite + thread-pool
runner in `bench/`, 152 task definitions discovered from `tasks/`
(128 files; some modules define several `Test*` pipelines), fast framework
tests in `framework_tests/`, and the frozen v1 implementation in `legacy/`.

## When NOT to use this skill

| You actually want to... | Load instead |
|---|---|
| Write or improve a task definition | `bench-task-authoring` |
| Triage a failure symptom | `bench-debugging-playbook` |
| Understand why the code is shaped this way | `bench-architecture-contract` |
| Look up a config key or flag | `bench-config-and-flags` |
| Set up the environment / build the image | `bench-build-and-env` |
| Run or operate the benchmark | `bench-run-and-operate` |
| Know what tests to write and how | `bench-validation-and-qa` |
| Learn why a past approach was abandoned | `bench-failure-archaeology` |
| Publish results / make claims | `bench-positioning-and-reproducibility` |

This skill owns only: change classification, the gates per class, the
non-negotiable rules, and the merge checklist.

## Vocabulary (defined once)

- **Task**: one benchmark test, defined in a file under `tasks/` as a
  `Test* = <Node pipeline>` attribute plus `DESCRIPTION`/`TAGS`
  (discovered automatically by `bench/registry.py`).
- **Attempt**: one execution of one task by one model; a run holds N
  attempts per task. Rows live in the `attempts` table (`bench/store.py`).
- **Fingerprint**: `sha256(<task file bytes>)[:16]` computed by
  `_fingerprint_source()` in `bench/registry.py` and stamped onto every
  attempt row (`attempts.fingerprint` column).
- **Task-sync**: `Runner.sync_run()` in `bench/runner.py` — reconciles an
  existing run against the current task set (add new, requeue changed,
  drop removed).
- **Node / Context**: Nodes (`bench/core/nodes.py`) are immutable pipeline
  configuration; all mutable per-attempt state (LLM handles, container,
  conversation, step records) lives in `bench/core/context.py:Context`.
- **Sandbox**: the docker/podman container (`bench/core/sandbox.py`), one
  per attempt, where all LLM-generated code executes.
- **Framework tests**: `python -m pytest framework_tests/ -q` — fast
  (<10 s), no GPU or docker (dummy model + FakeSandbox in
  `framework_tests/fakes.py`).

## Change classes and their gates

### (a) Task changes — files under `tasks/`

First understand the blast radius. The fingerprint is a hash of the file's
**raw bytes**, so the registry cannot tell a comment fix from a scoring
change — **any** source edit (whitespace, typo, docstring) produces a new
fingerprint. Consequences, verified in `bench/runner.py:sync_run()` and
`bench/store.py:reset_task_attempts()`:

- On the next task-sync of any existing run, an edited task is **re-queued:
  its recorded steps are DELETED and all its attempts reset to `queued`**
  with the new fingerprint stamped.
- Runs that are never synced keep their old results, but they were produced
  by a different task version — the cross-run compare view
  (`Store.compare()`) does **not** check fingerprints, so it will silently
  compare apples to oranges. Editing a task therefore breaks cross-run
  comparability for that task, whether or not anyone syncs.

Classify the edit:

| Kind | Definition | Gate |
|---|---|---|
| **Cosmetic** | Behavior-identical: typos in comments, formatting, renaming a local variable | Allowed freely, but batch cosmetic edits together and know the task will still re-queue on sync (fingerprint is byte-level). Don't cosmetically touch a task mid-comparison-campaign. |
| **Semantic** | Changes the prompt, the checker/judge, expected output, pipeline structure, tags that drive selection, or renames the module/`Test*` attr (renames = old task removed + new task added) | Requires an **investigation record first** — see below. |

**Semantic-change gate checklist:**

1. Investigation record exists *before* the edit: what fails today, for how
   many models, and whether the cause is task design vs genuine model
   limitation. The house style is the one used throughout `legacy/TODO.md`
   (per-test entries with Status / Root Cause / Fixes Applied / Findings) —
   the costliest historical failures were "fixes" applied to tasks without
   this analysis. Record it in the same investigation-record style the
   project already uses (see `legacy/TODO.md`; `bench-quality-campaign`
   owns where new records live).
2. The edit addresses the recorded root cause, not just the symptom.
3. `python -m bench list-tasks` still reports **0 module errors** and the
   expected task count.
4. You have stated (in the commit message) that this invalidates prior
   results for the task — reviewers and future comparers need to know.
5. If the task needs the sandbox or vision, the pipeline still reflects it
   (`needs_sandbox`/`needs_vision` are derived automatically from the
   pipeline by `bench/registry.py`; don't hand-set them).

### (b) Framework changes — files under `bench/`

Gate checklist (all required):

1. `python -m pytest framework_tests/ -q` is green.
2. A **new or updated test** in `framework_tests/` covers the change.
   No framework change merges on "it looks right" — the extraction-regex
   wars (commits `d381258`, `67300dc`, `ea23c0e`, `b475e9d`, all hardening
   extraction/judging after regressions) are what happens otherwise.
3. **Node-immutability invariant preserved**: no new mutable state on Node
   instances; anything per-attempt goes in `Context`
   (`bench/core/context.py`). This is what makes concurrent attempts safe.
4. **No code path executes model output on the host.** Today the only
   `subprocess` usage in `bench/` is inside `bench/core/sandbox.py`
   (verified by grep); keep it that way. Model-generated code runs only via
   `Sandbox.run()` / `Sandbox.start_job()` inside a container.
5. Verified with the `dummy` model / `FakeSandbox`, **never** a real
   benchmark run.

### (c) Config and Dockerfile changes

- `config.yaml` is the local instance config; `config.example.yaml` is the
  documented template. If you add/rename a key, update
  `config.example.yaml` and `bench/config.py` together, and add a
  `framework_tests/test_config.py` case. (Key catalog:
  `bench-config-and-flags`.)
- `Dockerfile` (repo root) defines the sandbox image
  (`llm-benchmark-image`, built lazily by `ensure_image()` in
  `bench/core/sandbox.py`). Changing it changes what tools every sandboxed
  task sees — that is a semantic change to **every** `needs_sandbox` task's
  environment, without changing any fingerprint. Treat it like a semantic
  task change: record why, and note that results before/after are not
  comparable for sandbox tasks. Do **not** docker-build to "test" in a
  constrained environment; validate the Dockerfile by review and let the
  one-time lazy build happen on the runner machine.
- `system_prompt` in `config.yaml` (the value, not just the key) is a
  semantic, high-blast-radius change on the same footing as the Dockerfile
  clause above: it alters model behavior for **every** task and every future
  run, for every model, without changing any task's fingerprint — so
  comparability breaks silently and globally, not per-task. Treat it like a
  semantic task change: record why you're changing it, and note explicitly
  that before/after runs are not comparable. Don't reach for a
  `system_prompt` edit to fix one task's spec problem; fix that task's
  `DESCRIPTION` instead.
- `requirements.txt` / `pyproject.toml`: framework tests green after the
  bump is the gate.

### (d) `legacy/` — frozen

Never modified, under any circumstances. It is the reference v1
implementation (CLAUDE.md rule). Its value is precisely that it does not
move: it is the baseline for "what did v1 do here?" and the archive of
investigation records (`legacy/TODO.md`). If legacy behavior looks wrong,
document the discrepancy in v2's docs — do not fix it in place. A diff
touching `legacy/` fails review automatically.

### (e) Docs (`README.md`, `CLAUDE.md`, skill files)

Low ceremony: edit freely, keep claims true. Two rules:

1. `CLAUDE.md` is the contract — a doc change that weakens a
   non-negotiable below is not a doc change, it's a policy change; don't
   make it unilaterally.
2. Skills follow "one home per fact": don't duplicate another skill's
   content, cross-reference it by name.

## Non-negotiables

These come from `CLAUDE.md` (hard constraints) plus invariants verified in
source. Everything else in this repo is negotiable; these are not.

| Rule | Rationale | Evidence / incident |
|---|---|---|
| Never run a real benchmark to "test" changes | Real runs need a GPU server and take hours; they are also non-deterministic, so they can't confirm a code change anyway | CLAUDE.md rule; framework tests exist for exactly this (`framework_tests/fakes.py` dummy model + FakeSandbox, 127 tests added in `88632a9`) |
| LLM-generated code executes only inside the docker/podman sandbox | Security boundary: benchmark tasks deliberately elicit arbitrary code (bash, C, SQL, interactive jobs); the host must never run it | CLAUDE.md rule; implemented as one-container-per-attempt in `bench/core/sandbox.py` — the only `subprocess` call site in `bench/` (verified 2026-07-03) |
| Nodes immutable; all mutable per-attempt state in `Context` | Concurrent attempts of the same task share the same Node objects; shared mutable state = races | CLAUDE.md rule; stated in `bench/core/nodes.py` and `bench/core/context.py` module docstrings. v1's parallelism/logging races cost real debugging time (`ea23c0e` "Fix parallel scheduling", `991dc72` parallel-logging noise) |
| Results DB history is not rewritten | `results/bench.db` is the record backing every published comparison; the only sanctioned mutations are the Store APIs (requeue/sync), which are explicit and fingerprint-stamped | Schema and mutation surface in `bench/store.py`; task-sync (`88632a9`) exists precisely so stale results are invalidated *visibly* (re-queued) rather than silently edited |
| `legacy/` is reference-only, never modified | Frozen baseline + investigation archive; its worth is immutability | CLAUDE.md rule. The Go rewrite (`b718080`, reverted in `938a647`) is the cautionary tale for big-bang replacement of working reference code |
| Semantic task edits require an investigation record first | The benchmark's hardest live problem is spec quality; "fixes" without root-cause analysis caused universal-failure tasks to be mislabeled as model limitations (and vice versa) | `legacy/TODO.md` — 13 documented investigations where the root cause was ambiguous specs or broken infrastructure, not the models (e.g. SqlExplore, ImplementAssembly, PythonChessGamePrefix) |

## The culture note: low ceremony everywhere else

There are **no unwritten rules** beyond `CLAUDE.md` (maintainer's stated
position, 2026-07-03). If a change is not gated by a class checklist above
and doesn't touch a non-negotiable, it is allowed without ceremony: no
issue required, no design doc, no approval ritual, no waiting. Refactor,
rename, add a helper, improve a log line — just keep framework tests green
and commit. Do not invent process this document doesn't require, and do
not treat this document as license to route around the gates it does
require.

## Pre-merge checklist (run top to bottom)

| # | Check | Command / how |
|---|---|---|
| 1 | Diff touches `legacy/`? → **stop**, revert those hunks | inspect diff |
| 2 | Framework tests green | `python -m pytest framework_tests/ -q` |
| 3 | Task registry loads clean (152 tasks / 0 module errors, adjusted for intentional adds/removes) | `python -m bench list-tasks` |
| 4 | If `bench/` changed: a test in `framework_tests/` covers the change | inspect diff — new/changed test present |
| 5 | If `bench/` changed: no new mutable Node state; per-attempt state in `Context` only | review diff against `bench/core/nodes.py` / `context.py` |
| 6 | If `bench/` changed: no execution of model output outside `bench/core/sandbox.py` | `grep -rn subprocess bench --include=*.py \| grep -v sandbox.py` → empty |
| 7 | If `tasks/` changed semantically: investigation record exists and commit message flags result invalidation | inspect commit message + record |
| 8 | If `tasks/` changed at all: you accept the task will re-queue on next sync of existing runs | acknowledged |
| 9 | If config keys changed: `config.example.yaml` + `bench/config.py` + `test_config.py` all updated | inspect diff |
| 10 | If `Dockerfile` changed: treated as semantic change to all sandbox tasks; rationale recorded | inspect commit message |
| 11 | No real benchmark run, `bench serve` against production DB, or docker build was used to "verify" | verified with dummy model / FakeSandbox only |
| 12 | Docs touched by the change updated (and no fact duplicated from a sibling skill) | inspect diff |

## Provenance and maintenance

All facts verified against the working tree on **2026-07-03**. Volatile
facts and how to re-verify:

- **152 tasks, 0 module errors; 128 files in tasks/** (2026-07-03):
  `python -m bench list-tasks` (last log line).
- **Framework test count/status** (2026-07-03: 127 tests; all pass on a
  normal dev checkout per commit `88632a9`; in some sandboxed/mounted
  checkouts 6 fail with environment-specific
  `OSError('source code not available')` from `inspect.getsource` — not a
  code bug): `python -m pytest framework_tests/ -q`.
- **Fingerprint = sha256 of file bytes, first 16 hex chars** (2026-07-03):
  read `_fingerprint_source` in `bench/registry.py`.
- **Sync semantics (requeue deletes steps, resets attempts)** (2026-07-03):
  read `sync_run` in `bench/runner.py` and `reset_task_attempts` in
  `bench/store.py`.
- **`compare()` ignores fingerprints** (2026-07-03): read
  `Store.compare()` in `bench/store.py`.
- **Only `subprocess` site in `bench/` is sandbox.py** (2026-07-03):
  `grep -rn subprocess bench --include=*.py | grep -v sandbox.py`.
- **Sandbox config keys `backend`/`image`/`network`** (2026-07-03):
  `grep -A3 '^sandbox:' config.example.yaml`.
- **Cited commits** (`b718080`/`938a647` Go rewrite + revert, `d381258`,
  `67300dc`, `ea23c0e`, `b475e9d` extraction/judge hardening, `991dc72`
  logging noise, `b95801b` endless generation, `dadb377` agentic + 429
  backoff, `88632a9` task-sync + tests): `git log --oneline | grep <sha>`.
- **Maintainer culture position** ("no unwritten rules beyond CLAUDE.md",
  low ceremony) is a stated position as of 2026-07-03, not derivable from
  code — re-confirm with the maintainer if this skill is older than the
  latest CLAUDE.md revision.
