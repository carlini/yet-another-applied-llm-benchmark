"""The pipeline DSL: nodes chained with >>, &, |, ~.

Same surface as the original benchmark, but nodes are immutable and receive a
per-attempt Context — so concurrent attempts never share mutable state, and
every intermediate result is recorded live instead of only at the end.

A node implements `run(ctx, value)`, a generator yielding candidate outputs.
`ThenNode` fans out over candidates, so an extractor may yield several
plausible code blocks and the rest of the pipeline is tried on each until one
path succeeds.
"""

from __future__ import annotations

import ast
import inspect
import json
import re
import shlex
import textwrap
import time

from . import extract as ex
from .context import (EVAL_LLM, LLM, PYTHON_ENV, VISION_EVAL_LLM, Context,
                      StepRecord)

MAX_ITERATIONS = 100


def _preview(value, limit=100_000):
    if isinstance(value, bytes):
        return f"<{len(value)} bytes>"
    s = value if isinstance(value, str) else repr(value)
    return s[:limit]


# ---------------------------------------------------------------------------
# Base + combinators
# ---------------------------------------------------------------------------

class Node:
    def run(self, ctx: Context, value):
        raise NotImplementedError

    # -- operators ------------------------------------------------------
    def __rshift__(self, other):
        return ThenNode(self, _wrap(other))

    def __rrshift__(self, other):
        return ThenNode(_wrap(other), self)

    def __and__(self, other):
        return AndNode(self, _wrap(other))

    def __or__(self, other):
        return OrNode(self, _wrap(other))

    def __invert__(self):
        return NotNode(self)

    def walk(self):
        """Yield every node in this subtree (for capability introspection).
        Scans all instance attributes so custom composite nodes are covered."""
        yield self
        for value in vars(self).values():
            if isinstance(value, Node):
                yield from value.walk()
            elif isinstance(value, (list, tuple)):
                for item in value:
                    if isinstance(item, Node):
                        yield from item.walk()


def _wrap(value) -> Node:
    if isinstance(value, Node):
        return value
    if isinstance(value, str):
        return StringNode(value)
    raise TypeError(f"Cannot use {type(value)} in a pipeline")


class StringNode(Node):
    def __init__(self, string: str):
        self.string = string

    def run(self, ctx, value):
        yield self.string


class ThenNode(Node):
    def __init__(self, node1: Node, node2: Node):
        self.node1 = node1
        self.node2 = node2

    def run(self, ctx, value):
        for out1 in self.node1.run(ctx, value):
            ctx.check_abort()
            yield from self.node2.run(ctx, out1)


class AndNode(Node):
    def __init__(self, node1: Node, node2: Node):
        self.node1 = node1
        self.node2 = node2

    def run(self, ctx, value):
        for out1 in self.node1.run(ctx, value):
            for out2 in self.node2.run(ctx, value):
                result = bool(out1) and bool(out2)
                ctx.record(StepRecord("logic", "And", "", str(result), ok=result))
                yield result


class OrNode(Node):
    def __init__(self, node1: Node, node2: Node):
        self.node1 = node1
        self.node2 = node2

    def run(self, ctx, value):
        for out1 in self.node1.run(ctx, value):
            for out2 in self.node2.run(ctx, value):
                result = bool(out1) or bool(out2)
                ctx.record(StepRecord("logic", "Or", "", str(result), ok=result))
                yield result


class NotNode(Node):
    def __init__(self, node1: Node):
        self.node1 = node1

    def run(self, ctx, value):
        for out1 in self.node1.run(ctx, value):
            ctx.record(StepRecord("logic", "Not", str(bool(out1)), str(not out1), ok=not out1))
            yield not out1


class Echo(Node):
    """No-op observability node (kept for compatibility; every step is
    recorded anyway)."""

    def run(self, ctx, value):
        ctx.record(StepRecord("logic", "Echo", "", _preview(value)))
        yield value


