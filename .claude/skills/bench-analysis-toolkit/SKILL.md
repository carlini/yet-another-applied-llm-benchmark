---
name: bench-analysis-toolkit
description: >
  First-principles proof and analysis methods for the applied LLM benchmark:
  how to PROVE a pass/fail verdict is correct (not eyeball it), how to
  discriminate a spec/checker bug from a genuine model failure, how to prove
  an extraction fix does the right thing on adversarial input, the exact
  statistics for pass rates (pass@k, Wilson CI, sample sizes, multiple
  comparisons), and how to audit/test a new pipeline node for
  concurrency-safety. Load this when someone claims a task result is wrong,
  before reporting a pass-rate number or model comparison, when adding a
  task and asking "would a human even pass this from the prompt alone",
  after touching `bench/core/extract.py`, or before merging a new
  `bench/core/nodes.py` node. Every recipe here was executed against this
  repo, not just described — outputs are real. Complements
  `bench-diagnostics-and-tooling` (owns the DB schema and the read-only
  measurement scripts you call into) by owning the interpretation layer on
  top: is a specific number/verdict/claim actually TRUE.
---

# bench-analysis-toolkit

Six recipes. Each one is something you execute, not something you eyeball.
The theme across all of them: **a verdict, a pass rate, or a "this task is
broken" claim is a claim about evidence, and this skill tells you exactly
what command proves or disproves it.**

## When NOT to use this skill

- You need the DB schema, or a ready-made script for pass rates / flaky
  tasks / extraction failures / run diffs — that's
  `bench-diagnostics-and-tooling`. This skill calls into those scripts
  (Recipe 4d) rather than re-implementing them.
- You need to decide which tests a change class must touch before merge —
  that's `bench-change-control`.
- You're debugging a live symptom (empty extraction, SSE stuck, 429 storm) —
  that's `bench-debugging-playbook`.
- You want the history of a past investigation instead of a repeatable
  method — that's `bench-failure-archaeology` (Recipe 2 below borrows one
  concrete example from `legacy/TODO.md` but this skill is about the
  reusable method, not the archive).
- You're deciding whether framework_tests/ evidence is sufficient to call a
  *code* change safe — that's `bench-validation-and-qa`.
- You're writing a new task from scratch — that's `bench-task-authoring`.
- You need eval-theory background (what pass@k means conceptually, judge
  bias) rather than the formula and a computed number — that's
  `llm-eval-reference`.

---

## Recipe 1 — Verdict verification: is this pass/fail actually TRUE?

**Question this answers:** "Attempt 47 of task X is marked `failed` in the
DB — is that verdict actually correct, or is something upstream (extraction,
the judge, the spec) lying to us?"

### Procedure

