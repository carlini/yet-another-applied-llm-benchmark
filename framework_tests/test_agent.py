"""Tests for the Claude-Code-style AgentRun tool loop, driven by a scripted
model that emits tool calls turn by turn."""

from dataclasses import dataclass, field

from bench.core.agent import _parse_tool_call
from bench.core.context import Context
from bench.core.nodes import run_pipeline
from bench.dsl import *
from bench.llm.client import LLMResult

from .fakes import FakeSandbox


@dataclass
class SequenceModel:
    """Returns queued responses in order, ignoring the prompt."""
    responses: list
    name: str = "seq"
    model_id: str = "seq"
    hparams: dict = field(default_factory=dict)
    i: int = 0

    def chat(self, conversation, json_mode=False, image=None, max_tokens=None,
             abort_event=None):
        r = self.responses[min(self.i, len(self.responses) - 1)]
        self.i += 1
        return LLMResult(text=r, prompt_tokens=1, completion_tokens=1, model="seq")


def tool(name, **args):
    import json
    return f'```json\n{json.dumps({"tool": name, "args": args})}\n```'


def flat_tool(name, **args):
    """Flat tool-call shape: args live at the top level, not under "args".

    Many models emit this shape even when the prompt asks for the nested
    {"tool": ..., "args": {...}} shape — the agent loop should accept both.
    """
    import json
    return f'```json\n{json.dumps({"tool": name, **args})}\n```'


def test_parse_tool_call_variants():
    assert _parse_tool_call('```json\n{"tool":"bash","args":{"cmd":"ls"}}\n```')["tool"] == "bash"
    assert _parse_tool_call('sure: {"tool": "finish", "args": {}}')["tool"] == "finish"
    assert _parse_tool_call("no tool here") is None


def test_agent_write_and_finish():
    model = SequenceModel([
        tool("write_file", path="hello.txt", content="hi there"),
        tool("finish"),
    ])
    sandbox = FakeSandbox()

    def check():
        return open("hello.txt").read() == "hi there"

    ctx = Context(model=model, sandbox=sandbox)
    ok, _ = run_pipeline("goal" >> AgentRun(max_turns=5) >> PyEvaluator(check), ctx)
    assert ok is True


def test_agent_bash_and_readback():
    model = SequenceModel([
        tool("bash", cmd="echo carol > answer.txt"),
        tool("read_file", path="answer.txt"),
        tool("finish"),
    ])
    sandbox = FakeSandbox()

    def check():
        return open("answer.txt").read().strip() == "carol"

    ctx = Context(model=model, sandbox=sandbox)
    ok, _ = run_pipeline("goal" >> AgentRun(max_turns=6) >> PyEvaluator(check), ctx)
    assert ok


def test_agent_edit_file():
    model = SequenceModel([
        tool("write_file", path="m.py", content="x = 1\nprint(x)\n"),
        tool("edit_file", path="m.py", old="x = 1", new="x = 42"),
        tool("bash", cmd="python3 m.py"),
        tool("finish"),
    ])
    sandbox = FakeSandbox()

    def check():
        import subprocess
        r = subprocess.run(["python3", "m.py"], capture_output=True, text=True)
        return r.stdout.strip() == "42"

    ctx = Context(model=model, sandbox=sandbox)
    ok, _ = run_pipeline("goal" >> AgentRun(max_turns=6) >> PyEvaluator(check), ctx)
    assert ok


def test_agent_hits_turn_limit_without_finish():
    # model that never finishes — just lists files forever
    model = SequenceModel([tool("list_files")])
    sandbox = FakeSandbox()
    steps = []
    ctx = Context(model=model, sandbox=sandbox, on_step=steps.append)
    summary = None
    for out in AgentRun(max_turns=3).run(ctx, "do something"):
        summary = out
    assert "3 turn" in summary
    assert any(s.node == "agent:max_turns" for s in steps)


def test_agent_records_tool_steps():
    model = SequenceModel([tool("bash", cmd="echo hi"), tool("finish")])
    sandbox = FakeSandbox()
    steps = []
    ctx = Context(model=model, sandbox=sandbox, on_step=steps.append)
    list(AgentRun(max_turns=4).run(ctx, "goal"))
    kinds = [(s.kind, s.node) for s in steps]
    assert ("tool", "agent:bash") in kinds
    assert ("tool", "agent:finish") in kinds
    assert any(k == "llm" for k, _ in kinds)


def test_agent_unknown_tool_recovers():
    model = SequenceModel([
        tool("frobnicate", x=1),          # unknown
        tool("bash", cmd="echo ok > f.txt"),
        tool("finish"),
    ])
    sandbox = FakeSandbox()

    def check():
        return open("f.txt").read().strip() == "ok"

    ctx = Context(model=model, sandbox=sandbox)
    ok, _ = run_pipeline("g" >> AgentRun(max_turns=6) >> PyEvaluator(check), ctx)
    assert ok


def test_agent_accepts_flat_tool_args():
    # Models often emit {"tool":"bash","cmd":"..."} (flat) instead of the
    # documented {"tool":"bash","args":{"cmd":"..."}} (nested). Both must work.
    model = SequenceModel([
        flat_tool("bash", cmd="echo carol > answer.txt"),
        flat_tool("read_file", path="answer.txt"),
        flat_tool("finish"),
    ])
    sandbox = FakeSandbox()

    def check():
        return open("answer.txt").read().strip() == "carol"

    ctx = Context(model=model, sandbox=sandbox)
    ok, _ = run_pipeline("goal" >> AgentRun(max_turns=6) >> PyEvaluator(check), ctx)
    assert ok


def test_agent_accepts_flat_finish():
    # A flat {"tool":"finish"} with no args key at all must still terminate.
    model = SequenceModel([
        flat_tool("bash", cmd="echo hi > f.txt"),
        '```json\n{"tool":"finish"}\n```',
    ])
    sandbox = FakeSandbox()

    def check():
        return open("f.txt").read().strip() == "hi"

    ctx = Context(model=model, sandbox=sandbox)
    ok, _ = run_pipeline("goal" >> AgentRun(max_turns=4) >> PyEvaluator(check), ctx)
    assert ok


def test_agent_nested_args_win_over_flat():
    # When the model emits BOTH shapes in one call, explicit "args" wins.
    # Verifies the merge precedence in run_agent's arg normalization.
    model = SequenceModel([
        '```json\n{"tool":"bash","args":{"cmd":"echo nested > f.txt"},"cmd":"echo flat > f.txt"}\n```',
        tool("finish"),
    ])
    sandbox = FakeSandbox()

    def check():
        return open("f.txt").read().strip() == "nested"

    ctx = Context(model=model, sandbox=sandbox)
    ok, _ = run_pipeline("goal" >> AgentRun(max_turns=4) >> PyEvaluator(check), ctx)
    assert ok