class PyFunc(Node):
    def __init__(self, runner):
        self.runner = runner

    def run(self, ctx, value):
        try:
            out = self.runner(value)
        except Exception as e:
            ctx.record(StepRecord("logic", "PyFunc", _preview(value), f"Error: {e}", ok=False))
            yield ""
            return
        if isinstance(out, tuple):
            ok, log = out
            ctx.record(StepRecord("logic", "PyFunc", _preview(value), _preview(log), ok=bool(ok)))
            yield ok
        else:
            ctx.record(StepRecord("logic", "PyFunc", _preview(value), _preview(out)))
            yield out


class UntilDone(Node):
    def __init__(self, cond: Node, body: Node, max_iters: int = MAX_ITERATIONS):
        self.cond = cond
        self.body = body
        self.max_iters = max_iters

    def run(self, ctx, value):
        for i in range(self.max_iters):
            ctx.check_abort()
            done = next(self.cond.run(ctx, value), False)
            if done:
                ctx.record(StepRecord("logic", "UntilDone", "", f"condition met after {i} iterations", ok=True))
                yield value
                return
            value = next(self.body.run(ctx, value), value)
        ctx.record(StepRecord("logic", "UntilDone", "",
                              f"max iterations ({self.max_iters}) reached", ok=False))
        yield value


# ---------------------------------------------------------------------------
# LLM nodes
# ---------------------------------------------------------------------------

def _format_judge_context(output: str) -> str:
    normalized = ex.normalize_for_extraction(output).strip()
    if not normalized:
        return ""
    sections = ["Student answer (verbatim):", "```text", normalized, "```"]
    final_answer = ex.extract_final_answer(normalized)
    if final_answer and final_answer != normalized:
        sections += ["", "Extracted final answer candidate:", "```text", final_answer, "```"]
    return "\n".join(sections)


def _augment_judge_prompt(check_prompt: str, output: str, which_llm: str) -> str:
    prompt = check_prompt.replace("<A>", output)
    if which_llm != EVAL_LLM or "<A>" not in check_prompt:
        return prompt
    judge_context = _format_judge_context(output)
    if not judge_context:
        return prompt
    return f"{prompt}\n\nFor clarity, use the structured student-answer context below.\n{judge_context}"


class LLMRun(Node):
    """Stateless single-shot query. `check_prompt` may contain <A> which is
    replaced by the incoming value (used for judge prompts)."""

    def __init__(self, check_prompt="<A>", llm=LLM, json=False, strip_think=True):
        self.check_prompt = check_prompt
        self.which_llm = llm
        self.json = json
        self.strip_think = strip_think

    def run(self, ctx, value):
        handle = getattr(ctx, self.which_llm)
        if handle is None:
            ctx.record(StepRecord("llm", "LLMRun", self.check_prompt,
                                  f"model role '{self.which_llm}' not configured", ok=False))
            yield False
            return
        to_send = _augment_judge_prompt(self.check_prompt, value if isinstance(value, str) else "", self.which_llm)
        out = handle(to_send, json=self.json)
        if self.strip_think:
            out = ex.strip_thinking(out)
        yield out


class LLMConversation(Node):
    """Multi-turn query with shared per-attempt history."""

    def __init__(self, check_prompt="<A>"):
        self.check_prompt = check_prompt

    def run(self, ctx, value):
        to_send = self.check_prompt.replace("<A>", value if isinstance(value, str) else "")
        out = ctx.conv(to_send)
        yield ex.strip_thinking(out)


class LLMVisionRun(Node):
    def __init__(self, check_prompt="<A>", llm=VISION_EVAL_LLM):
        self.check_prompt = check_prompt
        self.which_llm = llm

    def run(self, ctx, value):
        handle = getattr(ctx, self.which_llm, None)
        if handle is None:
            ctx.record(StepRecord("llm", "LLMVisionRun", self.check_prompt,
                                  "vision model not configured — skipping", ok=False))
            yield False
            return
        try:
            out = handle(self.check_prompt, add_image=value, max_tokens=512)
        except Exception as e:
            out = str(e)
        yield out


# ---------------------------------------------------------------------------
# Extraction nodes
# ---------------------------------------------------------------------------