1. Pull the attempt's steps in order. The exact schema (owned by
   `bench-diagnostics-and-tooling`) is `steps(attempt_id, idx, kind, node,
   ok, input_text, output_text, meta, duration_ms)`, one row per pipeline
   step, `ok` nullable (`NULL` = informational, not a pass/fail gate — see
   `ExtractCode`'s main path below). Query:
   ```sql
   SELECT idx, kind, node, ok, input_text, output_text
   FROM steps WHERE attempt_id = ? ORDER BY idx, id;
   ```
   In Python against a real `Store`: `store.attempt_steps(attempt_id)`
   (`bench/store.py`).
2. Reconstruct the chain by `kind`: `llm` (raw model output) → `extract`
   (what `ExtractCode`/`ExtractJSON` pulled out) → `run` (what the sandbox
   executed and its stdout/stderr) → `eval` (what the evaluator node saw and
   its `ok`).
3. **Re-run the checker in isolation** on the captured `output_text` from
   the `run` step — recompute the evaluator's logic yourself in a throwaway
   script, independent of the stored `ok`. If your recomputation disagrees
   with the stored value, the store/runner has a bug; if it agrees, the
   *verdict* is confirmed (though the *task* could still be a bad task —
   that's Recipe 2).
4. File the outcome in this decision table:

| Symptom | Where the fault lives |
|---|---|
| Recomputed checker agrees with stored `ok` | Verdict confirmed — not a framework bug. If it's still a surprising result, the issue is upstream (task spec, extraction quality) — go to Recipe 2 or 3. |
| Recomputed checker disagrees with stored `ok` | **Extraction fault** if the `extract` step's `output_text` is wrong given the `llm` step's `output_text` — see Recipe 3. |
| Extracted code and executed output both look right, but the evaluator step's `ok` is wrong given its own `input_text`/`output_text` | **Checker fault** — the evaluator node itself (e.g. `SubstringEvaluator`, `EqualEvaluator` in `bench/core/nodes.py`) has a bug, or was configured with the wrong expected value in the task file. |
| Extraction and evaluator both correctly implement what the task file asked for, but a competent human given only the prompt would also be confused or blocked | **Spec fault** — go to Recipe 2. |

### Worked example (executed)

Built a real attempt end-to-end: `Store` (real SQLite, `bench/store.py`),
`DummyModel` (`bench/llm/dummy.py`) scripted to answer with a
`<think>...</think>` block followed by a fenced Python solution, `FakeSandbox`
(`framework_tests/fakes.py`), pipeline `question >> LLMRun() >> ExtractCode()
>> PythonRun() >> SubstringEvaluator("5")`, steps persisted via
`store.add_step` from the real `on_step` callback, then queried back out.

```python
import sys, os, time
sys.path.insert(0, "/path/to/yet-another-applied-llm-benchmark")
sys.path.insert(0, "/path/to/yet-another-applied-llm-benchmark/framework_tests")
from bench.core.context import Context, StepRecord
from bench.core.nodes import run_pipeline, ExtractCode, PythonRun, SubstringEvaluator
from bench.dsl import LLMRun
from bench.llm.dummy import DummyModel
from bench.store import Store
from fakes import FakeSandbox

store = Store("/tmp/synthetic.db")
run_id = store.create_run("verdict-demo", "dummy", None, 1, 1, {}, ["demo_task"])
attempt_id = store.run_attempts(run_id)[0]["id"]

model_text = ("<think>let me work through this carefully</think>\n"
              "Sure, here's the solution:\n\n```python\n"
              "def add(a, b):\n    return a + b\n\nprint(add(2, 3))\n```\n")
model = DummyModel(script={"2 and 3": model_text})
sandbox = FakeSandbox()

def on_step(step: StepRecord):
    store.add_step(attempt_id, on_step.i, step.kind, step.node, step.ok,
                    step.input_text, step.output_text, step.meta, step.duration_ms)
    on_step.i += 1
on_step.i = 1

ctx = Context(model=model, sandbox=sandbox, on_step=on_step)
pipe = "Add 2 and 3 in python" >> LLMRun() >> ExtractCode() >> PythonRun() >> SubstringEvaluator("5")
ok, result = run_pipeline(pipe, ctx)
```

Observed output (actual run):

```
=== pipeline verdict ===
ok: True result: True

=== steps recorded in store, in order (the exact query) ===
[1] kind=llm      node=LLM[test]            ok=None   in='Add 2 and 3 in python' out='<think>let me work through this carefull'
[2] kind=extract  node=ExtractCode          ok=None   in="\nSure, here's the solution:\n\n```python\nd" out='def add(a, b):\n    return a + b\n\nprint(a'
[3] kind=run      node=PythonRun            ok=None   in='def add(a, b):\n    return a + b\n\nprint(a' out='5\n'
[4] kind=eval     node=SubstringEvaluator   ok=1      in='5' out='5\n'

=== reconstruction: model output -> extracted -> executed -> evaluator input ===
1. model output_text  : "<think>let me work through this carefully</think>\nSure, here's the solution:\n\n```python\ndef add(a, b):\n    return a + b\n\nprint(add(2, 3))\n```\n"
2. extracted code     : 'def add(a, b):\n    return a + b\n\nprint(add(2, 3))'
3. executed stdout    : '5\n'
4. evaluator ok field : 1 input(substr)= 5

=== re-run the checker in isolation on the captured text (ground truth) ===
independently recomputed ok: True | store recorded ok: True
VERDICT CONFIRMED: stored ok matches independent recomputation
```

Note the `llm` and `extract` and `run` steps all carry `ok=None` — by
design (see `StepRecord` in `bench/core/context.py`, `ok: Optional[bool] =
None`): those step kinds are informational/trace-only, not pass/fail gates.
Only `eval` (and the fallback path of `extract` — see Recipe 3's cross-check
against `bench-diagnostics-and-tooling`'s schema notes) carry a meaningful
`ok`. Don't mistake `ok=None` on a non-eval step for "unknown failure" — it
means "this step doesn't grade anything, it's plumbing."

---

## Recipe 2 — Spec-vs-model discrimination

**Question this answers:** "Every model failed task X. Is X testing a real
capability gap, or is the task/checker itself broken?" This generalizes the
method `legacy/TODO.md` used by hand across ~13 investigated tasks before
this repo had a v2 framework at all.

### Procedure

1. **Read only the task's prompt** (the `question`/`step` strings in the
   task file under `tasks/`), not the checker, not the reference answer.
   Would a competent human, given exactly that text and nothing else, know
   what's being asked?
2. **Attempt the task yourself from the prompt alone.** Write the
   solution a careful human would write. Do not peek at the evaluator
   first — that's the point of this step.
3. **Now read the checker** (`ExtractCode`/evaluator chain in the task's
   pipeline) and enumerate, concretely, what it accepts and what it
   rejects. Feed it your from-the-prompt solution.
4. **Construct a counterexample**: a solution that is *correct given the
   prompt* but that the checker *rejects*. If you can build one, you have
   PROVEN a spec or checker fault with a single counterexample — no
   statistics needed, because the existence of one correct-but-rejected
   answer already falsifies "the checker faithfully grades the prompt."
5. If you have a results DB, corroborate with multi-model evidence
   (`bench-diagnostics-and-tooling`'s `pass_rates.py --run ID` matrix): a
   spec fault usually shows as *universal* failure (`0/N` models, no
   partial credit pattern), whereas a genuine capability gap more often
   shows a few successes or systematic near-misses. This is corroborating,
   not the proof — the proof is the counterexample in step 4.

### Worked example (retold from `legacy/TODO.md`, cross-checked against the live task)

`legacy/TODO.md`'s `UnholyMatrix` investigation (`tests/unholy_matrix.py` in
the legacy tree; today's equivalent is `tasks/unholy_matrix.py`, confirmed
present and unchanged in spirit — read directly for this skill):

- **Task**: count 8×8 binary matrices with no "isolated" 1s (a 1 with no
  orthogonal neighbor also a 1), expected answer `1121231537486377866`.
- **Documented root cause**: the original prompt did not say what value to
  assume outside the matrix boundaries when checking a border cell's
  neighbors — a legitimate ambiguity, because "isolated" is only
  well-defined once boundary cells have a convention. A careful human
  solver could reasonably assume either "there is no neighbor there" or
  "the neighbor counts as 0", which change the count.
- **Counterexample-style fix, not just a guess**: TODO.md records the fix as
  making the convention explicit: *"Positions outside the matrix boundaries
  are considered to contain 0s."* This is exactly Recipe 2's step 4 in
  practice — once you can name a specific correct-but-differently-reasoned
  solution the old prompt would not disambiguate, you've proven the spec
  gap, and the fix is to add the missing sentence, not to weaken the
  checker.
- **Verified still true today**: `tasks/unholy_matrix.py` line 7 contains
  exactly that sentence in the live `question` string (checked by reading
  the file directly, 2026-07-03) — the fix documented in `legacy/TODO.md`
  is the fix that shipped, it isn't stale.
- **Result after fix, per TODO.md**: near-universal failure remained
  (1/20+ models), which the investigation correctly classified as a
  **remaining genuine capability gap** (the DP/bit-manipulation solution is
  hard), separate from the spec gap that was fixed. This is the discipline
  worth copying: fixing the ambiguity did not manufacture a passing task —
  it just made the *remaining* failures interpretable as capability
  failures instead of confounded with a spec bug.

This is the pattern to reuse: name the exact sentence a human would need
and the checker doesn't demand, don't stop at "seems hard."

---

## Recipe 3 — Extraction-correctness proof

**Question this answers:** "Did `bench/core/extract.py` extract the right
code from this model response, and can I prove it on a case designed to
break it?"

### Procedure

1. Call the real extractor functions directly (`extract_code_candidates`,
   `strip_thinking`) on a raw string — don't reason about the regexes by
   inspection alone, run them.
2. Construct a genuinely tricky case: nested/decoy fenced blocks *inside* a
   `<think>` block, plus a throwaway untagged example, plus the real
   answer — the exact shape that has caused past regressions (see
   `bench-failure-archaeology`'s account of the extraction regex wars).
3. Enumerate the full candidate list (`MAX_CANDIDATES = 6`, verified by
   reading `bench/core/extract.py`) and confirm the ranking matches the
   documented preference order in `extract_code_candidates`'s docstring:
   language-tagged fenced blocks first, untagged next, then the
   concatenation of multiple matching blocks, then other-tagged blocks,
   then heuristic unfenced extraction, then bare whole-text as a last
   resort.
4. **Meta-rule, non-negotiable**: any change to `bench/core/extract.py`
   REQUIRES a new case in `test_extract.py` (baseline behavior) or
   `test_extract_edge.py` (adversarial cases) — this is
   `bench-validation-and-qa`'s Section 5 rule, restated here because
   extraction is the single area with the most documented regression
   history in this repo. Proving a fix works interactively (as in this
   recipe) is necessary but is explicitly NOT sufficient evidence on its
   own per `bench-validation-and-qa`'s evidence hierarchy — it must be
   captured as a committed, repeatable test.

### Worked example (executed)

```python
from bench.core.extract import extract_code_candidates, strip_thinking, MAX_CANDIDATES

tricky_text = '''<think>
Let me draft something first.
```python
def scratch():
    pass
```
Okay now I am confident.
</think>
Here's a quick throwaway example of the pattern:
```
def example():
    return 1
```
And here is the real, complete solution:
```python
def real_solution(x):
    return x * 2
```
'''
stripped = strip_thinking(tricky_text)
candidates = extract_code_candidates(tricky_text, lang="python")
```

Observed output (actual run):

```
MAX_CANDIDATES constant: 6

--- step 1: strip_thinking output ---
"\nHere's a quick throwaway example of the pattern:\n```\ndef example():\n    return 1\n```\nAnd here is the real, complete solution:\n```python\ndef real_solution(x):\n    return x * 2\n```\n"

--- step 2: extract_code_candidates(text, lang='python') ---
candidate[0] = 'def real_solution(x):\n    return x * 2'
candidate[1] = 'def example():\n    return 1'

PROVEN: the python-tagged real solution is candidate[0], the decoy inside <think> never appears, and the untagged throwaway example is ranked after it (candidate[1]).
candidate[1] is the untagged throwaway example, as expected by the documented preference order (matching lang tag first, untagged next).
```

This proves three things at once on one input: (1) the decoy fence inside
`<think>` is fully removed and never becomes a candidate, (2) the
`lang="python"`-tagged block outranks the untagged one, (3) the ranking is
deterministic and matches the documented preference order — not just "it
happened to work."

---

## Recipe 4 — Statistics for pass rates

All formulas below were implemented and executed, not copied unverified.
`(a)`–`(c)`/`(e)` are standard formulas from a `python3` one-liner script;
`(d)` deliberately delegates rather than reimplementing.

### (a) pass@k — unbiased estimator (Codex-paper convention)

```
pass@k = 1 - C(n-c, k) / C(n, k)
```
where `n` = attempts sampled per task, `c` = number that passed, `k` =
budget being evaluated. Executed for `n=10, c=3`:

```
pass@1 = 0.3000
pass@5 = 0.9167
```

```python
from math import comb
def pass_at_k(n: int, c: int, k: int) -> float:
    if n - c < k:
        return 1.0
    return 1.0 - comb(n - c, k) / comb(n, k)
```

Cross-reference: `bench-diagnostics-and-tooling`'s `pass_rates.py` computes
a *different*, simpler quantity by default — `pass_at_k: passed > 0` (did
any of the run's actual attempts pass) — which is the UI's "passed tasks"
definition, not this unbiased estimator. Don't conflate the two: the UI
number answers "did we see a pass in the attempts we happened to run"; the
formula above answers "what's the estimated probability of at least one
pass in a hypothetical budget of exactly k samples," and needs `n` larger
than `k` to be well-founded. If `attempts` in `runs.attempts` (schema per
`bench-diagnostics-and-tooling`) is small (e.g. 1–3), don't report a pass@5
or pass@10 estimate — you don't have the samples to unbias.

### (b) Wilson score interval on a task pass rate

Executed:

```
3/10 -> observed 0.300, Wilson 95% CI [0.108, 0.603]
76/152 -> observed 0.500, Wilson 95% CI [0.421, 0.579]
140/152 -> observed 0.921, Wilson 95% CI [0.867, 0.954]
```

```python
import math
def wilson_ci(successes: int, n: int, z: float = 1.96):
    if n == 0:
        return (0.0, 1.0)
    p = successes / n
    denom = 1 + z**2 / n
    center = p + z**2 / (2 * n)
    margin = z * math.sqrt(p * (1 - p) / n + z**2 / (4 * n**2))
    return ((center - margin) / denom, (center + margin) / denom)
```

Use Wilson, not the naive `p ± 1.96*sqrt(p(1-p)/n)` normal approximation —
the naive interval is a well-known bad approximation near `p=0` or `p=1`
(can produce bounds outside `[0,1]`), which is exactly the regime a
`3/152`-style near-universal-failure task lands in.

### (c) Minimum sample sizes for "A > B on task T"

Computed (standard two-proportion z-test, equal group sizes, α=0.05,
power=0.80 — textbook formula, not repo-specific, sanity-checked against
known reference values):

| p1 | p2 | diff | n needed per group |
|---|---|---|---|
| 0.50 | 0.60 | 0.10 | 388 |
| 0.50 | 0.55 | 0.05 | 1565 |
| 0.70 | 0.80 | 0.10 | 294 |
| 0.10 | 0.20 | 0.10 | 199 |
| 0.90 | 0.95 | 0.05 | 435 |

**Conservative rule of thumb for this repo**: with 152 tasks and
`attempts=1` (the common case for a quick model comparison run), you have
at most 152 paired observations — nowhere near the ~300–1500 needed above
for gaps under ~10 percentage points. Practically: don't claim "model A
beats model B" from a single-attempt 152-task run unless the observed gap
is large (rule of thumb from the table: think >15-20pp) or you bump
`attempts` and use per-task pass@k instead of a single pass/fail.

### (d) Flakiness metric

Deliberately not reimplemented here — `bench-diagnostics-and-tooling`'s
`flaky_tasks.py --run ID` is the canonical, already-tested tool (within-run
disagreement across attempts of the same task). Call it; don't duplicate
its SQL.

### Shipped tool: `scripts/stats_for_pass_rates.py`

(a)-(c)/(e) above are also available as a standing CLI, stdlib-only, with
`--help` on every subcommand. Verified output (run directly):

```
$ python3 scripts/stats_for_pass_rates.py passk --n 10 --c 3 --k 1 5
pass@1 (n=10, c=3) = 0.3000
pass@5 (n=10, c=3) = 0.9167

$ python3 scripts/stats_for_pass_rates.py wilson --successes 76 --n 152
76/152 -> observed 0.5000, Wilson CI [0.4215, 0.5785] (z=1.96)

$ python3 scripts/stats_for_pass_rates.py minn --p1 0.50 --p2 0.60
p1=0.5, p2=0.6, alpha=0.05, power=0.8 -> minimum N per group = 388

$ python3 scripts/stats_for_pass_rates.py mcomp --tasks 152 --alpha 0.05
tasks=152, alpha=0.05
expected false positives: 7.60
P(>=1 false positive): 0.999589
Bonferroni-corrected per-task alpha: 3.289474e-04
```

### (e) Multiple-comparisons trap across 152 tasks

Executed for `n_tasks=152, alpha=0.05`:

```
expected number of false positives by chance alone: 7.6
P(at least one false positive across all 152 tasks): 0.999589
Bonferroni-corrected per-task alpha to hold family-wise error at 0.05: 0.000329 (~3.29e-04)
```

```python
n_tasks, alpha = 152, 0.05
expected_false_positives = n_tasks * alpha
prob_at_least_one = 1 - (1 - alpha) ** n_tasks
bonferroni_alpha = alpha / n_tasks
```

Practical reading: if you scan all 152 tasks for "model A beats model B on
this task" at the conventional per-task α=0.05 with no correction, you
should *expect* about 7-8 tasks to look like a significant difference by
chance alone even if the two models are identical — and it's essentially
certain (99.96%) at least one task will. Don't cherry-pick a handful of
"interesting" per-task differences out of a 152-task run without either a
Bonferroni-style correction or treating single-task differences as
hypothesis-generating, not conclusive.

---

## Recipe 5 — Concurrency-safety proof (for new pipeline nodes)

**Question this answers:** "I'm adding a node to `bench/core/nodes.py` —
does it actually respect the immutable-Node/mutable-Context invariant, or
did I just assume it does?"

### The invariant

Per `bench/core/context.py`'s module docstring and `CLAUDE.md`: "Nodes are
immutable configuration; all mutable state ... lives [in Context]." A
`Node` subclass may read `ctx.*` freely but must never write to `self.*`
after `__init__` — because the same `Node` object is shared across
concurrently-running attempts (verified: `bench/runner.py`'s thread pool
runs multiple attempts of the same task, i.e. the same pipeline object,
concurrently).

### Static audit checklist (AST-based, run for real)

```python
import ast
PATH = "bench/core/nodes.py"
tree = ast.parse(open(PATH).read(), filename=PATH)
findings = []
for node in ast.walk(tree):
    if not isinstance(node, ast.ClassDef):
        continue
    for item in node.body:
        if not isinstance(item, ast.FunctionDef) or item.name == "__init__":
            continue
        for sub in ast.walk(item):
            if isinstance(sub, ast.Assign):
                for t in sub.targets:
                    if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == "self":
                        findings.append((node.name, item.name, sub.lineno, t.attr))
            elif isinstance(sub, ast.AugAssign):
                t = sub.target
                if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == "self":
                    findings.append((node.name, item.name, sub.lineno, t.attr + " (augassign)"))
```

Executed against the current `bench/core/nodes.py` (36 classes scanned):

```
Findings (self.<attr> = ... outside __init__): 0
```

**Honest reporting, not overselling**: zero findings today means the
invariant currently holds for every class in this file, not that the
script is a complete proof for all future nodes — it only catches direct
`self.attr = ...` / augmented-assignment writes inside methods other than
`__init__`. It will NOT catch: mutation of a mutable object stored on
`self` (e.g. `self.some_list.append(x)` — no `Attribute` assign target, so
this audit is blind to it), or state smuggled through a closure/global.
When reviewing a new node, also manually check for exactly that pattern
(mutable default args, `self.cache = {}` in `__init__` later `.update()`d
in `run()`) since the AST check above will silently pass such a node.
A grep-only fallback for the same first-order check, useful with no
Python available: `grep -nE '^\s{8,}self\.\w+\s*=' bench/core/nodes.py |
grep -v '__init__'` (indentation-based heuristic — noisier, use the AST
version when possible).

### Shipped tool: `scripts/node_mutation_audit.py`

The static check above is also available as a standing CLI, stdlib-only,
with `--help` and a `--json` mode for scripting. Verified output (run
directly against this repo's `bench/core/nodes.py`):

```
$ python3 scripts/node_mutation_audit.py bench/core/nodes.py
Scanned 1 file(s), 36 class(es).
Findings (self.<attr> assigned outside __init__): 0
  (none)

$ python3 scripts/node_mutation_audit.py bench/core/nodes.py --json
{
  "classes_scanned": 36,
  "findings": []
}
```

Exit code is `1` if any findings are reported, `0` otherwise — wire it into
a pre-merge check for new nodes if useful, but remember the blind spots
above (mutable-object mutation, closures) before trusting a green exit code
as a full proof.

### Dynamic check: same pipeline run concurrently, assert identical results

Modeled on the pattern in `framework_tests/test_runner.py` (real threads,
`DummyModel` + `FakeSandbox`), but standalone:

```python
import threading
from bench.core.context import Context
from bench.core.nodes import run_pipeline, ExtractCode, PythonRun
from bench.dsl import LLMRun, SubstringEvaluator
from bench.llm.dummy import DummyModel
from fakes import FakeSandbox  # framework_tests/fakes.py

SHARED_PIPE = ("double 21" >> LLMRun() >> ExtractCode() >> PythonRun()
               >> SubstringEvaluator("42"))
N_THREADS = 20
results, errors = [None] * N_THREADS, []

def worker(i):
    try:
        model = DummyModel(script={"double 21": "```python\nprint(21 * 2)\n```"})
        ctx = Context(model=model, sandbox=FakeSandbox())
        ok, _ = run_pipeline(SHARED_PIPE, ctx)
        results[i] = ok
    except Exception as e:
        errors.append((i, repr(e)))

threads = [threading.Thread(target=worker, args=(i,)) for i in range(N_THREADS)]
[t.start() for t in threads]
[t.join() for t in threads]
```

Observed output (actual run, 20 threads sharing one `Node` object):

```
results: [True, True, True, True, True, True, True, True, True, True, True, True, True, True, True, True, True, True, True, True]
errors: []
PASS: all 20 concurrent attempts on the shared immutable pipeline returned identical (True) verdicts with no exceptions -- consistent with the Node-immutable/Context-mutable invariant holding.
```

Run both the static and dynamic check for any new node before merging it —
the static check is cheap and catches the common mistake instantly; the
dynamic check catches the subtler mutable-default/closure cases the static
one is blind to (though even 20 threads on `DummyModel`/`FakeSandbox` is
not a proof against every possible race — it's evidence, per
`bench-validation-and-qa`'s hierarchy, not a formal guarantee).

---

## Recipe 6 — Routing table

| Symptom | Recipe here | Sibling skill for the deeper dive |
|---|---|---|
| "Is this one pass/fail verdict actually correct?" | 1 | `bench-diagnostics-and-tooling` (schema, extraction_audit.py) |
| "Every model fails task X — spec bug or genuine gap?" | 2 | `bench-failure-archaeology` (past investigations), `bench-task-authoring` (fixing the task) |
| "Did extraction do the right thing on this weird model output?" | 3 | `bench-validation-and-qa` (test obligation), `bench-failure-archaeology` (regex war history) |
| "What's our pass@k / CI / is this run big enough to compare models?" | 4 | `bench-diagnostics-and-tooling` (the actual scripts), `llm-eval-reference` (why pass@k exists conceptually) |
| "Is my new node safe under the thread-pool runner?" | 5 | `bench-architecture-contract` (the invariant's role in the system), `bench-change-control` (merge gate) |
| "I don't know which skill owns this" | this table | re-read the "When NOT to use this skill" list above first |

---

## Provenance and maintenance

Verified 2026-07-03 against this checkout (py3.10, deps installed, network
mount, read-only git). Every numbered recipe above was executed for real,
not described from memory:

- Recipe 1: built a real attempt via `bench.store.Store` (temp SQLite),
  `DummyModel`, `FakeSandbox`, and the real `run_pipeline` — steps
  persisted and re-queried, checker recomputed independently and asserted
  equal to the stored verdict.
- Recipe 2: retold from a direct read of `legacy/TODO.md`'s `UnholyMatrix`
  section, cross-checked against the live `tasks/unholy_matrix.py` (the
  documented boundary-condition sentence is present verbatim in the current
  task file — not stale).
- Recipe 3: called the real `bench.core.extract.extract_code_candidates`
  and `strip_thinking` on a constructed adversarial case (decoy fence
  inside `<think>`, throwaway untagged block, real tagged block) and
  printed the actual candidate ranking.
- Recipe 4: `pass@k`, Wilson CI, two-proportion sample-size, and the
  multiple-comparisons arithmetic were all run as real `python3` code
  (not just stated) with the exact printed outputs reproduced above.
- Recipe 5: the AST self-mutation audit was run against the actual
  `bench/core/nodes.py` (36 classes, 0 findings today); the 20-thread
  concurrent dynamic check was run against real `DummyModel`+`FakeSandbox`
  and produced 20/20 identical passes with zero errors.
- Cross-referenced `bench-diagnostics-and-tooling/SKILL.md` for the exact
  `steps`/`attempts` schema and its own `pass_rates.py`/`flaky_tasks.py`
  semantics rather than re-deriving them, and `bench-validation-and-qa/
  SKILL.md` for the evidence-hierarchy and extraction-test-obligation rules
  this skill defers to.
- `python -m pytest framework_tests/ -q` reproduced the documented
  environmental signature on this mount: `6 failed, 121 passed in 5.86s`,
  all 6 failures the known `OSError: could not get source code` /
  `inspect.getsource` issue documented in `bench-diagnostics-and-tooling` —
  not a new regression.

Nothing in this file was invented or left as an untested claim; anything
that could not be executed (e.g. a live model, a real docker sandbox) was
explicitly out of scope per `CLAUDE.md`'s "never run a real benchmark" rule
and is not cited as if it were tested.

### Re-verification one-liners

```bash
# Framework tests still show the same known-environmental signature
python -m pytest framework_tests/ -q | tail -3

# Extraction proof snippet (Recipe 3) still ranks candidates the same way
python3 -c "
from bench.core.extract import extract_code_candidates
t = '''<think>
\`\`\`python
def scratch(): pass
\`\`\`
</think>
\`\`\`
def example(): return 1
\`\`\`
\`\`\`python
def real_solution(x): return x * 2
\`\`\`
'''
print(extract_code_candidates(t, lang='python')[0])
"

# Static self-mutation audit (Recipe 5) still finds 0 on bench/core/nodes.py
python3 -c "
import ast
tree = ast.parse(open('bench/core/nodes.py').read())
n = 0
for c in ast.walk(tree):
    if isinstance(c, ast.ClassDef):
        for m in c.body:
            if isinstance(m, ast.FunctionDef) and m.name != '__init__':
                for s in ast.walk(m):
                    if isinstance(s, ast.Assign):
                        for t in s.targets:
                            if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == 'self':
                                n += 1
print('findings:', n)
"

# Task inventory unchanged (152 tasks, 0 module errors)
python -m bench list-tasks 2>&1 | head -1
```
