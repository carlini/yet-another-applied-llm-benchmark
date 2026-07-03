---
name: bench-research-frontier
description: >
  Open, unsolved research problems where this benchmark could push past
  common practice — not near-term task-quality work (that's
  `bench-quality-campaign`). Load when asked "what's the frontier here?",
  "how could this project advance the state of the art?", "what's an
  interesting research direction on this codebase?", or when a Sonnet-class
  model or new contributor is choosing a multi-session investigation rather
  than a single task fix. Covers verdict trustworthiness as a measured
  property, agentic-evaluation methodology beyond outcome-only scoring,
  spec-quality science, and contamination-resistant continuous benchmarking.
  Every problem ships why current practice falls short, this repo's specific
  verified asset, three concrete first steps, and a falsifiable milestone.
  Everything here is OPEN and CANDIDATE — nothing in this file is done,
  validated, or easy. Does not teach task mechanics, change gating, or
  day-to-day measurement — see the pointer table below for those.
---

# bench-research-frontier

This is a menu of open research problems, not a plan of record. Nothing
described here has been executed, validated, or agreed to by a maintainer.
Every item is a *candidate* direction with a verified starting point in this
repo's code — not a claim that the direction is correct, easy, or original.
If you pick one up, expect to spend real sessions on it, and expect some
ideas to turn out wrong once you dig in. That's the job.

This skill answers "what's beyond the horizon?". For everything closer than
that horizon, use the sibling skills below — they own mechanics, gating, and
day-to-day execution and this skill deliberately does not duplicate them.

## When NOT to use this skill

| You want to... | Load instead |
|---|---|
| Execute the maintainer's actual near-term priority (task-spec audit, agent-task growth, saturation checks) | `bench-quality-campaign` — this is where near-term execution lives; this skill owns the horizon *beyond* it |
| Learn how a `Node`/pipeline/checker/`TAGS` actually works before writing code | `bench-task-authoring` |
| Find out if an idea below was already tried and killed | `bench-failure-archaeology` — check this BEFORE pitching anything, see the retired-ideas section below |
| Classify a change and find its gate checklist | `bench-change-control` |
| Understand runner/store/sandbox internals in depth | `bench-architecture-contract` |
| Get exact stats methodology (Wilson CI, pass@k, sample sizes) | `bench-analysis-toolkit` |
| Run the actual scripts that pull numbers from `results/bench.db` | `bench-diagnostics-and-tooling` |
| Learn LLM-eval domain theory (pass@k semantics, judge bias, contamination) | `llm-eval-reference` |
| Get the step-by-step process for *how* to run an investigation session | `bench-research-methodology` |
| Decide if a change has enough test evidence to land | `bench-validation-and-qa` |
| Write claims for a README/blog post | `bench-positioning-and-reproducibility` — this skill's own no-oversell rule is enforced by that skill's checklist |

## Prioritization (matches the maintainer's stated weights, 2026-07-03)

The maintainer's stated north star is "a benchmark that genuinely challenges
AI models," decomposed as: (1) a trustworthy live eval harness, (2) agentic
evaluation methodology, (3) spec-quality science — explicitly weighted
*partial*, not primary. Problem 4 (continuous/living benchmark) is not in
the maintainer's explicit weighting; it's included here because the
fingerprinting mechanism that would underpin it already exists in the repo
and the idea is worth recording, not because it's been prioritized.

Read in this order if you only have time for one:
1. **Problem 1 (zero-false-verdict harness)** — primary. A benchmark whose
   verdicts aren't trustworthy is worthless regardless of how hard its tasks
   are; this is the precondition for everything else on this list mattering.
2. **Problem 2 (agentic evaluation methodology)** — primary, and the
   maintainer's own explicit #2 (`bench-quality-campaign` Phase 2 calls
   agentic tasks "best ROI"). This skill's problem 2 is the *methodology*
   layer above that — how you evaluate agent runs, not just how many exist.
3. **Problem 3 (spec-quality science)** — explicitly partial priority. Worth
   doing, but `bench-quality-campaign` Phase 1 is already executing the
   applied version of this at the "audit one task" grain; this skill's
   version is the "turn 13 hand-done audits into a measurement methodology"
   layer above that, which is genuinely open and unstarted.