class ExtractCode(Node):
    def __init__(self, keep_main=False, postfix="", manual=None, lang=None):
        self.keep_main = keep_main
        self.postfix = postfix
        self.manual = manual
        self.lang = lang

    # -- candidate filtering (ported + kept battle-tested heuristics) ---

    def _preprocess(self, candidate: str) -> str:
        processed = candidate.strip("\n")
        hint = (self.lang or "").lower()
        if ("python" in hint or ex.looks_like_python(processed)) and not self.keep_main:
            processed = ex.strip_python_main_blocks(processed)
        return processed.strip("\n")

    def _candidates(self, output: str):
        for candidate in ex.extract_code_candidates(output, lang=self.lang):
            processed = self._preprocess(candidate)
            if processed:
                yield processed + ("\n" + self.postfix if self.postfix else "")

    def _has_signal(self, candidate: str) -> bool:
        hint = (self.lang or "").lower()
        stripped = candidate.strip()
        if not stripped:
            return False
        nonempty = [l for l in stripped.splitlines() if l.strip()]
        if not nonempty:
            return False
        if "python" in hint or ex.looks_like_python(candidate):
            if ex.has_python_definition(candidate):
                return True
            if self.keep_main and re.search(
                    r'^\s*if\s+__name__\s*==\s*["\']__main__["\']\s*:', candidate, re.MULTILINE):
                return True
            # plain scripts (print/expr only) still count if every line looks like code
            return all(not ex._looks_like_prose_line(l) for l in nonempty)
        if "assembly" in hint:
            for line in nonempty:
                s = line.strip()
                if s.startswith((";", "//")):
                    continue
                if re.match(r"^[A-Za-z_][\w]*:\s*(?:;.*)?$", s):
                    continue
                if s.replace(",", " ").split()[0].upper() in ex._ASSEMBLY_OPS:
                    continue
                return False
            return True
        if hint in ("c", "cpp", "c++"):
            if re.search(r"^\s*#include\b", candidate, re.MULTILINE):
                return True
            if re.search(r"^\s*[A-Za-z_][\w\s\*]*\s+[A-Za-z_]\w*\s*\([^;{}]*\)\s*\{",
                         candidate, re.MULTILINE):
                return True
        return any(ex._looks_like_code_line(l) for l in nonempty)

    def _score(self, candidate: str) -> int:
        score = 0
        hint = (self.lang or "").lower()
        nonempty = [l for l in candidate.splitlines() if l.strip()]
        score += len(nonempty)
        score += sum(1 for l in nonempty if ex._looks_like_code_line(l))
        if "python" in hint or ex.looks_like_python(candidate):
            has_defs = ex.has_python_definition(candidate)
            has_main = bool(re.search(
                r'^\s*if\s+__name__\s*==\s*["\']__main__["\']\s*:', candidate, re.MULTILINE))
            score += 30 if has_defs else 0
            score += 5 if re.search(r"^\s*(?:from|import)\b", candidate, re.MULTILINE) else 0
            score -= 40 if has_main and not has_defs and not self.keep_main else 0
            score -= 8 if re.search(r"^\s*assert\b", candidate, re.MULTILINE) else 0
            score -= 8 if "All tests passed" in candidate else 0
            score -= 5 if re.search(r"^\s*tests\s*=", candidate, re.MULTILINE) else 0
        return score

    def _is_valid(self, candidate: str) -> bool:
        if not self._has_signal(candidate):
            return False
        if "python" in (self.lang or "").lower() or ex.looks_like_python(candidate):
            body = candidate
            if self.postfix and candidate.endswith("\n" + self.postfix):
                body = candidate[: -len("\n" + self.postfix)]
            try:
                ast.parse(body)
                return True
            except SyntaxError:
                return False
        return True

    def run(self, ctx, value):
        immediate = list(self._candidates(value))
        valid = [c for c in immediate if self._is_valid(c)]
        if valid:
            ranked = sorted(valid, key=self._score, reverse=True)
            ctx.record(StepRecord("extract", "ExtractCode", _preview(value), ranked[0],
                                  meta={"candidates": len(ranked)}))
            yield from ranked
            return

        # Fallback: ask a model to isolate the code.
        language = f"(in {self.lang})" if self.lang else ""
        if self.manual is not None:
            output = ctx.llm(self.manual.replace("<A>", value))
        elif self.keep_main:
            output = ctx.eval_llm(
                f"Take the below answer to my programming question {language} and return just the "
                "complete code in a single file so I can copy and paste it into an editor and "
                "directly run it. Include any header and main necessary so I can run it by "
                "copying this one file. DO NOT MODIFY THE CODE OR WRITE NEW CODE. "
                "Here is the code: \n" + value)
        else:
            output = ctx.eval_llm(
                f"Take the below answer to my programming question {language} and return just the "
                "complete code in a single file so I can copy and paste it into an editor and "
                "directly run it. Remove any test cases or example code after the function "
                "definition. Remove any main function. I will write those myself. Do include "
                "header imports. DO NOT MODIFY THE CODE OR WRITE NEW CODE. Here is the code: \n"
                + value
                + ("\nI will be running this code with the following helper functions:\n"
                   + self.postfix if self.postfix else ""))
        output = ex.strip_thinking(output)
        fallback = list(self._candidates(output))
        valid_fb = [c for c in fallback if self._is_valid(c)] or fallback
        ranked = sorted(valid_fb, key=self._score, reverse=True)
        ctx.record(StepRecord("extract", "ExtractCode(fallback)", _preview(output),
                              ranked[0] if ranked else "", ok=bool(ranked)))
        yield from ranked


