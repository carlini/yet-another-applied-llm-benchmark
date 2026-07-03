---
name: bench-quality-campaign
description: >
  Executable, decision-gated campaign for the retiring maintainer's #1
  priority: making this benchmark genuinely challenge AI models. Load when
  asked to run or continue the quality campaign; to audit task specs for
  ambiguity; to grow agent_* task coverage; to check whether a task is
  saturated or contaminated; or to prepare publishable results. Drives three
  fronts — task-spec soundness (extending legacy/TODO.md's ~13-task
  investigation to all 152), the agentic-task frontier (10 agent-tagged tasks
  today), and reproducibility — through numbered phases with measurable
  gates, exact commands, and branch-on-observation logic. Does not itself
  teach task mechanics, change gating, or measurement internals — it
  orchestrates and cites the skills that do. For open-ended/long-horizon
  research directions rather than near-term execution, see
  bench-research-frontier.
---

# bench-quality-campaign

This is the executable campaign plan for the hardest live problem in this
repo: building a benchmark that genuinely challenges AI models rather than
one that looks hard but is actually broken, saturated, or contaminated. It is
written for a zero-context mid-level engineer or a Sonnet-class model
executing one phase at a time across many sessions. Every fact and command
below was verified against the code and the `results/` state on 2026-07-03
(see "Provenance and maintenance").

This skill does not duplicate mechanics owned elsewhere. It sequences work
and gates promotion; when a phase says "fix the checker," it points you to
the skill that tells you how.

## When NOT to use this skill

| You want to... | Load instead |
|---|---|
| Learn how to write/fix a single task's checker, prompt, or TAGS | `bench-task-authoring` |
| Classify a change and find its gate checklist | `bench-change-control` |
| Understand runner/store/sandbox internals | `bench-architecture-contract` |
| Triage a live failure (empty extraction, 429s, hangs) | `bench-debugging-playbook` |
| Check whether a "fix" was already tried and reverted | `bench-failure-archaeology` |
| Run the actual scripts that pull numbers from `results/bench.db` | `bench-diagnostics-and-tooling` |
| Decide if a change has enough test evidence | `bench-validation-and-qa` |
| Start/operate a real benchmark run | `bench-run-and-operate` |
| Compute significance, confidence intervals, cross-model stats | `bench-analysis-toolkit` |
| Publish numbers / write claims about results | `bench-positioning-and-reproducibility` |
| Open engineering questions (seeding, snapshot pinning) with no immediate fix | `bench-research-frontier` |

**Note on `bench-task-authoring`**: `bench-change-control` and
`bench-architecture-contract` both cite it as the home for task-mechanics
detail (how `Node` pipelines, checkers, and `TAGS` work). Load it directly
for that detail — see `bench-task-authoring` §5 for the agentic task pattern
specifically, which Phase 2 below builds on.

## Vocabulary (defined once, matches sibling skills)

- **Task**: one `Test*` pipeline in a `tasks/*.py` module (`DESCRIPTION`,
  `TAGS`, one or more `Test*` Node graphs). 152 tasks live in 128 files as of
  2026-07-03 (some files define several `Test*` variants).
- **Checker**: the node(s) that decide pass/fail — a deterministic
  `PyEvaluator` (exact/programmatic check), an **executable** check (run
  code in the sandbox, compare output), or an **LLM-judge** (`LLMRun(llm=EVAL_LLM)`).
  Judge-graded tasks are graded by the model under test itself if
  `defaults.eval_model` is unset (`bench-architecture-contract`) — a
  reliability risk, prioritize auditing these first.