4. **Problem 4 (continuous/living benchmark)** — not weighted by the
   maintainer; pursue only after 1–2 have real results, since a
   contamination-resistant rolling set is worthless without a trustworthy
   verdict pipeline underneath it.

## ALREADY RETIRED — do not pitch these

Check `bench-failure-archaeology` before proposing anything below. Known
dead ends directly adjacent to this skill's territory:
- **Rewriting the harness (or its tooling) in Go/Rust for speed or
  reliability.** Tried as commit `b718080`, fully reverted the next day at
  `938a647` — profiling showed the bottleneck wasn't the language. This
  applies to "rewrite the diagnostics/verdict-audit tooling in Go" too if
  you're tempted while working Problem 1.
- **Loosening extraction/evaluator logic to move a pass-rate number.** Not a
  retired idea exactly, but explicitly fenced in `bench-quality-campaign`'s
  "Wrong paths" — a rising pass rate is not evidence of a correct fix, could
  mean the checker now accepts wrong answers. Relevant if Problem 1's audit
  finds extraction bugs: fix them under `bench-change-control`'s gate, don't
  "improve" the number.
- **Adding an LLM response cache or docker pool** — check
  `bench-failure-archaeology` for why these were rejected before assuming
  they'd help agentic-eval throughput (Problem 2).
Read the full chronicle before starting; this list is not exhaustive, just
the entries most likely to overlap with frontier work.

---

## Problem 1 — Zero-false-verdict harness

**Why current practice falls short (general knowledge, hedged):** most LLM
benchmarks report a pass rate as if it were ground truth, but the verdict
pipeline itself — extraction heuristics, LLM-as-judge grading, flaky
checkers — is a source of error that is rarely measured or reported
alongside the headline number. A benchmark can look rigorous while quietly
mislabeling some fraction of attempts, and nobody publishes a confidence
interval on *the grading*, only on the score. This is a known weakness of
the LLM-eval field broadly (widely discussed re: LLM-as-judge reliability),
not a claim about any specific named benchmark.

**This repo's specific asset (verified):**
- Every attempt's full pipeline is recorded step-by-step in SQLite, not just
  the final verdict: `bench/store.py` creates a `steps` table (`id,
  attempt_id, idx, kind, node, ok, input_text, output_text, meta,
  duration_ms, created_at`) and `Context.record()` in `bench/core/context.py`
  writes one row per pipeline node execution. This full-trace-per-attempt
  design is uncommon among harnesses that only log a final pass/fail.
- `extraction_audit.py` in
  `.claude/skills/bench-diagnostics-and-tooling/scripts/` already
  distinguishes "heuristic extraction succeeded" (`node='ExtractCode'`,
  `ok=NULL`) from "heuristic failed, LLM fallback used"
  (`node='ExtractCode(fallback)'`, `ok=0/1`) — i.e., ambiguity in extraction
  is already a recorded, queryable signal, just not yet aggregated into a
  trust metric.
- `framework_tests/test_extract.py` (13 tests) + `test_extract_edge.py` (24
  tests) = 37 extraction regression tests as of this checkout (`grep -c
  "def test_" framework_tests/test_extract.py
  framework_tests/test_extract_edge.py`) — a real regression net for the
  extraction layer specifically, not just end-to-end task tests.

**First three concrete steps in this repo:**
1. Read `bench/core/extract.py` end to end (443 lines: `fenced_blocks`,
   `_unfenced_candidate`, `extract_code_candidates`,
   `extract_json_candidates`, `extract_final_answer`) and enumerate every
   branch where a heuristic makes a judgment call (e.g., choosing among
   multiple fenced blocks, `_looks_like_code_line` vs `_looks_like_prose_line`
   heuristics) — each branch is a candidate source of a false verdict, not
   just a code path.