class ExtractJSON(Node):
    def run(self, ctx, value):
        candidates = ex.extract_json_candidates(value)
        if candidates:
            ctx.record(StepRecord("extract", "ExtractJSON", _preview(value), candidates[0],
                                  meta={"candidates": len(candidates)}))
            yield from candidates
            return
        prompt = ("Take the below answer to my question asking for a JSON output and just "
                  "return the JSON object directly, with no other description, so I can copy "
                  "it into an editor directly:\n" + value)
        output = ctx.llm(prompt)
        candidates = ex.extract_json_candidates(output)
        ctx.record(StepRecord("extract", "ExtractJSON(fallback)", _preview(output),
                              candidates[0] if candidates else "", ok=bool(candidates)))
        yield from (candidates or [value])


# ---------------------------------------------------------------------------
# Sandbox execution nodes
# ---------------------------------------------------------------------------

def _fn_source(fn) -> str:
    """Source of a module-level function, dedented, ready to exec remotely."""
    return textwrap.dedent(inspect.getsource(fn))


class Setup(Node):
    """Run a python function inside a fresh container to set the scene."""

    def __init__(self, runner):
        self.runner = runner

    def run(self, ctx, value):
        sandbox = ctx.require_sandbox()
        code = _fn_source(self.runner) + f"\n\n{self.runner.__name__}()"
        out = sandbox.run({"setup.py": code.encode()}, [PYTHON_ENV, "setup.py"])
        ctx.record(StepRecord("setup", "Setup", code, _preview(out)))
        yield out


class PyEvaluator(Node):
    """Run a python checker function inside the container; passes iff it
    prints `final: True`."""

    def __init__(self, runner):
        self.runner = runner

    def run(self, ctx, value):
        sandbox = ctx.require_sandbox()
        code = _fn_source(self.runner) + f"\n\nprint('final: ' + str({self.runner.__name__}()))"
        out = sandbox.run({"check.py": code.encode()}, [PYTHON_ENV, "check.py"])
        ok = "final: True" in out
        ctx.record(StepRecord("eval", "PyEvaluator", code, _preview(out), ok=ok))
        yield ok


class MakeFile(Node):
    def __init__(self, name: str):
        self.name = name

    def run(self, ctx, value):
        sandbox = ctx.require_sandbox()
        data = value.encode() if isinstance(value, str) else value
        out = sandbox.run({self.name: data}, ["true"])
        ctx.record(StepRecord("run", f"MakeFile({self.name})", _preview(value), _preview(out)))
        yield out


