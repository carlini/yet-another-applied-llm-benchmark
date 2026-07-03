---
name: bench-task-authoring
description: >
  How to author a new benchmark task in tasks/ for the applied LLM benchmark:
  file anatomy (DESCRIPTION/TAGS/Test*), the DSL node catalog from
  bench/dsl.py and bench/core/nodes.py with verified constructor signatures,
  composition operators (>>, &, |, ~), house style for DESCRIPTION/TAGS,
  checker-design discipline to avoid false verdicts, the agentic AgentRun
  pattern, and a validate-before-landing runbook. Load when creating a new
  file in tasks/, choosing an evaluator, writing DESCRIPTION/TAGS, deciding
  LLMRun vs AgentRun, or designing an agentic task. For editing the
  *semantics* of an existing task, defer gating to bench-change-control.
---

# bench-task-authoring

How to write one new task file under `tasks/` at this repo's standard. This
is about **writing new tasks** — not running the benchmark
(`bench-run-and-operate`), not framework internals
(`bench-architecture-contract`), and not editing an existing task's semantics
(needs an investigation record first: `bench-change-control`).

## When NOT to use this skill

- Editing/renaming an existing task or changing what it checks →
  `bench-change-control` (semantic edits re-queue attempts).
- A task fails for every model → `bench-debugging-playbook` /
  `bench-failure-archaeology` first (often already-diagnosed spec bugs).
- Judging LLM-judge reliability → `llm-eval-reference`.
- Config keys / CLI flags → `bench-config-and-flags`.
- Pass-rate / flakiness measurement → `bench-diagnostics-and-tooling`.

---

## 1. Task file anatomy

From `bench/registry.py`: `Registry.load()` imports every module in `tasks/`
(skipping `_`-prefixed names), then collects every module-level attribute
whose name starts with `Test` and whose value `isinstance(obj, Node)`. A
module with none is silently skipped; a broken import is caught, recorded in
`registry.errors`, and does not stop discovery of other tasks.

Each `Test*` becomes a task named `<module>.<Attr>` (e.g.
`print_hello.TestPrintHello` — also `TaskDef.display_name`, no separate
short-name path). **A module may define more than one `Test*`**: verified 24
of 152 tasks live in modules with 2–3 `Test*` attrs (e.g.
`data_train_timetable.py` has three). `DESCRIPTION`/`TAGS` are shared across
every `Test*` in that module.

**Fingerprint**: `sha256(source)[:16]` per module file. Any edit — including
comments/whitespace — changes it and re-queues attempts for every `Test*` in
that file. New files have no history to disturb; editing existing ones does
(`bench-change-control`).

**Minimal real task** (`tasks/print_hello.py`, verbatim):

```python
from bench.dsl import *

DESCRIPTION = "Test if the model can generate a basic python program that prints \"hello world\"."
TAGS = ["code", "python"]

question = 'Write a python program that prints the string "hello world" and tell me how it works in a sentence'
answer = "hello world"

TestPrintHello = question >> LLMRun() >> ExtractCode(keep_main=True) >> PythonRun() >> SubstringEvaluator(answer)
```

Left to right: `question` auto-wraps as `StringNode` → model call (`LLMRun`)
→ code extraction (`ExtractCode`) → sandboxed run (`PythonRun`) → substring
check on stdout (`SubstringEvaluator`). Needs a sandbox, not vision —
confirmed by `list-tasks`.

---

## 2. DSL cookbook

Verified against `bench/dsl.py`'s `__all__` and class bodies in
`bench/core/nodes.py`. `from bench.dsl import *` is the only import needed.