2. Design a verdict-audit sample protocol: once a real run exists
   (`results/bench.db`), draw a random sample of N attempts (stratified by
   checker type — deterministic / executable / judge, per
   `bench-quality-campaign`'s checker taxonomy), and manually re-derive the
   correct verdict from the recorded `steps` rows alone (no re-running the
   model) — this is possible *because* the full trace is stored, which is
   the asset being exploited here. Write the sample-size and stratification
   logic before touching a real DB.
3. Instrument extraction-candidate ambiguity as a first-class recorded
   signal: extend `extraction_audit.py` (read-only, additive) to also flag
   attempts where `extract_code_candidates`/`extract_json_candidates` (per
   `bench/core/extract.py`) return >1 plausible candidate — today the
   pipeline picks one silently; multi-candidate cases are exactly where a
   heuristic is most likely to pick wrong. Do this as a new read-only
   diagnostics script or an addition to the existing one, gated by
   `bench-change-control`'s rules for diagnostics-tooling changes.

**Falsifiable milestone:** you have a result when you can publish, for a
specific run ID, a measured false-verdict rate with a confidence interval
(e.g., Wilson CI per `bench-analysis-toolkit`) from an audited random sample
of size N, plus the written methodology (stratification, how "false verdict"
was operationally defined per checker type, inter-rater agreement if more
than one person/model did the re-derivation). "We looked at some attempts
and they seemed fine" is not a milestone; a number with a CI and a
reproducible sampling protocol is.

---

## Problem 2 — Agentic evaluation methodology

**Why current practice falls short (general knowledge, hedged):** most
agentic-coding benchmarks report a single outcome-only number (did the final
state pass), discarding the trajectory that produced it. This makes it
impossible to distinguish a model that solved a task efficiently from one
that flailed for many turns and got lucky, or to attribute failure to a
specific turn/tool-call rather than "the model failed the task." This is a
widely recognized gap in agentic-eval methodology broadly (turn-level /
trajectory analysis is an active, unsettled area across the field), not a
claim about any specific named benchmark.

**This repo's specific asset (verified):**
- `AgentRun` in `bench/core/nodes.py` (class at line 630) runs a full
  Claude-Code-style tool-use loop via `run_agent()` in `bench/core/agent.py`,
  and every turn's tool call and observation is a recorded step in the same
  `steps` table Problem 1 exploits — so trajectory data already exists per
  attempt, it's just not yet analyzed as a first-class object.
- `DEFAULT_MAX_TURNS = 18` (`bench/core/agent.py:22`) is a fixed, known turn
  budget — the natural denominator for a "turns-to-success" metric.
- `bench/core/agent.py`'s tool protocol is a simple JSON-in-fenced-block
  format (`bash`, `read_file`, `write_file`, `edit_file`, `list_files`,
  `finish`), not provider-specific function calling — meaning trajectories
  are uniformly parseable across any model without per-provider replay code.
- `framework_tests/test_agent.py` and `test_agent_edge.py` use a
  deterministic `FakeSandbox` (per `bench/core/sandbox.py` and the test
  files) specifically so agent-loop behavior is replayable and testable
  without a real model or container — this is the mechanism that would let
  trajectory-analysis tooling itself be unit-tested deterministically before
  ever pointing it at real run data.

**First three concrete steps in this repo:**
1. Read `run_agent()` fully in `bench/core/agent.py` (currently ~80+ lines
   from the `def run_agent` at line 80) to enumerate exactly what gets
   written to a step per turn — confirm whether turn number, tool name, and
   raw/parsed args are all individually queryable from `steps.meta`/
   `input_text`/`output_text`, or whether some are only inferable from
   `idx` ordering. This determines whether turn-level analysis can be done
   with SQL alone or needs a parsing layer first.
2. Write a read-only "agent trajectory" diagnostics script (new file, same
   read-only-DB convention as
   `.claude/skills/bench-diagnostics-and-tooling/scripts/*.py` — open with
   `file:...?mode=ro`) that reports, per agent attempt: turns used vs
   `DEFAULT_MAX_TURNS`, tool-call histogram, and turn index of first
   divergence from a successful trajectory shape (e.g., repeated identical
   tool calls, or a `finish` call followed by a failing checker). Prove it
   against `FakeSandbox`-driven `framework_tests/test_agent*.py` fixtures
   first — deterministic, no real run needed — before ever pointing it at
   `results/bench.db`.
3. Define a cost/turns-to-success metric precisely before computing it:
   decide whether "success" is checker-pass only, and whether a model that
   passes in 3 turns should score differently from one that passes in 17 —
   write the formula down as a docstring in the new script, since this
   choice is a methodology decision, not an implementation detail.

**Falsifiable milestone:** you have a result when, for a real agentic run,
you can report turns-to-success distribution (not just pass/fail) per task
and per model, backed by a script whose output was validated against at
least one hand-traced example (you manually read that attempt's `steps` rows
and confirmed the script's turn/tool-call counts match). A histogram nobody
hand-verified against raw data is not a milestone.

---

## Problem 3 — Spec-quality science (partial priority)

**Why current practice falls short (general knowledge, hedged):** when a
model fails every attempt at a task, the default assumption in most
benchmark reporting is "the model can't do this" — but a universal failure
is equally consistent with a broken checker, an ambiguous prompt, or an
infrastructure bug the model has no way to work around. Distinguishing these
requires reading each failing task's spec by hand, which most benchmark
maintainers don't have time to do systematically; it's a known but
under-addressed methodological gap (task-quality auditing is discussed in
the field but rarely done exhaustively even for benchmarks with 100+ tasks).

**This repo's specific asset (verified):** `legacy/TODO.md` (428 lines) is
an existing, real corpus of ~13 hand-done investigations (11 `###`-headed
entries under "Completed Investigations", lines 15–219, covering 13 named
tasks/variants — confirmed via `grep -c '^### '` scoped to that section,
matching the doc's own "Tests Investigated: 13/150+" self-report) that
already found and fixed real spec/checker bugs (`SqlExplore`'s Docker output
corruption, `ImplementAssembly`'s unspecified register-dereferencing
convention, `PythonChessGamePrefix`'s brittle ">10 occurrences" checker).
This is ground truth for what a genuine spec bug *looks like* in this
codebase's own house style, not a hypothetical taxonomy — and it covers
roughly 8.7% of the 152-task corpus, leaving ~139 tasks with zero
investigation record as of this writing.

**Relationship to `bench-quality-campaign`:** that skill's Phase 1 is
already executing the applied, per-task version of this (target: audit
coverage ≥40 tasks). This skill's problem is the layer *above* that:
turning "read each task by hand" into a repeatable methodology — ambiguity
metrics, checker-acceptance-completeness testing, LLM-assisted first-pass
audits with mandatory human verification — rather than duplicating Phase
1's per-task grind. Don't re-run Phase 1 under this skill's name; extend its
*method*, and feed genuinely new per-task findings back into
`legacy/TODO.md` via Phase 1's own path.

**First three concrete steps in this repo:**
1. Read all 11 entries in `legacy/TODO.md` lines 15–219 and extract the
   *pattern*, not just the individual bugs: for each entry, classify which
   of Phase 1's four spec-ambiguity questions (unstated output convention /
   ambiguous domain term / checker validates the wrong property /
   difficulty from infrastructure not the stated challenge) it falls under.
   This turns 13 anecdotes into a small labeled dataset — the precondition
   for any "ambiguity metric" being more than a guess.
2. Pick one candidate ambiguity signal that's mechanically checkable without
   reading every task by hand — e.g., "does `DESCRIPTION` contain a term
   that also appears as an unexplained variable/column name inside the
   checker code but not in the prompt text" (a proxy for `SqlExplore`'s
   column-mismatch class of bug) — and write a small read-only script against
   `tasks/*.py` source (not the DB) that flags candidate tasks. Validate it
   by running it against the 152 tasks and checking whether it flags the
   already-known-bad ones from `legacy/TODO.md` (recall) without flagging an
   unreasonable fraction of the 139 unaudited ones (precision, checked by
   hand-reading a sample of its flags).
3. Design the LLM-assisted-audit-with-human-verification loop explicitly as
   two separate artifacts: (a) an LLM-generated first-pass classification
   per task into `bench-quality-campaign`'s five buckets (SOUND /
   AMBIGUOUS-SPEC / BROKEN-CHECKER / SATURATED / TOO-HARD-UNVERIFIABLE), and
   (b) a required human (or independent-model) re-verification step before
   any bucket other than SOUND is trusted — write down the disagreement rate
   between (a) and (b) as the actual measured quantity, since an unverified
   LLM audit is exactly the self-grading risk `bench-quality-campaign`
   already flags for judge-graded tasks.

**Falsifiable milestone:** you have a result when you can report, for a
defined ambiguity-detection method applied to all 152 tasks, its measured
precision/recall against the 13 known-bad tasks in `legacy/TODO.md` as
ground truth, AND the human-vs-LLM-audit disagreement rate for a real sample
of newly-classified tasks. A taxonomy with no precision/recall number, or an
LLM audit nobody double-checked, is not a milestone.

---

## Problem 4 — Continuous / living benchmark (contamination-resistant rolling tasks)

**Why current practice falls short (general knowledge, hedged):** static,
public benchmarks eventually leak into training data — this is a widely
acknowledged risk across the field (contamination concerns are part of why
some benchmarks are held out or refreshed periodically) — and once a task's
exact content is memorizable, a high score stops being evidence of the
capability the task was designed to measure. This repo already has some
exposure: the original Carlini-benchmark tasks this fork descends from have
been public since 2024, so any of those tasks could in principle already be
memorized by newer models, independent of genuine improvement.

**This repo's specific asset (verified):** task versioning is already
mechanized, not hypothetical — `bench/registry.py:22-29`
(`_fingerprint_source`) computes `sha256(source_file_bytes)[:16]` per task
module, `bench/store.py` stamps that fingerprint onto every `attempts` row
(`fingerprint TEXT NOT NULL DEFAULT ''`, one per attempt, set at insert time
via `create_run`/`add_task_attempts` and updatable via
`stamp_task_fingerprint`/`reset_task_attempts`), and a task-sync mechanism
(`bench/store.py` comment at "task sync (re-run only new/changed tasks in an
existing run)") already detects when a task's source changed and re-queues
its attempts. This means the *bookkeeping* primitive for "which exact task
version did this score come from" already exists — a rolling/rotating task
set would build on top of it rather than invent it.

**The comparability tension, stated honestly:** this is the same mechanism
`bench-quality-campaign` flags as a *cost*, not a feature, when editing an
existing task — a changed fingerprint breaks comparability with every prior
run of that task. A deliberately-rotating task set makes this tension
structural rather than incidental: any contamination-resistance benefit
comes at the direct cost of not being able to compare today's score to last
month's on the "same" task. There is no free lunch here, and any design in
this space must state up front which comparisons it's sacrificing and which
it's preserving (e.g., comparing *within* a task family/generator rather
than a specific fingerprint).