class MakeFilesFromJSON(Node):
    def run(self, ctx, value):
        obj = None
        try:
            obj = json.loads(value)
        except (json.JSONDecodeError, TypeError):
            # tolerate fenced / prose-wrapped JSON
            for cand in ex.extract_json_candidates(value if isinstance(value, str) else ""):
                try:
                    obj = json.loads(cand)
                    break
                except json.JSONDecodeError:
                    continue

        if not isinstance(obj, dict):
            # a JSON array or scalar isn't a filename→content map: don't crash,
            # just record the shape mismatch and fail this path cleanly.
            ctx.record(StepRecord(
                "run", "MakeFilesFromJSON", _preview(value),
                f"expected a JSON object of filename→content, got {type(obj).__name__}",
                ok=False))
            yield ""
            return

        files = {}
        for k, v in obj.items():
            if isinstance(v, bytes):
                files[str(k)] = v
            elif isinstance(v, str):
                files[str(k)] = v.encode()
            else:  # numbers/bools/nested — serialize back to JSON text
                files[str(k)] = json.dumps(v).encode()
        sandbox = ctx.require_sandbox()
        out = sandbox.run(files, ["true"]) if files else ""
        ctx.record(StepRecord("run", "MakeFilesFromJSON", _preview(value),
                              f"created {len(files)} file(s)", ok=bool(files)))
        yield out


class _ExecNode(Node):
    """Common machinery for compile-and-run nodes."""
    kind = "run"

    def _files_and_cmd(self, code: str):
        raise NotImplementedError

    def _prepare(self, code: str) -> str:
        return code

    def run(self, ctx, value):
        code = self._prepare(value if isinstance(value, str) else "")
        files, cmd = self._files_and_cmd(code)
        sandbox = ctx.require_sandbox()
        out = sandbox.run(files, cmd, out_bytes=getattr(self, "out_bytes", False))
        ctx.record(StepRecord(self.kind, type(self).__name__, code, _preview(out)))
        yield out


class PythonRun(_ExecNode):
    def __init__(self, test_case="", out_bytes=False):
        self.test_case = test_case
        self.out_bytes = out_bytes

    def _prepare(self, code):
        return code + "\n\n" + self.test_case

    def _files_and_cmd(self, code):
        return {"main.py": code.encode()}, [PYTHON_ENV, "main.py"]


class SwiftRun(_ExecNode):
    def __init__(self, test_case="", out_bytes=False):
        self.test_case = test_case
        self.out_bytes = out_bytes

    def _prepare(self, code):
        return code + "\n\n" + self.test_case

    def _files_and_cmd(self, code):
        return {"main.swift": code.encode()}, ["swift", "main.swift"]


class SQLRun(_ExecNode):
    def _files_and_cmd(self, code):
        return ({"run.sql": code.encode()},
                ["sqlite3", "-init", "run.sql", "database.db", ".exit"])


class BashRun(_ExecNode):
    def __init__(self, test_case="", args=None):
        self.test_case = test_case
        self.args = args or []

    def _prepare(self, code):
        return code + "\n\n" + self.test_case

    def _files_and_cmd(self, code):
        return {"main.sh": code.encode()}, ["bash", "main.sh", *self.args]


class TerminalRun(Node):
    def run(self, ctx, value):
        if value:
            sandbox = ctx.require_sandbox()
            out = sandbox.run({"main.sh": value.encode()}, ["bash", "main.sh"])
        else:
            out = ""
        ctx.record(StepRecord("run", "TerminalRun", _preview(value), _preview(out)))
        yield out


class RustRun(_ExecNode):
    def __init__(self, test_case=""):
        self.test_case = test_case

    def _prepare(self, code):
        if "fn main" in code and "fn main" in self.test_case:
            code = code.replace("fn main", "fn __delete_this__main")
        return code + "\n\n" + self.test_case

    def _files_and_cmd(self, code):
        return ({"main.rs": code.encode(),
                 "main.sh": b"rustc -o a.out main.rs\n./a.out"},
                ["bash", "main.sh"])


