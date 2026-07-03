---
name: bench-failure-archaeology
description: >
  Historical chronicle of every major investigation, dead end, rejected fix,
  and revert in this benchmark repo. Consult BEFORE re-attempting a rewrite
  ("port it to Go/Rust for speed"), re-fixing code extraction, re-tuning
  retry/backoff, re-adding an LLM response cache or docker pool, or
  investigating a task that "seems broken" or fails for every model — check
  here first whether this battle is already settled. Also covers why v2 exists
  and what died with legacy/.
---

# Bench failure archaeology

This skill is the historical annex to `bench-debugging-playbook`. That skill
tells you how to triage a live failure; this one tells you which failures were
already triaged, what the root cause turned out to be, and which "obvious"
fixes were tried and rejected. Every claim below cites a commit hash or a file
you can inspect yourself.

Jargon used throughout (defined once):

- **v1 / legacy** — the original single-process benchmark (`evaluator.py`,
  `main.py`, `llm.py`, `docker_controller.py`), frozen under `legacy/`.
  Reference-only; never modify it.
- **v2 / bench** — the current engine under `bench/` (FastAPI + SQLite +
  thread-pool runner), introduced by commit `426f2f1`.
- **Extraction** — heuristics that pull runnable code / a final answer out of
  free-form LLM text (v1: `legacy/evaluator.py`; v2: `bench/core/extract.py`).
- **Thinking tokens** — reasoning-model output (`<think>...</think>`,
  `reasoning_content`, Harmony channels) that must be stripped before
  extraction and must not eat the token budget.
- **Judge** — a second LLM that grades free-form answers (`LLMRun` with a
  check prompt).

## When NOT to use this skill

| You want to... | Use instead |
| --- | --- |
| Triage a failure happening right now | `bench-debugging-playbook` |
| Change engine code safely | `bench-change-control`, `bench-architecture-contract` |
| Write or fix a task definition | `bench-task-authoring` |
| Run the app, flags, env setup | `bench-run-and-operate`, `bench-config-and-flags`, `bench-build-and-env` |
| Inspect results / DB | `bench-analysis-toolkit`, `bench-diagnostics-and-tooling` |
| Test-quality campaigns, validation | `bench-quality-campaign`, `bench-validation-and-qa` |
| Eval-design theory, research direction | `llm-eval-reference`, `bench-research-frontier`, `bench-research-methodology` |

## Quick-reference index

| # | Topic | One-line verdict | Status |
| --- | --- | --- | --- |
| 1 | Go rewrite (`go/`, cgo bridge) | Tried 2025-08-22, fully reverted next day | RETIRED-IDEA |
| 2 | Extraction regex wars | Multi-episode saga; heuristic, never "done"; guarded by 37 regression tests | MITIGATED |
| 3 | Parallelism & logging races (v1) | Fixed piecemeal in v1; v2 replaced the whole model | FIXED (v1) / RETIRED (design) |
| 4 | Thinking tokens, deep-merge bug, 429 backoff | All fixed with tests in v2 | FIXED |
| 5 | The v2 rewrite itself | Pickle+batch-HTML v1 loop replaced by live SQLite web app | SUCCEEDED |
| 6 | Chrome/Selenium subsystem | Survived into v2 (`SeleniumDraw` in `bench/core/nodes.py`); host-side fragility remains | MITIGATED |
| 7 | Spec-ambiguity investigations (legacy/TODO.md) | Many "universal failures" were spec gaps, not model limits | MIXED (per-task table below) |
| 8 | Branch `origin/patch-1` | Not a dead end — merged into main via PR #21 in 2024; stale ref only | RETIRED (merged) |
| 9 | LLM cache + docker pool (`2aa3e9d`) | v1-only; deliberately absent from v2 | RETIRED-IDEA (v2) |

Reproduce the raw timeline any time with:

```
git log --reverse --date=short --pretty='%h %ad %s'
git show --stat <hash>        # scale of a change
git show <hash> -- <file>     # the actual fix
```