**First three concrete steps in this repo:**
1. Read `bench/registry.py` in full and confirm exactly what's hashed
   (currently the raw module source file bytes) — this determines whether
   "rotating" a task means editing it in place (changes fingerprint, breaks
   history per the tension above) or generating sibling variants as new task
   files (preserves old fingerprints, adds new ones) — the two have very
   different comparability properties and the repo's current mechanism
   supports the second more cleanly than the first.
2. Prototype one task family as a generator rather than a fixed file: pick a
   simple existing task, write a parameterized variant generator (e.g., a
   `tasks/` module that emits several `Test*` classes with perturbed
   constants/names, similar in spirit to Phase 3's contamination-probe
   perturbation technique in `bench-quality-campaign`), and confirm via
   `python -m bench list-tasks` that each variant gets its own distinct
   fingerprint and attempt history, with 0 module errors.
3. Write down the rotation policy as a decision document before building
   scheduling machinery: how often does a family rotate, what triggers
   retirement of an old variant, and — critically — what specific claim
   would a "current benchmark score" support once tasks rotate (e.g., "score
   on the July 2026 task set" rather than an unqualified number). This is a
   policy decision, not a coding task, and doing it after building rotation
   machinery risks building the wrong thing.

**Falsifiable milestone:** you have a result when at least one task family
has ≥2 fingerprint-distinct variants live in `tasks/`, both pass `list-tasks`
with 0 module errors, and you can show — from real run data across both
variants — either a pass-rate delta consistent with contamination (per
`bench-quality-campaign` Phase 3's perturbation-comparison method) or a
documented null result (no meaningful delta, stated as such, not hidden).
"We could rotate tasks" with no live variant and no comparison data is not a
milestone.

---

## Provenance and maintenance

This skill goes stale faster than its siblings — it describes a moving
research frontier, not a fixed mechanism, and every "asset" it cites is a
snapshot of the code on **2026-07-03**. Re-verification before trusting
anything in this file means: re-read recent `git log` (has the extraction
layer, agent loop, registry fingerprinting, or store schema changed?) and
re-read `bench-quality-campaign`'s "Provenance and maintenance" section plus
any campaign records/investigation entries appended to `legacy/TODO.md`
since this was written (has Phase 0–3 execution already answered part of
Problem 1 or 3?).

Facts verified directly against this repository on 2026-07-03:
- `steps` table schema and `Context.record()`: read `bench/store.py` lines
  47–60 and `bench/core/context.py` (`StepRecord` class at line 31,
  `Context.record` at line 129).
- `extraction_audit.py` behavior: read its module docstring and body at
  `.claude/skills/bench-diagnostics-and-tooling/scripts/extraction_audit.py`.
- 37 extraction regression tests: `grep -c "def test_"
  framework_tests/test_extract.py framework_tests/test_extract_edge.py` →
  13 + 24 = 37.
- `AgentRun`/`run_agent`/`DEFAULT_MAX_TURNS = 18`: read `bench/core/nodes.py`
  (class `AgentRun` at line 630) and `bench/core/agent.py` (module docstring,
  `DEFAULT_MAX_TURNS` at line 22, `run_agent` signature at line 80).
- `FakeSandbox`-based deterministic agent tests: confirmed
  `framework_tests/test_agent.py` and `test_agent_edge.py` exist and ran
  `python3 -m pytest framework_tests/ -q` directly → `6 failed, 121 passed`
  (all 6 failures are `OSError: could not get source code` from
  `inspect`/`linecache` on synthetic in-memory sources in agent tests —
  matches the signature independently documented in
  `bench-quality-campaign`/`bench-validation-and-qa`; not a regression).
- Fingerprint mechanism: read `bench/registry.py` lines 22–29
  (`_fingerprint_source`, `hashlib.sha256(...)[:16]`) and `bench/store.py`
  lines 41, 91–92, 109–125, 158–195 (`fingerprint` column, `create_run`,
  `add_task_attempts`, `reset_task_attempts`, `stamp_task_fingerprint`, and
  the "task sync" comment at line 158).
- `legacy/TODO.md` corpus: read the file directly (428 lines); confirmed 11
  `### `-headed entries in the "Completed Investigations" section (lines
  15–219 per `grep -n '^## '`), 13 named tasks/variants, matching the file's
  own "Tests Investigated: 13/150+" self-report at line 415.
- 152-task corpus and category counts: ran `python -m bench list-tasks`
  directly → 152 tasks total, 87 marked with the sandbox icon, 6 marked with
  the vision icon, 10 tagged `agent` — these numbers match
  `bench-quality-campaign`'s independently-documented ground truth exactly,
  cross-checked here rather than assumed.
- Sibling skill existence: ran `ls .claude/skills/` directly. Confirmed
  present with real `SKILL.md` content: all 16 skills in the library,
  including `bench-task-authoring`, `bench-analysis-toolkit`, and
  `bench-research-methodology` — every cross-reference in this file points
  at an existing, authored skill.
- Retired-ideas cross-references (Go rewrite `b718080`/`938a647`, cache/pool
  rejections): read `bench-failure-archaeology`'s frontmatter and
  `bench-quality-campaign`'s "Wrong paths" section; did not independently
  re-verify every historical commit claim inside
  `bench-failure-archaeology` beyond confirming the Go-rewrite commits exist
  in `git log` (`938a647 Revert "Start refactoring to use Go..."`,
  `b718080 Start refactoring to use Go...` both present).

**Labeled as speculative in this file** (candidate framing, not verified
outcomes): the specific ambiguity-detection heuristic sketched in Problem 3
step 2 (column-name-in-checker-vs-prompt proxy) is an untested proposal, not
something built or measured in this repo; the "turn-level trajectory
diagnostics script" in Problem 2 step 2 does not exist yet; the task-family
generator pattern in Problem 4 step 2 is a proposed design, not an existing
mechanism (only the fingerprinting primitive it would build on is verified).