class CRun(_ExecNode):
    def __init__(self, test_case="", out_bytes=False, gccflags="", argv="", source_name="main.c"):
        self.test_case = test_case
        self.out_bytes = out_bytes
        self.gccflags = gccflags
        self.argv = argv
        self.source_name = source_name

    def _prepare(self, code):
        if "int main" in code and "int main" in self.test_case:
            code = code.replace("int main", "int __delete_this__main")
        return code + "\n\n" + self.test_case

    def _files_and_cmd(self, code):
        src = shlex.quote(self.source_name)
        sh = f"gcc -o a.out {src} -lm {self.gccflags}\n./a.out {self.argv}"
        return ({self.source_name: code.encode(), "main.sh": sh.encode()},
                ["bash", "main.sh"])


class CppRun(_ExecNode):
    def __init__(self, test_case="", out_bytes=False):
        self.test_case = test_case
        self.out_bytes = out_bytes

    def _prepare(self, code):
        if "int main" in code and "int main" in self.test_case:
            code = code.replace("int main", "int __delete_this__main")
        return code + "\n\n" + self.test_case

    def _files_and_cmd(self, code):
        return ({"main.cpp": code.encode(),
                 "main.sh": b"g++ -o a.out main.cpp -lm\n./a.out"},
                ["bash", "main.sh"])


class AgentRun(Node):
    """Claude-Code-style autonomous tool-use loop.

    The incoming value is the task goal (a string). The model is given bash /
    read_file / write_file / edit_file / list_files / finish tools and works in
    its sandbox until it finishes or hits `max_turns`. Grade the result with a
    following evaluator that inspects the workspace end-state (e.g. PyEvaluator
    or `BashRun` + SubstringEvaluator).
    """

    def __init__(self, max_turns=None, extra_tools=None, goal=None, max_seconds=None):
        from .agent import DEFAULT_MAX_TURNS
        self.max_turns = max_turns or DEFAULT_MAX_TURNS
        self.extra_tools = extra_tools
        self.goal = goal   # optional: pin the goal instead of using the piped value
        self.max_seconds = max_seconds   # optional wall-clock budget for the loop

    def run(self, ctx, value):
        from .agent import run_agent
        goal = self.goal if self.goal is not None else (value if isinstance(value, str) else str(value))
        summary = run_agent(ctx, goal, max_turns=self.max_turns, extra_tools=self.extra_tools,
                            max_seconds=self.max_seconds)
        yield summary


class StartDockerJob(Node):
    """Start an interactive process in the container (terminal-agent tasks)."""

    def __init__(self, command: str, eos_string: str):
        self.command = command
        self.eos_string = eos_string

    def run(self, ctx, value):
        sandbox = ctx.require_sandbox()
        out = sandbox.start_job(self.command, self.eos_string)
        ctx.record(StepRecord("job", "StartDockerJob", self.command, _preview(out)))
        yield out


class SendStdoutReceiveStdin(Node):
    def run(self, ctx, value):
        sandbox = ctx.require_sandbox()
        out = sandbox.send_to_job(value)
        ctx.record(StepRecord("job", "SendStdoutReceiveStdin", _preview(value), _preview(out)))
        yield out


# ---------------------------------------------------------------------------
# Evaluators
# ---------------------------------------------------------------------------

class SubstringEvaluator(Node):
    def __init__(self, substr: str, lower: bool = False):
        self.substr = substr
        self.lower = lower

    def run(self, ctx, value):
        try:
            out_norm = ex.normalize_for_comparison(value)
            sub_norm = ex.normalize_for_comparison(self.substr)
            if self.lower:
                ok = sub_norm.lower() in out_norm.lower()
            else:
                ok = (self.substr in value) or (sub_norm in out_norm)
        except Exception:
            ok = False
        ok = bool(ok)
        ctx.record(StepRecord("eval", "SubstringEvaluator", self.substr, _preview(value), ok=ok))
        yield ok


class RegexEvaluator(Node):
    def __init__(self, pattern: str, ignore_case: bool = False):
        self.pattern = pattern
        self.ignore_case = ignore_case

    def run(self, ctx, value):
        flags = re.IGNORECASE if self.ignore_case else 0
        norm = ex.normalize_for_comparison(value)
        ok = bool(re.search(self.pattern, value, flags) or re.search(self.pattern, norm, flags))
        ctx.record(StepRecord("eval", "RegexEvaluator", self.pattern, _preview(value), ok=ok))
        yield ok