---

## 1. The Go rewrite dead end

- **SYMPTOM**: Desire for "reliability, speed, performance and robustness" —
  the literal commit message.
- **WHAT WAS ATTEMPTED**: `b718080` (2025-08-22) started porting evaluators
  and the thinking-token handler to Go: `go/evaluators.go`,
  `go/thinking_handler.go`, cgo headers (`libevaluators.h`,
  `libthinking_handler.h`), Python shims `evaluators_go.py` /
  `thinking_handler_go.py`, a Makefile — 15 files, +1562/−166. It even
  deleted the Python test `unittests/test_strip_think.py` in favor of Go
  tests.
- **OUTCOME**: `938a647` (2025-08-23, one day later) is a clean full revert
  ("This reverts commit b718080..."), restoring `test_strip_think.py`.
- **WHY ABANDONED**: The commits do not state a reason (label: inference).
  The evidence-backed observation: the benchmark's hot path is LLM API
  latency (minutes per call — see `b475e9d` raising the hang threshold to
  600s because "LLM API calls routinely take 2-5 minutes") and docker
  container churn, not evaluator CPU. A cgo bridge added build complexity
  for a non-bottleneck. The real performance problem was later solved
  architecturally by v2 (entry 5), not by a faster language.
- **STATUS**: RETIRED-IDEA.
- **Do not re-attempt** a "rewrite the evaluators in a faster language" plan
  without reading `git show b718080` and `git show 938a647` and profiling
  where wall-clock time actually goes (network + docker). Safe to revisit
  only if profiling shows evaluator CPU dominating a run — no evidence of
  that has ever appeared in this repo's history.

## 2. The extraction regex wars

Extraction is heuristic pattern-matching over adversarially-varied LLM prose.
It was never fixed once; it was hardened episode by episode. All v1 episodes
touch `legacy/evaluator.py`; the v2 descendant is `bench/core/extract.py`.

| Episode | Commit (date) | Symptom | Fix |
| --- | --- | --- | --- |
| Prompt escaping & streams | `b475e9d` (2026-03-28) | Backslash-heavy prompts (regex, LaTeX) raised SyntaxWarnings; thinking models returned empty content; SQLite readiness probe polluted docker output | Moved prompts to `tests/prompts/*.txt`; `max_tokens` 16384→65536; handle `reasoning_content` in the streaming parser; timeout-based idle detection instead of `.help` probe |
| Robustness pass | `ea23c0e` (2026-03-29) | Fenced-block detection condition wrong; brittle candidate selection | Reworked extraction condition; +44 lines of `unittests/test_extraction_heuristics.py` |
| Indentation loss | `67300dc` (2026-03-29) | Extracted Python lost leading whitespace — comparison-oriented normalization was reused for extraction; lines starting with `*` were misclassified as comments | New `normalize_text_for_extraction` (NFKC + newline normalization only, indentation preserved); list bullets (`^[*+-]\s+`) distinguished from comment markers; regression test extracts an indented `class Tokenizer` intact |
| Hardening + judge | `d381258` (2026-03-29) | Wrong candidate picked from multi-block answers; judge prompts lacked context | Candidate scoring (`_candidate_score`, `_candidate_has_signal`, `_candidate_is_valid`), `_strip_python_main_blocks`, `_unwrap_markdown_inline`, `extract_final_answer_candidate`; judge prompt augmentation (`_format_judge_context`, `_augment_judge_prompt`); new `unittests/test_llmrun_judge_prompting.py` |
| C filenames | `f406833` (2026-03-29) | C tasks assumed a fixed source filename | Support custom C source filenames |
| v2 final-answer bug | `88632a9` (2026-07-02) | `extract_final_answer` stripped leading `**` from bold answers (regex `^[>*\-\s]+` ate the bold opener) | Strip only a single list/quote marker: `^\s*[>\-+*]\s+` — see the diff in `bench/core/extract.py` |