- **Investigation record**: the per-task writeup required before any semantic
  task edit (`bench-change-control` non-negotiable #5). House style is
  `legacy/TODO.md`'s existing entries: Status / Root Cause / Fixes Applied /
  Findings, one `###` section per task.
- **Fingerprint**: `sha256(source_file_bytes)[:16]` (`bench/registry.py:29`).
  Any byte-level edit to a task file changes its fingerprint; `bench/runner.py`
  detects the mismatch on sync and re-queues that task's attempts
  (`reset_task_attempts`), which **breaks comparability with prior runs** on
  that task. This is why semantic edits require a record first — you are
  intentionally invalidating history, and reviewers need to know from the
  commit message, not discover it.
- **pass@k**: "any of k attempts passed" — `COUNT(DISTINCT task) ... status='passed'`
  in `bench/store.py`. Not majority-vote, not average. A task can pass@k=100%
  while most individual attempts fail.
- **Real run**: launching `python -m bench run` (or the web UI) against a
  real model. Takes a GPU server and hours. **Human-initiated only** —
  never launch one to "test" a change (`CLAUDE.md`, `bench-change-control`).
  Every gate below that needs one is marked **[HUMAN-GATED RUN]**.

## Ground truth as of 2026-07-03 (re-verify before trusting — see bottom)

```
python -m bench list-tasks 2>&1 | grep -v '^2026'   # strip the log line
```
gives:
- **152 tasks**, 0 module errors (log line: `Registry: 152 tasks from tasks (0 module errors)`)
- **87** tasks marked 🐳 (need the container sandbox)
- **6** tasks marked 👁 (need a vision eval model, else skipped)
- **10** tasks tagged `agent`: `agent_bash_pipeline`, `agent_debug_stacktrace`,
  `agent_fix_failing_tests`, `agent_implement_cli`, `agent_multifile_refactor`,
  `basic_git_setup` (tags `bash,git,agent`), `explore_sql_db` (`sql,agent`),
  `git_cherrypick` (`bash,git,agent`), `git_merge.TestGitMerge` and
  `git_merge.TestGitMergeConflict` (`bash,git,agent`). Five are literally
  named `agent_*`; five earned the tag by using the agent loop without the
  name. Verify count: `python -m bench list-tasks 2>&1 | grep -v '^2026' | grep -c agent`.
- `DEFAULT_MAX_TURNS = 18` (`bench/core/agent.py:22`) — the turn budget an
  agent pipeline gets before forced stop.
- `results/` **does not exist** — no `results/bench.db`, i.e. **no real run
  has been recorded in this checkout**. Every diagnostics-script invocation
  below is aspirational until a human launches a run (`bench-run-and-operate`).
- `python -m pytest framework_tests/ -q` → **6 failed, 121 passed** — this is
  the documented known-good signature (`bench-validation-and-qa`, confirmed
  independently here), all 6 failures are `OSError: could not get source
  code` from `inspect`/`linecache` on synthetic in-memory sources in agent
  tests. Not a regression; do not try to fix it as part of this campaign.
- `legacy/TODO.md` has **11 per-task investigation entries** under
  "Completed Investigations" (some entries cover two task variants, e.g.
  `PrintHelloPoly & PrintHelloPoly2`, `ImplementAssembly &
  ImplementAssemblyByExample`), covering **13 named tasks/variants** total —
  matches the doc's own tally ("Tests Investigated: 13/150+", "~8.7%").
  That leaves roughly **139-141 of 152 tasks with zero investigation
  record**.

## PHASE 0 — Baseline

Goal: know exactly where you stand before touching anything. Read-only.

1. Task census:
   ```
   python -m bench list-tasks 2>&1 | grep -v '^2026'
   ```
   Record: total count, 🐳 count, 👁 count, agent-tag count (commands above).
   Compare against "Ground truth" section — if they differ, the repo has
   moved since 2026-07-03; trust your fresh numbers and update this file's
   ground-truth section in the same commit as whatever else you're doing.

2. Spec-audit coverage: open `legacy/TODO.md`, list every `### ` heading
   under "Completed Investigations" (11 headings / 13 task names as of this
   writing — command: `grep -n '^### ' legacy/TODO.md`). These are the
   **audited** tasks. Everything else in `list-tasks` output is unaudited.
   Cross-reference by task module name (the part before `.Test...` in
   `list-tasks` output) against the TODO.md headings — there is no automated
   mapping, do it by eye, it's ~13 entries.

3. Results DB check:
   ```
   ls results/bench.db 2>&1
   ```
   - **If missing** (the case as of 2026-07-03): you have no run history.
     Skip straight to Phase 1 using static analysis only (read the task
     source, reason about spec ambiguity without pass-rate evidence). Queue
     a **[HUMAN-GATED RUN]**: ask a human to run a small baseline
     (`bench-run-and-operate` — dummy model first to prove plumbing, then a
     real model on a subset) so Phase 1 has verdict history to prioritize
     with. Do not launch it yourself.
   - **If present**: run, in order, reading each script's own docstring
     first (`sed -n '1,20p' .claude/skills/bench-diagnostics-and-tooling/scripts/<name>.py`)
     since flags matter:
     ```
     python3 .claude/skills/bench-diagnostics-and-tooling/scripts/run_summary.py --db results/bench.db
     ```
     Gives you run IDs, model, task%/att% pass rates per run — pick the
     most recent completed run's ID for the next three:
     ```
     python3 .claude/skills/bench-diagnostics-and-tooling/scripts/pass_rates.py --run <ID> --sort rate
     python3 .claude/skills/bench-diagnostics-and-tooling/scripts/flaky_tasks.py --run <ID>
     python3 .claude/skills/bench-diagnostics-and-tooling/scripts/extraction_audit.py --run <ID>
     ```
     `pass_rates.py --sort rate` surfaces worst-first — your Phase 1
     priority queue. `flaky_tasks.py` flags noisy checkers (candidates for
     BROKEN-CHECKER). `extraction_audit.py` separates "model failed" from
     "extraction ate the model's valid answer" — do this before blaming a
     model or a checker for a 0% task. If two+ runs from different models
     exist, also run `compare_runs.py RUN_A RUN_B` to see which tasks
     diverge across models (a task that's 100% for every model regardless
     of quality is a saturation candidate — feeds Phase 3).

### GATE G0 — baseline recorded

Record convention, stated honestly: **there is no dedicated baseline file
and this campaign does not invent one.** Follow the existing project
convention — investigation records live as `### `-headed entries appended to
`legacy/TODO.md` in the same Status/Root Cause/Fixes/Findings style already
there, one entry per task you touch. G0 itself is not a task edit, so it
does not need its own entry; it is satisfied when you can state, from
commands actually run this session:
- total/🐳/👁/agent counts (Phase 0.1)
- audited-task list, ~13 of 152 (Phase 0.2)
- DB present/absent, and if present, output of all four diagnostics scripts
  for at least the latest run (Phase 0.3)

If you cannot state all three from commands you ran (not memory, not this
doc), you are not done with Phase 0.

## PHASE 1 — Spec-quality audit (extend legacy/TODO.md toward all 152)

Goal: for every task, know whether a 0% or 100% or otherwise-suspicious pass
rate reflects genuine model capability or a broken/ambiguous spec. This is
the highest-value phase per the maintainer's own framing: several of the 13
existing investigations found the checker or prompt at fault, not the model.

**Per-task recipe** (repeat for each unaudited task, prioritized below):

1. Read the task file: `tasks/<module>.py`. Identify `DESCRIPTION` (the
   prompt), `TAGS`, and the checker node(s) at the end of the `Test*`
   pipeline.
2. Classify the checker:
   - **deterministic** — `PyEvaluator`/exact-match against a fixed expected
     value, no execution needed.
   - **executable** — code runs in the sandbox, output compared
     programmatically.
   - **judge** — an `LLMRun(llm=EVAL_LLM)` node grades the output. Check
     whether `defaults.eval_model` is set in `config.yaml`
     (`bench-config-and-flags`) — if unset, the model under test grades
     itself, which is a standing reliability risk independent of this task's
     spec quality; note it in the record regardless of verdict.
3. Ask the four headline spec-ambiguity questions (full checklist lives in
   `bench-task-authoring` once it exists; these four catch most of what the
   13 existing investigations found):
   - Does `DESCRIPTION` fully specify the output format/contract, or does a
     correct solution require guessing an unstated convention? (This is
     exactly what broke `ImplementAssembly` — register dereferencing was
     never specified.)
   - Is there exactly one defensible reading of every domain term used
     (e.g. "prefix" in `PythonChessGamePrefix`), or could two competent
     engineers implement different-but-reasonable interpretations?
   - Does the checker validate the *property* the task claims to test, or
     does it pattern-match something brittler (arbitrary thresholds,
     substring checks) — as `PythonChessGamePrefix`'s original ">10
     occurrences" checker did?
   - Is the task's difficulty coming from the stated challenge, or from
     unrelated infrastructure/parsing friction (`SqlExplore`'s Docker output
     corruption is the canonical example)?
4. If a DB exists, pull this task's verdict history:
   ```
   python3 .claude/skills/bench-diagnostics-and-tooling/scripts/pass_rates.py --run <ID> --json | python3 -c "import json,sys; d=json.load(sys.stdin); print([r for r in d if r['task']=='<module>.<Test...>'])"
   ```
   (adapt to the script's actual JSON shape — read its `--json` branch
   before relying on a field name). Also check `flaky_tasks.py` output for
   this task — high within-run disagreement on a deterministic checker is
   itself a red flag (nondeterministic sandbox environment, race, or
   ill-specified task, not model variance).
5. Classify the task into exactly one bucket:
   - **SOUND** — spec is unambiguous, checker validates the real property,
     pass rate (if known) is plausible for the stated difficulty. No action.
   - **AMBIGUOUS-SPEC** — `DESCRIPTION` under-specifies something a correct
     solution needs. Needs an investigation record + fix via
     `bench-change-control`'s semantic-edit path.
   - **BROKEN-CHECKER** — the checker doesn't validate what it claims
     (wrong column names, invalid API call, threshold with no justification).
     Same path as above; prioritize these because they can silently pass bad
     answers or fail good ones for every model, forever, until fixed.
   - **SATURATED** — pass@1 ~100% across every model that's been run and the
     task no longer discriminates. Defer to Phase 3 (needs ≥2 models' data,
     not a single-task read).
   - **TOO-HARD-UNVERIFIABLE** — spec is fine and the checker is fine, but
     the task requires unrecallable/unverifiable knowledge (the
     `DateNewsHeadlines` pattern: exact historical date recall with no
     inferable derivation). Not a bug — flag it as a candidate for the
     "genuinely hard" bucket, but note it so nobody "fixes" it into
     something easier by accident.
   - **BROKEN-CHECKER** and **AMBIGUOUS-SPEC** are the only buckets that
     require a fix; everything else just needs the record.
6. Non-SOUND task: write the investigation record (append a `### ` entry to
   `legacy/TODO.md` in the existing style) **before** editing the task file.
   Then make the fix through `bench-change-control`'s semantic-change gate
   (framework tests green, `list-tasks` still shows 0 module errors and the
   same total count, commit message states result invalidation for that
   task).

**Prioritization order** (do these before working the list top-to-bottom):
1. Judge-graded tasks (`LLMRun(llm=EVAL_LLM)`) — self-grading risk compounds
   with spec ambiguity; a bad judge prompt is invisible without a review.
2. 0%-pass tasks (if DB exists) — universal failure is exactly the pattern
   that hid `SqlExplore`, `ImplementAssembly`, and `MakePNGToELF`'s bugs; per
   the maintainer's framing, assume test-issue until you've read the file
   and ruled it out, not the reverse.
3. 100%-pass tasks (if DB exists) — either genuinely easy (fine) or a
   checker that validates too little (a AMBIGUOUS/BROKEN candidate, and a
   Phase 3 saturation candidate if it holds across models).
4. Everything else, in `list-tasks` order.

### GATE G1 — audit coverage and checker fixes

Target: **audit coverage ≥40 tasks with records** (roughly triples the
existing 13; pick a higher N if you have runway, but don't stop before this
— 13/152 is where the maintainer left off, and it's explicitly described as
the unfinished priority). Both numbers — audited count and total — must come
from a fresh `grep -c '^### ' legacy/TODO.md` and `list-tasks`, not a running
tally in your head.

All BROKEN-CHECKER findings from this pass must be fixed and regression
tested (`python -m pytest framework_tests/ -q` still shows no *new* failures
beyond the known 6; if your fix touches a framework file add a test per
`bench-validation-and-qa`) before declaring G1 met.

**Branch table:**

| Observation | Action |
|---|---|
| Checker fix flips >20% of that task's historical verdicts (compare `pass_rates.py` before/after on a re-run) | **Stop.** This is a big enough comparability break that it needs explicit escalation and a fresh baseline run before continuing the campaign — don't quietly absorb it. |
| A judge-graded task has no `eval_model` set and you can't tell if verdicts are trustworthy | Record it as AMBIGUOUS regardless of pass rate; route the `eval_model` config question to whoever owns `config.yaml` (`bench-config-and-flags` for the mechanics, but changing defaults is a config-class change under `bench-change-control`). |
| You find a task that's actually fine but you're not sure | Classify SOUND and move on — don't manufacture ambiguity to pad the audit count. G1 counts real audits, not entries. |
| DB doesn't exist and won't before you need to prioritize | Use static analysis only (spec-reading, no pass-rate evidence) for the whole pass; note in each record that classification is spec-only, pending run data. |

## PHASE 2 — Agentic expansion

Goal: grow past 10 `agent`-tagged tasks (5 named `agent_*`) with a real
quality bar, not just count. This is the maintainer's #2 stated priority and,
per the charter, the best-ROI item on the solution menu.

**Domain selection** — rank by value, justified from what's already covered:

1. **Debugging** (already: `agent_debug_stacktrace`, `agent_fix_failing_tests`)
   — deepen with multi-file/multi-bug scenarios; single-stack-trace debugging
   is covered, cross-file causal debugging is not.
2. **Multi-file refactor** (already: `agent_multifile_refactor`) — extend to
   larger file counts or cross-cutting changes (rename across N files +
   update call sites), since the existing task is presumably one scenario.
3. **Data wrangling / bash pipelines** (already: `agent_bash_pipeline`,
   `explore_sql_db`) — least-covered relative to how common this is as a
   real agentic use case; good ROI for a new domain.
4. **Ops/CLI** (already: `agent_implement_cli`, `git_merge`,
   `git_cherrypick`, `basic_git_setup`) — git-flavored ops is well covered;
   consider container/process-management CLI tasks as the gap.

Mechanics (how to structure a `Test*` agent pipeline, what `run_agent` needs,
how the sandbox mounts files) are owned by `bench-task-authoring` — see its
§5 "Agentic task pattern" for the pipeline shape, then read
`bench/core/agent.py` for what the loop actually provides (tools, turn
accounting, `DEFAULT_MAX_TURNS = 18`).

**Acceptance bar per new task** (all four, not a subset):
1. Solvable by a strong model within **18 turns** (`DEFAULT_MAX_TURNS`,
   `bench/core/agent.py:22`) — if your scenario structurally needs more,
   either shrink scope or pass an explicit `max_turns` override and justify
   it in the task file comment.
2. **Not** solvable one-shot / zero-turn — if a model could paste a correct
   answer without using any tool, it isn't testing agentic behavior, it's a
   coding task wearing an agent costume. Sanity-check by asking: does the
   task require observing intermediate state (file contents, command
   output, test results) that isn't given up front?
3. Deterministic outcome check — prefer executable/deterministic checkers
   over judges for the same reason Phase 1 flags judge tasks as higher-risk;
   only reach for a judge if the success criterion is genuinely unstructured
   text, and say why in the task file.
4. Discriminating — you should be able to articulate a plausible way a
   weaker model fails it and a stronger one doesn't. If you can't, it's
   either too easy (won't discriminate) or too hard/unfair (Phase 3's
   TOO-HARD-UNVERIFIABLE bucket).

**Per-task evidence before promotion:**
- Smoke-tested with the dummy model / FakeSandbox:
  ```
  python -m pytest framework_tests/ -q
  ```
  plus a manual dry run if the task is new enough that no framework test
  covers its shape — confirm the pipeline at least executes end-to-end
  without a real model (`bench-build-and-env`/`bench-run-and-operate` cover
  how to point at `dummy`).
- `python -m bench list-tasks` shows the new task, correct tag set, correct
  🐳/👁 markers, and total count incremented by exactly the number of tasks
  added, with **0 module errors**.
- **[HUMAN-GATED RUN]**: validation against at least one real model,
  requested from a human, before the task counts as promoted (not just
  written). Static/dummy evidence proves the plumbing works, not that the
  task discriminates real models — that's an empirical claim and needs real
  data.

### GATE G2 — +K agent tasks

Pick K deliberately (even +3-5 well-built tasks with full evidence beats a
larger batch without it — this is explicitly the "best ROI" item, don't
cheapen it by rushing). Gate is met only when, for each of the K:
- framework/dummy smoke evidence exists (command output, not "should work"),
- it's live in `tasks/` and shows correctly in `list-tasks`,
- a human has launched (or explicitly scheduled) a real-model validation run
  covering it.

## PHASE 3 — Difficulty and contamination calibration

Goal: find tasks that no longer discriminate models, for two different
reasons, and handle each correctly. Requires cross-model data — needs
`compare_runs.py` across ≥2 different models' runs, which means Phase 0/2's
human-gated runs must have happened first.

**Saturated** — pass@1 ≈100% across ≥2 strong models on the *same*
unmodified task. Use `run_summary.py` to find candidate runs, `pass_rates.py
--run <ID>` per run, and diff which tasks are 100% in both. Action: harden
(raise the bar within the same concept) or retire. **Retirement is a
semantic change** — investigation record required, `bench-change-control`
gate applies, and the record must explicitly say "retired: saturated as of
run <ID>/<ID>" so nobody re-adds it later without knowing why.

**Contaminated** — task content has been public since 2024 (the original
Carlini-benchmark tasks predate this fork) and a model aces it suspiciously
well relative to its difficulty — i.e., a signal *independent of* genuine
saturation, since a model could have memorized the specific answer rather
than solved the general problem. Test by perturbing surface details (rename
variables, change numeric constants, restate the prompt) **in a copy or new
task file**, never by editing the original in place (editing in place would
also trigger Phase 1's fingerprint/re-queue mechanism and conflate
"perturbed" with "original" in history). Compare pass rates old-task vs
perturbed-task across the same models; a large drop on the perturbed version
is evidence for memorization over understanding. Compute the comparison
statistics via `bench-analysis-toolkit` — show the numbers, don't eyeball it.

### GATE G3 — no unreviewed 100%-across-models task

Met when every task with cross-model pass@1 = 100% (per the latest
`compare_runs.py`/`pass_rates.py` data across ≥2 model runs) has either a
SOUND-and-hard-enough record, a hardening fix in flight, or a documented
retirement — none left silently sitting at 100% unexamined.

## PHASE 4 — Reproducibility hardening

Goal: results from this benchmark should be publishable and reproducible by
someone else. Adopt `bench-positioning-and-reproducibility`'s checklist as
the standing run protocol (that skill owns claims discipline and the
pre-publish checklist — don't reimplement it here).

Engineering items that are prerequisites but unresolved as of 2026-07-03
(seed control for sampling, model/container version pinning across runs,
judge-model determinism) are **OPEN** — route them to
`bench-research-frontier` as candidates for its research-frontier menu.

No gate number here — this phase is a standing checklist adopted from a
sibling skill, not a one-time milestone. Re-run the pre-publish checklist
before every claim, every time.

## Solution menu (ranked, with obligations)

1. **New agentic tasks** (Phase 2) — best ROI per the maintainer's own
   priority framing. Obligation: full acceptance bar (4 criteria) +
   human-gated validation before promotion; don't count it done at "smoke
   test passed."
2. **Harden a saturated task** (Phase 3) — good ROI, cheaper than a new task.
   Obligation: investigation record + explicit acceptance that you're
   breaking comparability with every prior run of that task; say so in the
   commit message.
3. **New non-agent domains / task categories** — fine, lower priority than
   #1 given the maintainer's stated focus.
4. **Prompt-side changes** — **FENCED**. Changing `system_prompt` in
   `config.yaml` changes behavior for every task, every model, in every
   future run — it is not scoped like a single-task edit and breaks
   comparability globally, not locally. Don't reach for this to fix one
   task's spec problem; fix the task's `DESCRIPTION` instead. Gate authority:
   `bench-change-control` §(c) "Config and Dockerfile changes" — that's
   where the recording/comparability obligation is defined; this item just
   flags it as a live risk for campaign work.

## Wrong paths (fenced — see `bench-failure-archaeology` for full detail)

- **Rewriting the harness in another language for speed.** Tried as the Go
  rewrite, `b718080` → fully reverted the next day, `938a647`. Profiling
  showed the bottleneck wasn't the language. Do not re-propose this for the
  campaign's tooling either (e.g. "rewrite the diagnostics scripts in Go") —
  read `git show b718080` and `git show 938a647` first if tempted.
- **Loosening extraction or evaluator logic to move a pass-rate number.**
  Extraction/evaluator changes are framework-code changes with their own
  gate in `bench-change-control`; "the number went up" is not evidence the
  change was correct — could just mean the checker now accepts more wrong
  answers. Any such change needs the same investigation-record discipline as
  a task edit, arguably more, since it's global.
- **Editing task specs without an investigation record.** This is the
  historical root cause of universal-failure tasks being mislabeled as model
  limitations (and the reverse) — the entire reason Phase 1 exists.
- **Single-run eyeball judgments.** "It looked better" is not a gate
  criterion anywhere in this document on purpose — every gate above cites a
  script, a count, or a diff. If you catch yourself about to write "seems
  more robust," go run `pass_rates.py`/`compare_runs.py` instead.

## Promotion protocol (applies to every fix/new task/retirement above)

1. Investigation record first (`legacy/TODO.md`-style entry) — what fails,
   for how many models/attempts if known, task-design-vs-model-limitation
   hypothesis.
2. Make the change through `bench-change-control`'s classification and gate
   checklist for that change's class (task edit / framework code / config).
3. `python -m pytest framework_tests/ -q` green at the documented signature
   (currently `6 failed, 121 passed` — the 6 are the known agent-source-
   introspection failures; any *other* failure is a regression, investigate
   before proceeding).
4. **[HUMAN-GATED RUN]** — validation run launched by a human
   (`bench-run-and-operate`), not by you.
5. Update baseline numbers: re-run the Phase 0 census commands, update
   whatever downstream doc/record cites the old numbers (including this
   skill's own "Ground truth" section if it's now stale and you're the one
   touching it anyway).

## Provenance and maintenance

All facts, counts, and command outputs in this file were verified directly
against the repository state on **2026-07-03**:
- Task counts and markers: `python -m bench list-tasks` output (see "Ground
  truth" section for exact numbers and the grep commands used).
- `DEFAULT_MAX_TURNS = 18`: read from `bench/core/agent.py:22`.
- Fingerprint mechanism: read from `bench/registry.py:29`
  (`hashlib.sha256(f.read()).hexdigest()[:16]`) and `bench/runner.py:214-227`
  (sync/re-queue behavior).
- `results/bench.db` absence: `ls results/bench.db` → no such file/directory.
- Framework test signature (`6 failed, 121 passed`): ran
  `python -m pytest framework_tests/ -q` directly; independently matches
  the figure documented in `bench-validation-and-qa`.
- `legacy/TODO.md` investigation count: `grep -n '^### ' legacy/TODO.md`
  under the "Completed Investigations" heading (11 entries, 13 named
  tasks/variants), cross-checked against the file's own "Tests Investigated:
  13/150+" self-report.
- Sibling skill existence and scope: `ls .claude/skills/` and each skill's
  YAML frontmatter, read directly. All 16 skills, including
  `bench-task-authoring`, `bench-analysis-toolkit`, `bench-research-frontier`,
  and `bench-research-methodology`, exist with authored `SKILL.md` files as
  of 2026-07-03.
- Diagnostics scripts' interfaces (flags, output columns, semantics):
  read directly from each script's module docstring and `argparse` setup in
  `.claude/skills/bench-diagnostics-and-tooling/scripts/*.py`; not executed
  against a real DB since none exists in this checkout.

**Re-verification one-liners** (run these at the start of any future
campaign session; if outputs differ from "Ground truth" above, trust the
fresh output and update this file):

```
python -m bench list-tasks 2>&1 | grep -v '^2026' | wc -l                 # total tasks
python -m bench list-tasks 2>&1 | grep -v '^2026' | grep -c '🐳'          # sandbox tasks
python -m bench list-tasks 2>&1 | grep -v '^2026' | grep -c '👁'          # vision tasks
python -m bench list-tasks 2>&1 | grep -v '^2026' | grep -c agent         # agent-tagged tasks
grep -c '^### ' legacy/TODO.md                                            # investigation entries (careful: includes non-task ### headings further down the file — restrict to the "Completed Investigations" section by line range if precision matters)
ls results/bench.db 2>&1                                                  # DB present?
python -m pytest framework_tests/ -q 2>&1 | tail -3                       # known signature check
ls .claude/skills/ | wc -l                                                # sibling skill count (16 expected)
```