class ContainsIntEvaluator(Node):
    def __init__(self, num: int):
        self.num = num

    def run(self, ctx, value):
        text = value if isinstance(value, str) else str(value)
        nums = [x.replace(",", "") for x in re.findall(r"-?[\d,]*\d+\.?\d*", text)]
        ok = str(self.num) in nums
        ctx.record(StepRecord("eval", "ContainsIntEvaluator", str(self.num), _preview(value), ok=ok))
        yield ok


class EqualEvaluator(Node):
    def __init__(self, goal):
        self.goal = goal

    def run(self, ctx, value):
        ok = self.goal == value
        if not ok and isinstance(self.goal, str) and isinstance(value, str):
            ok = (ex.normalize_for_comparison(self.goal).strip()
                  == ex.normalize_for_comparison(value).strip())
        ctx.record(StepRecord("eval", "EqualEvaluator", _preview(self.goal), _preview(value), ok=ok))
        yield ok


class JSONSubsetEvaluator(Node):
    def __init__(self, goal):
        self.goal = goal

    def _check(self, goal, output) -> bool:
        if isinstance(goal, dict) and isinstance(output, dict):
            for key, val in goal.items():
                if key not in output:
                    return False
                if isinstance(val, (dict, list)):
                    if not self._check(val, output[key]):
                        return False
                elif output[key] != val:
                    return False
            return True
        if isinstance(goal, list) and isinstance(output, list):
            return all(item in output for item in goal)
        return goal == output

    def run(self, ctx, value):
        try:
            parsed = json.loads(value)
        except (json.JSONDecodeError, TypeError):
            ctx.record(StepRecord("eval", "JSONSubsetEvaluator",
                                  json.dumps(self.goal), _preview(value), ok=False,
                                  meta={"error": "invalid json"}))
            yield False
            return
        ok = bool(self._check(self.goal, parsed))
        ctx.record(StepRecord("eval", "JSONSubsetEvaluator",
                              json.dumps(self.goal), _preview(value), ok=ok))
        yield ok


# ---------------------------------------------------------------------------
# Vision helper (renders HTML to an image via headless chrome, host-side)
# ---------------------------------------------------------------------------

class SeleniumDraw(Node):
    def run(self, ctx, value):
        try:
            import random
            import tempfile

            from selenium import webdriver
            from selenium.webdriver.chrome.options import Options

            opts = Options()
            for arg in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
                        "--disable-gpu", "--disable-extensions",
                        "--disable-search-engine-choice-screen"):
                opts.add_argument(arg)
            with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False) as f:
                f.write(value)
                path = f.name
            browser = webdriver.Chrome(options=opts)
            try:
                browser.get("file://" + path)
                time.sleep(2)
                png = browser.get_screenshot_as_png()
            finally:
                browser.quit()
            ctx.record(StepRecord("run", "SeleniumDraw", _preview(value), f"<{len(png)} bytes png>"))
            yield png
        except Exception as e:
            ctx.record(StepRecord("run", "SeleniumDraw", _preview(value), f"Error: {e}", ok=False))
            yield b""


# ---------------------------------------------------------------------------
# Pipeline execution
# ---------------------------------------------------------------------------

def run_pipeline(root: Node, ctx: Context) -> tuple[bool, object]:
    """Run a task pipeline; passes if any candidate path yields truthy."""
    last = None
    for result in root.run(ctx, ""):
        last = result
        if result:
            return True, result
    return False, last


def requires_sandbox(root: Node) -> bool:
    sandbox_types = (Setup, PyEvaluator, MakeFile, MakeFilesFromJSON, _ExecNode,
                     TerminalRun, StartDockerJob, SendStdoutReceiveStdin, AgentRun)
    return any(isinstance(n, sandbox_types) for n in root.walk())


def requires_vision(root: Node) -> bool:
    return any(isinstance(n, (LLMVisionRun, SeleniumDraw)) for n in root.walk())