- **META-LESSON**: Extraction is a heuristic under adversarial input. Any
  change MUST ship with regression tests, because each past fix broke a case
  a previous fix had covered (indentation vs. bullet-stripping vs. bold
  markers are all the same character class fighting itself).
- **CURRENT TEST COVERAGE**: `framework_tests/test_extract.py` (13 tests) and
  `framework_tests/test_extract_edge.py` (24 tests). v1-era tests survive at
  `legacy/unittests/test_extraction_heuristics.py` as a case catalog.
- **STATUS**: MITIGATED (permanently; "fixed" is not an achievable state).
- **Do not re-attempt** any regex change in `bench/core/extract.py` without
  running `python -m pytest framework_tests/test_extract.py
  framework_tests/test_extract_edge.py` and adding a test for your case.

## 3. Parallelism and logging races (v1 era)

v1 gained multiprocessing-pool parallelism in `13f1f49` (2025-08-17) and then
spent months paying for it. All files below are now under `legacy/`.

| Commit (date) | What raced / broke | Fix |
| --- | --- | --- |
| `dbf6325` (2025-08-17) | "mismatch between TTY allocation and pipe I/O" (pseudo-TTY vs pipes in interactive docker jobs) | Aligned TTY handling in `docker_controller.py` |
| `48f8083` (2025-08-17) | Worker subprocesses had no logging handlers; main log opened `mode='w'` so writers clobbered each other | Per-worker `basicConfig` appending to `debug_stream.log`; file handler switched to `mode='a'` |
| `e4ba223` (2025-08-17) | Progress totals wrong in parallel mode | Rewrote progress accounting in `main.py` (+51/−31) |
| `b95801b` (2025-08-17) | "Endless generation": dead LLM streams hung forever; dead subprocesses accepted writes | 30s inter-chunk stream timeout; `max_tokens: 4096` default; `process.poll()` liveness checks, `BrokenPipeError` handling; `select` timeout 2s→5s with 3 retries |
| `ea23c0e` (2026-03-29) | Scheduler submitted ALL jobs to the pool at once via `apply_async` and tracked completion by index, with a literal "Mark as completed to avoid infinite loop" hack | Bounded slot-filling scheduler `_fill_parallel_worker_slots` + rewritten `_check_completed_jobs`; +128-line `unittests/test_parallel_scheduler.py` |
| `991dc72` (2026-03-29) | Status logging spammed one line per job per tick | `_format_parallel_status`: one summary line, top-5 slowest jobs |

- **STATUS**: FIXED within v1; RETIRED as a design. v2 does not use a
  multiprocessing pool at all — it uses a thread pool (`MAX_WORKERS = 32` in
  `bench/runner.py`) with immutable node config and all per-attempt mutable
  state in `bench/core/context.py:Context`. That invariant is what makes
  concurrent attempts safe; see `bench-architecture-contract`.
- **Do not re-attempt** moving v2 to process-based parallelism or adding
  shared mutable state to nodes without reading this table — every entry is
  a failure mode you would reintroduce.

## 4. Thinking tokens, the deep-merge bug, and 429 backoff

Three related sagas about reasoning models and flaky APIs.

**Thinking-token handling.** v1 stripped `<think>` blocks in
`evaluator.py` (`strip_thinking_tokens`, tested by
`legacy/unittests/test_strip_think.py`; briefly ported to Go and reverted —
entry 1). `b475e9d` found thinking models exhausting the 16384-token budget
on reasoning and returning empty content (fix: 65536) and added
`reasoning_content` stream parsing. v2's `bench/core/extract.py` opens with
`strip_thinking`, handling `<think>/<thinking>/<seed:think>/<reasoning>`
variants, Harmony analysis channels, and unclosed think tags;
`bench/llm/client.py:162` falls back to `reasoning_content` when a vLLM
setup puts all text there. STATUS: FIXED (tested in
`framework_tests/test_extract*.py`).