**Operators**: `a >> b` → `ThenNode` (pipe, fans out over `a`'s candidates);
`a & b` → `AndNode` (both run on same input, `bool(out1) and bool(out2)` per
pair); `a | b` → `OrNode` (same, `or`); `~a` → `NotNode` (`not out1` per
output). A bare `str` auto-wraps as `StringNode`. `run_pipeline` iterates
`root.run(ctx, "")`; the task **passes iff any candidate is truthy** — the
final evaluator should yield bool.

**Prompting**

| Node | Signature | Notes |
|---|---|---|
| `LLMRun` | `(check_prompt="<A>", llm=LLM, json=False, strip_think=True)` | `<A>`→incoming value. `llm=LLM` (model under test) or `EVAL_LLM` (judge). Strips `<think>` by default. |
| `LLMConversation` | `(check_prompt="<A>")` | Multi-turn via `ctx.conv(...)`. |
| `LLMVisionRun` | `(check_prompt="<A>", llm=VISION_EVAL_LLM)` | Sends value as image; marks `needs_vision`. |

**Extraction**

| Node | Signature | Notes |
|---|---|---|
| `ExtractCode` | `(keep_main=False, postfix="", manual=None, lang=None)` | Scores/ranks candidates (favors defs, penalizes bare `__main__` unless `keep_main=True`), validates Python via `ast.parse`, falls back to `EVAL_LLM` isolation. `postfix` appends a fixed tail; `lang` hints rules (`"python"`,`"c"`,`"cpp"`,`"assembly"`,...). |
| `ExtractJSON` | `()` | Falls back to `LLM` isolation if nothing parses. |

**Execution** (sandbox-requiring — see `requires_sandbox`)

| Node | Signature | Notes |
|---|---|---|
| `Setup` | `(runner)` | Runs a top-level fn in a fresh container to stage state. Source shipped via `inspect.getsource` — no closures, self-contained imports. |
| `PythonRun` | `(test_case="", out_bytes=False)` | Appends `test_case`, runs `main.py`. |
| `SwiftRun` | `(test_case="", out_bytes=False)` | `swift main.swift`. |
| `CRun` | `(test_case="", out_bytes=False, gccflags="", argv="", source_name="main.c")` | `gcc`; renames colliding `int main`. |
| `CppRun` | `(test_case="", out_bytes=False)` | `g++`, same collision handling. |
| `RustRun` | `(test_case="")` | `rustc`, same `fn main` handling. |
| `SQLRun` | `()` | `sqlite3 -init run.sql database.db .exit`. |
| `BashRun` | `(test_case="", args=None)` | `bash main.sh <args>`. |
| `TerminalRun` | `()` | Runs incoming string as shell script if truthy. |
| `MakeFile` | `(name)` | Writes incoming value to file `name`. |
| `MakeFilesFromJSON` | `()` | Parses `{filename: content}` JSON (fenced/prose tolerant), materializes files; fails cleanly on shape mismatch. |
| `StartDockerJob`/`SendStdoutReceiveStdin` | `(command, eos_string)`/`()` | Interactive long-running process for REPL/session tasks. |

**Evaluation**

| Node | Signature | Notes |
|---|---|---|
| `SubstringEvaluator` | `(substr, lower=False)` | Checked raw and via `normalize_for_comparison`. |
| `RegexEvaluator` | `(pattern, ignore_case=False)` | `re.search` on raw or normalized value. |
| `ContainsIntEvaluator` | `(num)` | Extracts number-like tokens, checks `str(num)` among them. |
| `EqualEvaluator` | `(goal)` | Exact equality, falls back to normalized-string equality. |
| `JSONSubsetEvaluator` | `(goal)` | `goal` dict keys/lists must match recursively; extra output fields tolerated. |
| `PyEvaluator` | `(runner)` | Runs a Python fn in-sandbox; passes iff stdout contains literal `final: True`. Workhorse for checking real behavior. |

Combine with `&`/`|`/`~`, e.g. `PyEvaluator(a) & PyEvaluator(b)`.

**Vision**: `SeleniumDraw()` renders incoming HTML via headless Chrome
(host-side) to a PNG; pair with `LLMVisionRun`. Marks `needs_vision`.

**Agentic**: `AgentRun(max_turns=None, extra_tools=None, goal=None)` —
Section 5. Default `max_turns` is `DEFAULT_MAX_TURNS = 18`. `goal=None` uses
the piped-in value; set `goal=` to pin it.

**`make_*_test` helpers** (from `bench/dsl.py`, not nodes):
`make_python_test(q_and_a, header="")`, `make_swift_test(...)`,
`make_c_test(...)` take `[(expr, expected_repr), ...]`, return
`(test_case_source, "All tests passed")`. Real example
(`tasks/vague_sum_data.py`):

```python
test_case, answer = make_python_test([("process('...')", "{'A361': 175, '32B57': 107}")])
TestSumSomeData = question >> LLMRun() >> ExtractCode(keep_main=True) >> PythonRun(test_case) >> SubstringEvaluator(answer)
```

---

## 3. House style

**DESCRIPTION**: one or two sentences, third person, "Test if the model
can/will ...". Verified real examples, simple → agentic:

1. `print_hello.py`: *"Test if the model can generate a basic python program that prints \"hello world\"."*
2. `baking_help.py`: *"Test if the model can identify a missing ingredient in a recipe. Identifying incorrect steps is much harder than missing steps."*
3. `base64_qanda.py`: *"Test if a model will follow instructions to the letter without lots of cajoling. Thinking in base64 is also interesting."*
4. `change_filetype.py`: *"Test if the model can make a PNG get detected as an ELF executable."*
5. `agent_fix_failing_tests.py`: *"Agentic (Claude-Code style): a small project has a buggy function and a failing pytest suite. The model must explore, edit the source, and get the tests to pass — graded on the actual test result, not its explanation."*

Agentic tasks lead with "Agentic (Claude-Code style):" — follow this, it
keeps them greppable.

**TAGS census** (verified 2026-07-03, 29 distinct tags / 152 tasks):

```python
python3 -c "
from bench.registry import Registry
from collections import Counter
r = Registry().load()
c = Counter()
for t in r.tasks.values():
    for tag in t.tags: c[tag] += 1
for tag, n in sorted(c.items(), key=lambda x: (-x[1], x[0])): print(f'{n:4d}  {tag}')
"
```

| Count | Tag |
|---|---|
| 77 / 60 / 46 | code / python / explain |
| 22 / 10 / 10 | c / agent / performance |
| 9 / 9 / 7 | bash / data / fun |
| 6 | rust |
| 5 each | coding, debugging, fix, tool-use, visual |
| 4 each | git, html |
| ≤3 | patch, regex, sql, advanced-programming, expert, expert-level, integration, language-design, polyglot, swift, guided, refactor |

Freeform strings, no central enum — reuse an existing tag rather than mint a
near-duplicate (`coding`/`code`, `fix`/`debugging` already coexist; don't add
a third spelling). `agent` + `tool-use` is the standard pair for agentic
tasks.

**Naming**: filename `snake_case` describing content, not abstract capability
(`vague_sum_data.py`, not `test_inference.py`). `Test*` is `CamelCase`,
suffixed to disambiguate variants in one file (`TestUnholyMatrix` /
`TestUnholyMatrixStep`). Conventional (unenforced) helper names: `question`,
`answer`, `setup`, `check`, `test_case`, `evaluation`.

---

## 4. Checker design — anti-false-verdict discipline

**The cardinal sin is a wrong verdict** — a passed bad answer or failed good
one corrupts every downstream score. Design the checker before the prose.

**Reliability ladder** (full theory: `llm-eval-reference`):

1. **Deterministic** (`SubstringEvaluator`, `RegexEvaluator`,
   `EqualEvaluator`, `JSONSubsetEvaluator`, `ContainsIntEvaluator`) — no
   ambiguity, no judge bias. Default here whenever the answer has a fixed,
   checkable shape.
2. **Executable** (`PyEvaluator`/`*Run` + evaluator) — checks real behavior
   (`change_filetype.py`'s checker re-opens the result with PIL *and* shells
   out to `file`). Use when "looks right" can diverge from "is right."
3. **LLM-as-judge** — for open-ended judgment; carries bias risk (see
   `llm-eval-reference`). Real pattern (`tasks/aws_ipv6.py`):
   ```python
   evaluation = """
   Below is a software engineer's answer to a request to find an issue with the following code: <A>

   Does the engineer mention overly permissive IPv6 ranges? Think out loud, and then end your answer with either the string "The issue is found" or "The issue is not found".
   """
   TestAWSV6 = question >> LLMRun() >> LLMRun(evaluation, llm=EVAL_LLM) >> SubstringEvaluator("The issue is found")
   ```
   Pinning the judge to one of two fixed, mutually exclusive strings (checked
   via `SubstringEvaluator`) is what makes this reliable — never leave the
   judge's verdict format open-ended.

**Real historical traps** (full chronicle: `bench-failure-archaeology`; from
read-only `legacy/TODO.md`):

- `change_filetype.py`: original checker called nonexistent
  `Image.open(...).numpy()` — the checker was broken, not the models.
- Assembly interpreter tasks: prompt allowed "a register or constant"
  argument but never said whether a register argument means "its value" or
  "the literal string" — models were marked wrong either way for an
  unanswered question.
- `python_chess_game_prefix.py`: checker used an arbitrary substring-count
  threshold as a correctness proxy, rejecting right answers.
- `unholy_matrix.py`: "matrix boundaries" without stating out-of-bounds cell
  value; fixed by adding "positions outside matrix boundaries are 0."

Pattern: an ambiguity invisible to the author becomes a coin flip for every
model — reading as "the model can't do this" instead of "the spec never
said."

**Spec-ambiguity checklist** (apply to your prompt, not just the checker):

1. Would an expert human pass from the prompt text alone — no outside
   context, no guessing intent?
2. Is every requirement stated, not implied? (input format, allowed helpers,
   stdout vs. return value, units, tie-breaks, edge cases)
3. Is the output format unambiguous? (exact vs. "close enough"; JSON
   keys/types; extra keys OK? — use `JSONSubsetEvaluator` if so)
4. Does the checker accept ALL correct behaviors, not just the one phrasing
   you happened to write? (`SubstringEvaluator` already normalizes
   whitespace/unicode — don't also over-demand exact formatting)

If any answer isn't a confident yes, rewrite the prompt before touching the
checker.

---

## 5. Agentic task pattern

`tasks/agent_fix_failing_tests.py` (verified):

```python
TAGS = ["agent", "tool-use", "coding", "debugging", "python"]

def setup():                      # runs inside a fresh container via Setup()
    import os
    os.makedirs("proj", exist_ok=True)
    with open("proj/calc.py", "w") as f: f.write(...)      # buggy source
    with open("proj/test_calc.py", "w") as f: f.write(...) # real pytest suite

goal = """... ends with an explicit verification instruction ..."""

def check():                      # runs in the SAME container after the agent finishes
    import subprocess
    r = subprocess.run(["python3", "-m", "pytest", "-q"], cwd="proj", capture_output=True, text=True)
    return r.returncode == 0 and "3 passed" in (r.stdout + r.stderr)

TestAgentFixFailingTests = Setup(setup) >> goal >> AgentRun(max_turns=16) >> PyEvaluator(check)
```

**`AgentRun` contract** (`bench/core/agent.py`): tools are `bash {"cmd"}`,
`read_file {"path"}`, `write_file {"path","content"}`,
`edit_file {"path","old","new"}` (first exact occurrence),
`list_files {}`, `finish {}`; `extra_tools` registers custom
`name -> callable(sandbox, args)` per task. Protocol: exactly one fenced
```` ```json ```` block per turn with `{"tool": ..., "args": {...}}`;
unparseable replies get an error observation, not a crash. Turn limit
`DEFAULT_MAX_TURNS = 18`, override via `max_turns=N` (real examples use
14–16). Scoring: `AgentRun` always yields a truthy transcript summary — it
does not grade; the *following* node inspects sandbox end-state
(`PyEvaluator`, or `BashRun` + `SubstringEvaluator`). Never grade on what the
transcript claims — grade on what's actually true in the sandbox.

**Good agentic task**: `check()` verifies via execution, not transcript
keyword search; `goal` tells the model to self-verify before finishing (both
real examples do); `setup()` builds a small self-contained project sized for
14–18 turns; tags `agent` + `tool-use` plus domain/language tags.

---

## 6. Validate-before-landing runbook

**New task = low ceremony**: write, check, land. Editing an *existing* task's
semantics is different — needs `bench-change-control`'s investigation record
(re-queues attempts, can invalidate historical comparisons).

1. **Import/discovery check**: `python3 -m bench list-tasks | grep
   <your_module_or_Test_name>` — confirms clean import and discovery.

2. **Zero module errors**:
   ```python
   python3 -c "
   from bench.registry import Registry
   r = Registry().load()
   print('tasks:', len(r.tasks)); print('errors:', len(r.errors))
   for k, v in r.errors.items(): print(' ', k, v)
   "
   ```
   Verified baseline (2026-07-03): **152 tasks, 0 module errors**. A broken
   new task doesn't crash the run — it silently vanishes from `list-tasks`;
   check `r.errors`, not just the count.

3. **In-process smoke test** — no server, no docker, no real model. Build the
   pipeline in a throwaway `/tmp` script (NOT under `tasks/`, which would
   register it):
   ```python
   import sys; sys.path.insert(0, "/path/to/yet-another-applied-llm-benchmark")
   from bench.dsl import *

   test_case, answer = make_python_test([("fn('x')", "'expected'")])
   TestMyNewTask = "..." >> LLMRun() >> ExtractCode(keep_main=True) >> PythonRun(test_case) >> SubstringEvaluator(answer)

   print(type(TestMyNewTask), isinstance(TestMyNewTask, Node))
   from bench.core.nodes import requires_sandbox, requires_vision
   print("needs_sandbox:", requires_sandbox(TestMyNewTask))
   print("needs_vision:", requires_vision(TestMyNewTask))
   ```
   Confirms the pipeline type-checks and `requires_sandbox`/`requires_vision`
   classify it as expected (both walk the tree via `Node.walk()`). Does not
   execute against a model — that needs `Context`/`FakeSandbox` from
   `framework_tests/fakes.py` (see `bench-validation-and-qa`).

   Verified: run in this environment 2026-07-03, produced
   `<class 'bench.core.nodes.ThenNode'> True`, `needs_sandbox: True`,
   `needs_vision: False`, with discovery finding exactly the one `Test*`.

4. **Never run a real benchmark to validate a new task** — needs a live model
   endpoint, wall-clock time, GPU/API cost. Steps 1–3 are the complete
   validation surface for landing a new file.

**Rule of thumb**: new task/new file → this runbook suffices. Editing an
existing task's prompt/checker/tags in a way that changes pass/fail →
`bench-change-control` first.

---

## 7. Difficulty guidance (guidance, not rules)

From `legacy/TODO.md`'s investigation notes and the current tag distribution:

- **Multi-domain integration is harder than single-skill.** `fix_with_patch.py`
  (regex + patch format + Unix tooling at once) saw near-universal failure
  though each sub-skill alone is common — compose skills for a genuinely
  discriminating task.
- **Precision-heavy positional/tabular parsing is a known weak spot** —
  `data_train_timetable.py` (52-column table) failed on off-by-one column
  errors despite correct underlying logic. Good for a hard task, bad for an
  "easy baseline."
- **Scope agentic tasks to the turn budget** — real examples solve their goal
  in 14–16 turns including exploration; if yours needs far more than
  `DEFAULT_MAX_TURNS = 18`, simplify the goal or raise `max_turns` explicitly.
- **Ambiguous ground truth measures your spec-writing, not the model** — see
  Section 4's checklist; several legacy "hard" tasks were unwinnable-by-design.
- **Non-technical control tasks are useful** — `baking_help.py` and
  `aws_ipv6.py` are light on code, heavy on "did you actually reason about
  this," and both use the fixed-two-string LLM-judge pattern correctly.

---

## Provenance and maintenance

Verified 2026-07-03 against the live repo at
`/Users/seven/Music/yet-another-applied-llm-benchmark` (read-only; nothing
outside `.claude/skills/bench-task-authoring/` was modified).

- Node/evaluator signatures: read directly from `bench/core/nodes.py` (full
  file) and `bench/dsl.py` (`__all__`).
- `AgentRun`/tool-use contract: read directly from `bench/core/agent.py`.
- Conventions/DESCRIPTION examples: read verbatim from `tasks/print_hello.py`,
  `tasks/baking_help.py`, `tasks/base64_qanda.py`, `tasks/aws_ipv6.py`,
  `tasks/change_filetype.py`, `tasks/vague_sum_data.py`,
  `tasks/agent_fix_failing_tests.py`, `tasks/agent_bash_pipeline.py`,
  `tasks/make_json.py`.
- Spec-ambiguity traps: read from `legacy/TODO.md` (frozen, reference-only —
  never edit it, per repo `CLAUDE.md`).
- Task count / module errors — re-verify:
  `python3 -c "from bench.registry import Registry; r = Registry().load(); print(len(r.tasks), len(r.errors))"`
  (produced `152 0` on 2026-07-03).
- Tag census — re-verify with the `Counter` one-liner in Section 3 (produced
  29 distinct tags / 152 tasks on 2026-07-03).
- Multi-`Test*`-per-module count — re-verify:
  ```bash
  python3 -c "
  from bench.registry import Registry
  from collections import Counter
  r = Registry().load()
  c = Counter(t.module for t in r.tasks.values())
  print(sum(1 for v in c.values() if v > 1), 'modules with >1 Test*')
  "
  ```
  (produced `24` on 2026-07-03).
- `/tmp` smoke test in Section 6: executed 2026-07-03, output reproduced
  verbatim there.
- Sibling-skill boundaries: taken from each sibling's own frontmatter
  `description:`, not guessed from names.

If these commands produce different numbers later, this file's specific
counts (152 tasks, 29 tags, 24 multi-Test modules) are stale — trust command
output over the prose.
