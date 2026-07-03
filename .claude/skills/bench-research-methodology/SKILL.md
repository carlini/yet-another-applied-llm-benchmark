---
name: bench-research-methodology
description: >
  The discipline that turns a hunch ("the judge is too lenient", "extraction
  is dropping code", "this task is broken") into an accepted result in this
  repo. Load when someone proposes an explanation for benchmark behavior
  without having run anything yet, before spending time chasing a theory,
  when reviewing whether a claimed root cause is actually proven, or when
  deciding whether an idea should be implemented, retired, or needs another
  experiment. Defines the evidence bar (one mechanism explains ALL
  observations including negatives, survives adversarial refutation), the
  hypothesis-predicts-numbers-before-running template, the cheapest-first
  experiment ladder anchored to this repo's real test doubles, and the full
  idea lifecycle from hunch to bench-change-control promotion or
  bench-failure-archaeology retirement. Complements bench-analysis-toolkit
  (owns the proof recipes your experiments call into) and
  bench-validation-and-qa (owns what counts as evidence for a code change) by
  owning the PROCESS that gets you to a claim worth taking to either.
---

# bench-research-methodology

This is a process skill, not a reference skill. It does not add new facts
about `bench/` — it tells you the order of operations for turning "I think X
is happening" into either a merged fix or a documented dead end, without
burning a GPU-hour real run to find out something a `python3` one-liner could
have told you in five seconds.

## When NOT to use this skill

| You want to... | Use instead |
| --- | --- |
| The actual proof recipes (pass@k math, extraction-correctness proof, verdict verification) | `bench-analysis-toolkit` — this skill's experiments call into those recipes, it doesn't redefine them |
| To know what counts as sufficient evidence for a framework code change | `bench-validation-and-qa` — owns the evidence hierarchy for `bench/` diffs |
| To classify a change and find its merge gate | `bench-change-control` — every accepted idea in section 4 below routes through this |
| To read numbers out of `results/bench.db` | `bench-diagnostics-and-tooling` — owns the schema and scripts |
| To check whether a battle is already settled before re-fighting it | `bench-failure-archaeology` — check this FIRST, before writing a new hypothesis, for anything that smells like "rewrite in a faster language," "re-tune backoff," "re-fix extraction," or "this task fails for everyone" |
| To write a new task or fix an existing task's spec | `bench-task-authoring` |
| Domain theory for what pass@k / judge bias / contamination mean | `llm-eval-reference` |
| Open research directions not yet reduced to a testable hypothesis | `bench-research-frontier` (parallel skill — frontier owns *what's worth investigating*, this skill owns *how you investigate it once you have a hunch*) |

---

## 1. The evidence bar

An explanation is **accepted** in this repo when both of the following hold:

1. **One mechanism explains ALL observations, including the negatives.**
   Not just the cases that failed — the cases that did *not* fail, too. A
   theory that explains 8 failing attempts but is silent on why 4 similar
   attempts passed is not accepted; it is a lead. Concretely: if you claim
   "the judge is too lenient on task X," you must also explain why the judge
   correctly failed the *other* attempts of task X that did fail — same
   judge, same prompt shape. If you can't, you don't have the mechanism yet,
   you have a correlation.
2. **It survives an assigned adversarial-refutation pass.** A second agent
   or person, given the claim plus the raw evidence, actively tries to break
   it — not review it for tone, *attack* it. In a multi-agent session, assign
   this explicitly and narrowly:

   > "Here is claim C: `<one sentence>`. Here is the raw evidence:
   > `<the steps/output_text you pulled, the commit diff, the test output>`.
   > Your only job is to find a counterexample or an alternative mechanism
   > that fits the same evidence at least as well. Do not propose fixes. Do
   > not soften the claim. Report either 'no counterexample found after
   > checking `<list what you checked>`' or the counterexample itself."

   Do not skip this by asking the same agent that formed the hypothesis to
   also grade it — confirmation bias is the default failure mode, and this
   repo's own history is the reason: see `bench-analysis-toolkit`'s note
   that "a heuristic first pass that picked the *wrong* candidate block is
   recorded as a success (`ok=NULL`) and is invisible" to naive auditing —
   the person who wrote the extraction fix is the least likely to notice
   that class of miss.

**Eyeball impressions are not evidence.** Reading one transcript and
generalizing is explicitly forbidden as evidence for model/task-behavior
claims (`bench-validation-and-qa` section 1, "Single-run eyeballing... one
attempt tells you nothing about a heuristic... adversarially exercised by
varied model output"). If your entire basis for a hypothesis is "I looked at
attempt 47 and it seemed like the judge was being lenient," that is the
*origin* of a hypothesis, not its evidence. Go to section 2.

---

## 2. Hypothesis-predicts-numbers-before-running

Template — fill in all four lines *before* running anything:

```
HYPOTHESIS:  <one falsifiable sentence about a mechanism>
PREDICTS:    <exact numbers/strings/verdicts you expect, and which
              command/script/test produces them>
RUN:         <the actual command>
COMPARE:     <did the observed output match the prediction? if not, the
              hypothesis is wrong or incomplete, not the tool>
```

Writing the prediction first is the entire point: it is what stops "I ran
something, got a number, and decided after the fact that it supports my
theory." If you can't state a predicted number before running, you don't
have a testable hypothesis yet — go back and sharpen it.

### Worked example (executed for this skill, not hypothetical)

```
HYPOTHESIS:  extract_code_candidates(text, lang="python") ranks a
             fenced block tagged with a DIFFERENT language (e.g. ```bash)
             strictly BELOW an untagged fenced block, because per the
             documented preference order in bench/core/extract.py
             (extract_code_candidates docstring: "1. fenced blocks whose
             language tag matches `lang`  2. untagged fenced blocks
             ...  4. any other fenced block"), a truthy-but-non-matching
             tag routes into the `others` bucket, which is strictly
             lower priority than the untagged bucket.

PREDICTS:    candidates == ['print("untagged")', 'echo wrong-lang']
             i.e. len(candidates) == 2, untagged block first, bash block
             second.

RUN:         PYTHONPATH=. python3 -c "
             from bench.core.extract import extract_code_candidates
             text = '''Here is an untagged snippet:
             \x60\x60\x60
             print(\"untagged\")
             \x60\x60\x60
             And here is a bash-tagged snippet (wrong language for this task):
             \x60\x60\x60bash
             echo wrong-lang
             \x60\x60\x60
             '''
             print(extract_code_candidates(text, lang='python'))
             "

COMPARE:     ACTUAL output (real run, this checkout, 2026-07-03):
               ACTUAL len(candidates): 2
               ACTUAL candidates[0] = 'print("untagged")'
               ACTUAL candidates[1] = 'echo wrong-lang'
               PREDICTION MATCHED: True
             The mechanism (tag-mismatch routes to the lower-priority
             `others` bucket) is confirmed on this constructed input.
```

This is rung (a) of the ladder below — the cheapest possible experiment,
executed directly against the real `bench/core/extract.py`, not described
from memory. Note what this does and doesn't prove: it confirms the ranking
rule on *this* input shape. It does not prove the rule holds for every
adversarial shape extraction has ever broken on — that catalog lives in
`bench-failure-archaeology` section 2, and any change to the ranking rule
itself still needs a committed test per `bench-validation-and-qa` section 5,
not just an interactive rerun of this snippet.

---

## 3. The experiment ladder

Climb only as high as the hypothesis requires. Each rung is anchored to a
real mechanism in this repo — none of these are generic advice.

### (a) In-process probe — cheapest

A `python3 -c` one-liner or scratch script that calls the real component
directly: `bench.core.extract.extract_code_candidates`, `strip_thinking`,
`bench.core.nodes` functions, `bench.registry` fingerprinting, whatever the
hypothesis is about. No pytest, no fixtures, no server. This is what section
2's worked example did. Use this for: "does this function do X on this
input" questions where you can construct the input by hand.

### (b) Scripted framework test — DummyModel + FakeSandbox

When the hypothesis is about pipeline *behavior* (does the runner retry
correctly, does a node compose the way you think, does an attempt get
recorded the way you expect) rather than a single function's return value,
build a real pipeline with the two test doubles this repo ships for exactly
this purpose:

- `bench.llm.dummy.DummyModel` — scriptable via `script={substring: response}`
  (first substring match wins; see the field docstring), no network, no GPU.
- `framework_tests/fakes.py:FakeSandbox` — runs code in a local temp dir via
  real `subprocess.run`, "NOT isolated — only for framework tests with
  trusted code" (its own docstring), remaps `python3`→`sys.executable`.

Name your pattern after a real existing test, don't invent a new harness:
`framework_tests/test_nodes.py::test_extractcode_pythonrun_end_to_end`-style
tests are the pattern for "build a pipeline, run it, assert on the verdict";
`framework_tests/test_runner.py` is the pattern for anything involving the
threaded `Runner` and a real (tmp) `Store`. `bench-analysis-toolkit` Recipe 1
has a fully worked version of this rung (real `Store`, `DummyModel` scripted
with a `<think>` block, `FakeSandbox`, steps persisted and re-queried) —
reuse that shape rather than re-deriving it.

Use this for: "is this a genuine extraction/runner/store bug or a one-off,"
"does my new node compose correctly," "does this retry logic actually retry."

### (c) Synthetic-DB analysis — diagnostics scripts

When the hypothesis is about a *pattern across many attempts* (pass rates,
flakiness, extraction-failure share) rather than one pipeline's behavior,
build a synthetic DB with the real `bench.store.Store` class (as
`bench-diagnostics-and-tooling`'s own provenance section does: "two runs ×
four tasks × three attempts, with llm / extract / fallback / eval steps")
and run the read-only scripts in
`.claude/skills/bench-diagnostics-and-tooling/scripts/` against it —
`pass_rates.py`, `flaky_tasks.py`, `extraction_audit.py`, `compare_runs.py`,
`run_summary.py`. This rung answers questions rungs (a)/(b) can't because
they need aggregate statistics, not one pipeline's trace.

Use this for: "would this fix actually move the pass rate," "is this task
flaky or genuinely failing," "what fraction of extraction steps fall back."

### (d) Human-gated real run — most expensive, rarely justified

A real benchmark run against a real model needs a GPU server and takes
hours (`CLAUDE.md`: "Never run a real benchmark to 'test' changes"). This
rung is **never** used to test a hypothesis that rungs (a)-(c) can settle —
which is nearly always, because the whole point of `DummyModel`/`FakeSandbox`
is to make framework-level questions answerable without one. Reserve rung
(d) for questions that are irreducibly about a real model's actual output
distribution (e.g. "does model M pass task T at all," which is a
capability-measurement question, not a mechanism hypothesis) — and even
then, it requires a human to explicitly authorize spending the GPU-hours;
an agent does not decide on its own to climb this rung.

**Rule**: if you find yourself reaching for rung (d) to check something like
"did my extraction fix work" or "does the runner retry correctly," stop —
that is exactly what rungs (a)/(b) are for, and skipping to (d) is the
mistake `bench-validation-and-qa` calls out directly ("do not run `python -m
bench serve` and launch a run against a real model to 'see if it works'").

---

## 4. The idea lifecycle

```
hunch
  -> written hypothesis with predicted numbers (section 2 template)
  -> ladder experiments, cheapest rung that settles it (section 3)
  -> [if it implies a behavioral change] implement behind minimal blast radius
  -> adversarial refutation pass (section 1, assigned explicitly)
  -> ACCEPTED                         or   RETIRED
     |                                      |
     v                                      v
  promote via bench-change-control    document in bench-failure-archaeology
  (tests + docs; if it settles a
   battle bench-failure-archaeology
   was tracking, add/close that entry
   too)
```

**Minimum content of an ACCEPTED record** (goes wherever
`bench-change-control` routes the change class — task investigation record,
commit message, or a `framework_tests/` case):

- The hypothesis as written before running (section 2's `HYPOTHESIS:` line).
- The experiment(s) actually run, at the rung that settled it, with real
  output — not "should work," the actual printed numbers.
- The adversarial-refutation outcome: who/what tried to break it, and what
  they checked (even "no counterexample found after checking N adjacent
  cases" is worth one sentence).
- What changed as a result (diff, or "no change — confirmed existing
  behavior") and which `bench-change-control` gate it went through.

**Minimum content of a RETIRED record** (goes in
`bench-failure-archaeology`, following its existing shape — see that file's
own maintenance note: "SYMPTOM → ROOT CAUSE → EVIDENCE (commit hashes...) →
STATUS... and a closing 'Do not re-attempt X / Safe to revisit if Z' line"):

- SYMPTOM: what prompted the hunch.
- WHAT WAS ATTEMPTED: the experiment(s) or implementation, with commit
  hashes if code was written and reverted.
- WHY ABANDONED: the actual disproof — which prediction failed, or what the
  adversarial pass found. Label inference explicitly if the historical
  record doesn't state a reason outright (this repo's own convention: see
  `bench-failure-archaeology` entry 1 on the Go rewrite, "The commits do not
  state a reason (label: inference)").
- STATUS + a "do not re-attempt without / safe to revisit if" line so the
  next person (or agent) doesn't re-spend the investigation.

**A change of behavior without either record is scope creep** — see the
anti-pattern table below.

---

## 5. Where good ideas came from here

Real entries from this repo's own history, verified by `git show` / reading
`legacy/TODO.md` directly (not invented). LESSON is the point; the story is
just enough context to make the lesson land.

| # | Origin | What happened | LESSON |
| --- | --- | --- | --- |
| 1 | Real-run pain (extraction breaking on live model output) | The "extraction regex wars": `b475e9d`, `ea23c0e`, `67300dc`, `d381258`, `f406833`, and `88632a9` each hardened `bench/core/extract.py` after a *previous* fix broke on a new adversarial shape (indentation-preservation fighting bullet-stripping fighting bold-marker-stripping — all the same character class). Verified: `bench-failure-archaeology` section 2 table, cross-checked against `git log --oneline` for each hash. | A regex fix that isn't captured as a committed regression test isn't a fix, it's a future regression. This is *why* section 2 above insists on rung (a)/(b) experiments with real output pasted in, and why `bench-validation-and-qa` makes a new `test_extract.py`/`test_extract_edge.py` case non-negotiable for any extraction change. |
| 2 | Investigation of tasks that failed for every model | `legacy/TODO.md`'s systematic audit of ~13 universal-failure tasks (SqlExplore, ImplementAssembly, PythonChessGamePrefix, MakePNGToELF, UnholyMatrix, ...) found roughly half were task/checker defects (ambiguous spec, invalid API call in the checker, docker output corruption), not model limitations. Verified by reading `legacy/TODO.md` directly and `bench-failure-archaeology` section 7's per-task table. | "0/N models pass" is not evidence of task difficulty by itself — it's equally consistent with a spec gap. This is Recipe 2's discrimination method in `bench-analysis-toolkit`, and it's the reason section 1 above demands the mechanism explain *why the checker rejects a correct answer*, not just that it rejects wrong ones. |
| 3 | Infrastructure pain (multi-hour feedback loop) | v1 accumulated results in per-model pickle caches and generated reports after the fact — a benchmark run gave no usable feedback for hours, and crashes lost progress. `426f2f1` (2026-07-02, "Rewrite as live web-app benchmark (v2)", 340 files, +10469/−530) replaced it with FastAPI + SQLite written live + SSE. Verified: commit message and diffstat read directly; `bench-failure-archaeology` section 5. | The costliest problem wasn't a wrong number, it was the *cycle time* to find out you had a wrong number. When an experiment or a whole architecture makes iteration slow, the fix can be structural (change what "running an experiment" costs) rather than a better experiment. |
| 4 | A failed bet, retired fast | `b718080` (2025-08-22) started a Go rewrite of the evaluators "for reliability, speed, performance and robustness" (the literal commit message) — cgo bridge, 15 files, +1562/−166, even deleted a Python test in favor of a Go one. `938a647`, one day later (2025-08-23), is a clean full revert. Verified by `git show b718080 --stat` and `git show 938a647 --stat` directly. | Retiring a bad bet in one day, with a clean revert and the deleted test restored, is a *success* of the lifecycle in section 4, not a failure to be embarrassed about. The commits never state why, which is itself a lesson: `bench-failure-archaeology` labels that gap explicitly as inference rather than inventing a reason — don't backfill a rationale you can't back with evidence. |
| 5 | Spec-ambiguity investigation producing a general principle | Within entry 2's audit, `UnholyMatrix` (`tasks/unholy_matrix.py`) specifically: the original prompt didn't say what value to assume outside the 8×8 matrix boundary when checking neighbors. `legacy/TODO.md` records the fix as one explicit sentence ("Positions outside the matrix boundaries are considered to contain 0s.") — verified still present verbatim in the live task file today. | The fix for a proven spec gap is the missing sentence, not a weaker checker. Fixing the ambiguity didn't manufacture a pass — near-universal failure remained (1/20+ models) — but it turned an uninterpretable result into a real capability signal. Don't conflate "fixed the spec" with "fixed the pass rate." |
| 6 | Task-sync built to solve a *measurement* problem, not a UX one | `88632a9` (2026-07-02) added fingerprint-based task-sync (`bench/registry.py:_fingerprint_source`, `Runner.sync_run`) specifically so an edited task's stale results get requeued *visibly* rather than silently compared against old output. Verified by reading `bench-change-control`'s vocabulary section and `bench/runner.py`. | A measurement-integrity problem ("are we comparing apples to apples across runs") was solved with an architectural invariant (fingerprint stamping) rather than a policy of "remember to re-run everything" — the same instinct as entry 3, applied to correctness instead of speed. |

---

## 6. Anti-patterns

| Anti-pattern | What it looks like here | Why it fails the evidence bar | Where it's guarded against |
| --- | --- | --- | --- |
| Fix-without-hypothesis | Tweaking a regex in `bench/core/extract.py` until a specific failing case turns green, with no stated mechanism for *why* the old regex was wrong | You've optimized for one input, not disproven a mechanism — the extraction regex wars (section 5, entry 1) are the direct evidence this produces regressions, not fixes | `bench-validation-and-qa` section 5 (new test required for any extraction change); this skill's section 2 (predict before running) |
| Testing on the phenomenon you tuned on | Confirming a checker fix works by re-running the exact failing attempt that motivated the fix, and stopping there | That attempt is now in-sample; it tells you nothing about held-out cases. `bench-analysis-toolkit` Recipe 3's tricky-case construction (decoy fence inside `<think>`, throwaway untagged block, real answer, all in one input) is what a held-out adversarial case looks like | `bench-analysis-toolkit` Recipe 3; this skill's ladder rung (a)/(b) — construct a *new* input, don't just replay the old one |
| "It passed once" | Treating one green `framework_tests/` run, or one passing attempt against `DummyModel`, as proof a race condition or flaky behavior is fixed | Both the runner and real models are non-deterministic; a single pass is consistent with a bug that fires 1-in-20 times. `bench-analysis-toolkit` Recipe 5's dynamic check runs 20 concurrent threads specifically because 1 thread proves nothing about a shared-Node race | `bench-analysis-toolkit` Recipe 5 (concurrency proof needs N runs, not 1); `bench-diagnostics-and-tooling`'s `flaky_tasks.py` (within-run disagreement is the signal, not a single attempt) |
| Silent scope creep | An experiment ("let me just quickly try caching LLM responses to speed up iteration") becomes a permanent code path with no `bench-change-control` gate, no test, no record | Section 4 above requires every accepted change to route through `bench-change-control`; skipping that means a change ships without the gate checklist (node-immutability check, sandbox-only-execution check, etc.) that exists precisely because past shortcuts caused incidents | `bench-change-control`'s non-negotiables table; `bench-failure-archaeology` entry 9 (the v1 LLM cache was a deliberate, *documented* decision not to carry a mechanism forward into v2 — contrast with an undocumented one sneaking in) |
| Re-litigating a settled battle | Proposing "let's rewrite the runner in Go/Rust for speed" or "let's re-tune the 429 backoff constants" from scratch, without checking whether this was already tried | `bench-failure-archaeology` exists exactly to stop this — entry 1 (Go rewrite, reverted in one day) and the backoff-constants note in entry 4 are settled unless you have new profiling evidence (Go) or a documented provider-specific rate-limit difference (backoff) | `bench-failure-archaeology` — **check this before writing a new hypothesis**, every time a hunch smells like "make it faster by rewriting" or "the retry logic seems wrong" |

---

## Provenance and maintenance

Compiled 2026-07-03 by direct inspection of this checkout: `git log`/`git
show` for every cited hash (`426f2f1`, `b718080`, `938a647`, `d381258`,
`67300dc`, `88632a9`, `b475e9d`, `ea23c0e`, `f406833`), `legacy/TODO.md` read
in full, `bench/core/extract.py` read and executed against, and the sibling
skills `bench-failure-archaeology`, `bench-analysis-toolkit`,
`bench-validation-and-qa`, `bench-change-control`,
`bench-diagnostics-and-tooling` read in full to avoid duplicating owned
content (cross-referenced by name throughout instead).

Section 2's worked example was executed for real on this checkout
(`PYTHONPATH=. python3 -c ...` against the live `bench/core/extract.py`,
py3.10, network-mounted filesystem) — output pasted verbatim, prediction
matched. `python -m pytest framework_tests/ -q` was also run directly to
confirm the environmental signature this file's sibling skills document
still holds: `6 failed, 121 passed in 5.80s`, all 6 the known
`OSError: could not get source code` (`inspect.getsourcelines` via
`bench/core/nodes.py:423`'s `_fn_source`) — not a new regression, matching
`bench-validation-and-qa` section 3 exactly.

Nothing in section 5's historical table was invented: every entry cites a
commit hash re-verifiable with `git show <hash> --stat` or a direct quote
from `legacy/TODO.md`, and every LESSON is this skill's own synthesis, kept
separate from the (repo-verified) story it's drawn from.

**Re-verification one-liners** (run from the repo root):

```bash
# Section 2's worked example still holds
PYTHONPATH=. python3 -c "
from bench.core.extract import extract_code_candidates
text = '''Here is an untagged snippet:
\`\`\`
print(\"untagged\")
\`\`\`
And here is a bash-tagged snippet (wrong language for this task):
\`\`\`bash
echo wrong-lang
\`\`\`
'''
print(extract_code_candidates(text, lang='python'))
"

# Framework-test environmental signature unchanged
python -m pytest framework_tests/ -q | tail -3

# Historical hashes still resolve to the same commits
git show --stat 426f2f1 | tail -1
git show 938a647 --stat | head -5
git log -1 --format='%h %ad %s' b718080
```

**To extend this skill**: when a new hunch completes the lifecycle (accepted
or retired), do not add its story here — section 5 is a historical record of
*already-settled, git-verifiable* origins, not a running log. New accepted
work goes through `bench-change-control`; new retired work goes in
`bench-failure-archaeology`. Only backfill this table if a future maintainer
judges an entry belongs in the "how good ideas get made here" canon and can
cite it the same way (hash or direct quote, not paraphrase from memory).