**The deep-merge bug** (`88632a9`, 2026-07-02, one of the "2 parser/runner
bugs" in that commit message; the other is the final-answer regex in entry 2).
`bench/runner.py` built the per-run model spec with a shallow merge:

```python
spec = {**spec, "hparams": {**(spec.get("hparams") or {}), **override}}
```

so a nested override such as the thinking toggle
(`extra_body.chat_template_kwargs.enable_thinking`) replaced the entire
`extra_body` dict, silently wiping sibling keys. Fix: recursive `_deep_merge`
(dicts merge, scalars replace) — see the docstring in `bench/runner.py`.
STATUS: FIXED (covered by the broad unit tests added in the same commit,
e.g. `framework_tests/test_runner_edge.py`, `test_config.py`).

**429 backoff** (`dadb377`, 2026-07-02). v1 had a fixed short retry list
(earlier attempt: `84eb479`, 2025-08-17 "Fix backoff", tested by
`legacy/unittests/test_backoff_retry.py`). v2 replaced it with full-jitter
exponential backoff in `bench/llm/client.py`: `RETRY_BASE = 2.0`,
`RETRY_CAP = 120.0`, `MAX_RETRIES = 8`, `RETRYABLE_STATUS = {408, 409, 425,
429, 500, 502, 503, 504}`, honoring `Retry-After`. Same commit fixed
`MakeFilesFromJSON` crashing on a top-level JSON array. STATUS: FIXED
(`framework_tests/test_retry.py`, 6 tests).

- **Do not re-attempt** re-tuning retry constants or the hparams merge
  without reading `git show dadb377 -- bench/llm/client.py` and
  `git show 88632a9 -- bench/runner.py`. Safe to revisit backoff constants
  if a specific provider's rate-limit behavior is documented to differ —
  add a `test_retry.py` case first.

## 5. The v2 rewrite (the bet that succeeded)

- **SYMPTOM**: v1's feedback loop was batch-shaped: results accumulated in
  per-model pickle caches (`legacy/llm.py`), reports were generated
  after-the-fact by `legacy/create_results_html.py`, and a benchmark run
  gave no usable feedback for hours. Crashes lost progress.
- **WHAT REPLACED IT**: `426f2f1` (2026-07-02) — "Rewrite as live web-app
  benchmark (v2)". 340 files changed, +10469/−530. From the commit message
  (all verifiable in-tree): immutable DSL nodes + per-attempt `Context`;
  SQLite storage (runs/attempts/steps) "written live; survives restarts";
  runner with pass@k attempts, live-adjustable concurrency, pause/resume,
  per-attempt retry; FastAPI + SSE single-file SPA; "all 120 test modules
  ported (147 pipelines), zero import errors"; 33 pytest framework tests;
  "old implementation preserved under legacy/".
- **FOLLOW-THROUGH** (same era): `dadb377` (agent tasks, backoff),
  `88632a9` (task-sync via source fingerprints, thinking toggle, tests
  33→127). Today: 152 tasks (`python3 -m bench list-tasks | wc -l`), 127
  framework tests.
- **STATUS**: SUCCEEDED. This is the counterexample to entry 1: the Go
  rewrite attacked the wrong bottleneck and died in a day; v2 attacked the
  feedback loop and stuck.
- **Safe to revisit** individual v2 subsystems, but read
  `bench-architecture-contract` first — the immutability/Context split is
  the load-bearing wall.

## 6. Chrome/Selenium era fixes

- **SYMPTOM**: Vision tasks render HTML via a real headless Chrome on the
  host, which breaks in server/CI environments and across driver versions.
- **HISTORY**: `83e9547` (2025-08-17) hardened the driver setup
  (`--disable-gpu`, `--disable-extensions`, certificate/security flags) and
  added a specific message for ChromeDriver/Chrome version mismatch.
  `84eb479` (2025-08-17) added an option to disable vision tests entirely.
  `b475e9d` (2026-03-28) enabled `--headless=new` so Selenium works without
  a display.
- **DID IT DIE WITH LEGACY? No.** Verified by grep: `SeleniumDraw` lives at
  `bench/core/nodes.py:775` ("renders HTML to an image via headless chrome,
  host-side") and is used by `tasks/webgl_triangle.py` and
  `tasks/flexbox_webpage.py` (confirmed via
  `grep -rln SeleniumDraw tasks/` — exactly these two).
  `bench/core/nodes.py:827` (`requires_vision`) walks pipelines for
  `LLMVisionRun`/`SeleniumDraw` so vision tasks can be filtered.
- **STATUS**: MITIGATED. The host-side Chrome dependency is inherent; it is
  the one part of task execution that does not run in the sandbox.
- **Do not re-attempt** "fix Selenium by pinning a driver version" without
  reading `git show 83e9547` — version mismatch is environmental and
  recurring; prefer skipping vision tasks in environments without Chrome.

## 7. Spec-ambiguity investigations (legacy/TODO.md)

`legacy/TODO.md` is a systematic audit of universally-failing tasks
("Last Updated: 2025-01-23", "Tests Investigated: 13/150+"; related fix
commits `0a60843`, `d6d8270` land 2025-08). Its central finding, quoted:
**"Specification Quality Critical: Minor ambiguities can cause systematic
universal failures."** When every model fails a task, suspect the task
before the models. All task files below still exist under `tasks/` in v2
(verified by `ls tasks/`).

| Task (file) | Finding | Status |
| --- | --- | --- |
| PrintHelloPoly / 2 (`print_hello_poly.py`) | 0/9 models; genuine cross-language synthesis limitation (parser conflicts) | OPEN (legit hard task) |
| FindBugPaperEasy (`find_bug_in_paper.py`) | 0/9; expected answer had mathematical inconsistencies, ambiguous tie-breaking | FIXED via `find_bug_in_paper_improved.py` (original kept) |
| SqlExplore (`explore_sql_db.py`) | 0/10; docker output corruption + column-name mismatch + brittle command parsing — infrastructure, not models | FIXED (schema/columns/extraction repaired) |
| TrainSchedulePython (`data_train_timetable.py`) | 0/10; models systematically miscount columns in a 52-column table | OPEN (genuine limitation; instructions clarified) |
| MakePNGToELF (`change_filetype.py`) | 0/13; checker used invalid `Image.open().numpy()`, and the task is provably impossible (PNG vs ELF magic bytes) — models often correctly said so | FIXED (checker bug); task intentionally near-impossible |
| ImplementAssembly / ByExample (`implement_assembly_interpreter*.py`) | 0/10+; spec never said register args must be dereferenced (`memory[registers["R1"]]`), so models wrote `int("R1")` → ValueError | FIXED (clarification + example added) |
| ProgramTB (`python_traceback.py`) | 0/13+; requires expert `exc_info()[2]` / `tb_frame.f_locals` knowledge | OPEN (legit expert test) |
| DateNewsHeadlines (`date_news_headlines.py`) | 0/15+; must recall an exact HN front-page date (2020-04-05); best miss was off by one day | OPEN (legit knowledge test) |
| UnholyMatrix (`unholy_matrix.py`) | 1/20+; extreme DP problem, plus spec issues (boundary conditions, "unsigned long" vs `uint64_t`, misleading hints) | FIXED spec; OPEN as a discriminator task |
| PythonChessGamePrefix (`python_chess_game_prefix.py`) | 0/15+; "prefixes" undefined, checker used an arbitrary >10-occurrence substring threshold | FIXED (spec + intelligent checker) |
| FixWithPatch (`fix_with_patch.py`) | 1/20+; hidden requirements across regex + unified-diff + Unix domains | HYBRID: expert original kept, `fix_with_patch_guided.py` added |

- **META-FINDING**: Of 13 investigated universal failures, roughly half were
  task defects (spec gaps, checker bugs, infra corruption) rather than model
  limitations. The other half are deliberately retained discriminators.
- **Do not re-attempt** "fixing" a task that fails for every model without
  first checking `legacy/TODO.md` for an existing investigation, and without
  classifying the failure as spec-gap vs. genuine difficulty. See
  `bench-task-authoring` for how to fix specs and
  `bench-quality-campaign` for running such audits at scale.

## 8. The branch `origin/patch-1`

- **WHAT'S ON IT**: One commit, `48a202d` (2024-08-01) "Update Dockerfile to
  fix pip install" (Dockerfile, +10/−5).
- **IS IT UNMERGED? No.** `git log main..origin/patch-1` is empty and
  `git merge-base main origin/patch-1` is `48a202d` itself — the branch tip
  is an ancestor of main. It landed via `21ebf8d` (2024-10-22) "Merge pull
  request #21 from iSevenDays/patch-1".
- **STATUS**: RETIRED (merged). It is a stale remote ref, not abandoned work.
- **Do not re-attempt** mining `origin/patch-1` for lost fixes — there are
  none. Safe to delete the remote ref if you have push rights and care.

## 9. LLM response cache + docker pool (v1-only)

- **WHAT WAS BUILT**: `2aa3e9d` (2025-08-17) "Implement caching. Implement
  docker pool support" — a pickle-based per-model LLM response cache with
  mtime-based reload and file locking for multiprocessing safety
  (`legacy/llm.py`: `_load_cache_safely`, `_should_reload_cache`), plus a
  docker container pool (`legacy/docker_controller.py`, +158 lines).
- **WHAT SURVIVED INTO V2: neither.** Verified by grep: the only "cache" in
  `bench/` is an HTTP `Cache-Control` header (`bench/web/app.py:245`);
  `bench/core/sandbox.py` has no pool and creates one container per attempt.
  The cache's *goal* (never redo finished work) moved into architecture:
  results persist live in SQLite (`bench/store.py`), and task-sync
  (`88632a9`) fingerprints each task's source (`bench/registry.py`,
  `_fingerprint_source`) so a synced run re-runs only new or changed tasks.
- **WHY THE V1 DESIGN DIED** (label: inference from the code): the pickle
  cache needed mtime-reload and file-lock machinery precisely because
  multiple processes shared a mutable file — the class of problem v2's
  DB-plus-immutable-nodes design eliminates.
- **STATUS**: RETIRED-IDEA in v2 form. The v1 implementation remains
  readable in `legacy/` (tested by `legacy/unittests/test_cache.py`).
- **Do not re-attempt** adding an LLM response cache or container pool to
  `bench/` without reading `git show 2aa3e9d` and
  `bench-architecture-contract`; if your goal is "don't re-run finished
  work", the task-sync fingerprint mechanism already does that.

---

## Provenance and maintenance

Compiled 2026-07-03 from direct inspection of `git log` / `git show` on this
repository, `legacy/TODO.md`, and grep of the current `bench/`, `tasks/`, and
`framework_tests/` trees. Entries marked "(label: inference)" go beyond what
commits literally state; everything else quotes commit messages, diffs, or
files.

**To extend the chronicle**: when an investigation ends (fix merged, idea
rejected, or revert pushed), add an entry in the same shape — SYMPTOM → ROOT
CAUSE → EVIDENCE (commit hashes from `git log`, verified with `git show`) →
STATUS (FIXED / MITIGATED / OPEN / RETIRED-IDEA) — and a closing "Do not
re-attempt X / Safe to revisit if Z" line. Update the index table. Never add
an entry you cannot back with a hash or a file path.

**One-line re-verification commands** (run from the repo root):

```
git log --reverse --date=short --pretty='%h %ad %s'        # full timeline
git show --stat 426f2f1 | tail -1                          # v2 rewrite scale
git show 938a647 --stat                                    # Go revert
git log main..origin/patch-1                               # still empty = still merged
grep -rn 'cache' bench/ --include='*.py'                   # still no LLM cache in v2
grep -rn 'SeleniumDraw' bench/core/nodes.py                # selenium still in v2
python3 -m bench list-tasks | wc -l                        # task count (152 as of 2026-07-03)
python3 -m pytest framework_tests/ --collect-only -q | tail -1   # test count (127)
```
