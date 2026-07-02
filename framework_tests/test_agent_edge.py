"""Edge cases for the agent tool loop and its parser."""

import json

from bench.core.agent import _dispatch_tool, _parse_tool_call, _truncate
from bench.core.context import Context
from bench.core.nodes import run_pipeline
from bench.dsl import AgentRun, PyEvaluator

from .fakes import FakeSandbox
from .test_agent import SequenceModel, tool


# -- parser ----------------------------------------------------------------

def test_parse_prefers_object_with_tool_key():
    # a config-ish object first, then the real tool call
    text = '{"settings": {"x": 1}}\n```json\n{"tool": "bash", "args": {"cmd": "ls"}}\n```'
    assert _parse_tool_call(text)["tool"] == "bash"


def test_parse_handles_args_missing():
    call = _parse_tool_call('{"tool": "list_files"}')
    assert call["tool"] == "list_files"


def test_parse_none_on_garbage():
    assert _parse_tool_call("just talking, no json") is None


def test_truncate_marks_when_over_limit():
    out = _truncate("y" * 10000, limit=100)
    assert out.startswith("y" * 100) and "truncated" in out


# -- tool dispatch (using FakeSandbox directly) ----------------------------

def _sb():
    sb = FakeSandbox()
    sb.ensure_started()
    return sb


def test_write_then_read():
    sb = _sb()
    ctx = Context(model=SequenceModel([]), sandbox=sb)
    obs, ok = _dispatch_tool(ctx, sb, "write_file", {"path": "a.txt", "content": "hello"}, None)
    assert ok and "wrote" in obs
    obs, ok = _dispatch_tool(ctx, sb, "read_file", {"path": "a.txt"}, None)
    assert "hello" in obs


def test_write_file_dict_content_serialized():
    sb = _sb()
    ctx = Context(model=SequenceModel([]), sandbox=sb)
    _dispatch_tool(ctx, sb, "write_file", {"path": "d.json", "content": {"k": 1}}, None)
    obs, _ = _dispatch_tool(ctx, sb, "read_file", {"path": "d.json"}, None)
    assert json.loads(obs) == {"k": 1}


def test_edit_file_missing_old_reports_error():
    sb = _sb()
    ctx = Context(model=SequenceModel([]), sandbox=sb)
    _dispatch_tool(ctx, sb, "write_file", {"path": "m.py", "content": "x=1"}, None)
    obs, ok = _dispatch_tool(ctx, sb, "edit_file",
                             {"path": "m.py", "old": "NOPE", "new": "y"}, None)
    assert not ok and "not found" in obs


def test_bash_requires_cmd():
    sb = _sb()
    ctx = Context(model=SequenceModel([]), sandbox=sb)
    obs, ok = _dispatch_tool(ctx, sb, "bash", {}, None)
    assert not ok and "requires" in obs


def test_unknown_tool_message():
    sb = _sb()
    ctx = Context(model=SequenceModel([]), sandbox=sb)
    obs, ok = _dispatch_tool(ctx, sb, "frobnicate", {}, None)
    assert not ok and "unknown tool" in obs


def test_custom_tool_hook():
    sb = _sb()
    ctx = Context(model=SequenceModel([]), sandbox=sb)
    called = {}

    def my_tool(sandbox, args):
        called["args"] = args
        return "custom-result"

    obs, ok = _dispatch_tool(ctx, sb, "mytool", {"z": 9}, {"mytool": my_tool})
    assert ok and obs == "custom-result" and called["args"] == {"z": 9}


# -- loop behavior ---------------------------------------------------------

def test_agent_recovers_from_unparseable_then_finishes():
    model = SequenceModel([
        "I think I'll just chat instead of calling a tool",   # unparseable
        tool("write_file", path="ok.txt", content="done"),
        tool("finish"),
    ])
    sb = FakeSandbox()

    def check():
        return open("ok.txt").read() == "done"

    ctx = Context(model=model, sandbox=sb)
    ok, _ = run_pipeline("g" >> AgentRun(max_turns=8) >> PyEvaluator(check), ctx)
    assert ok


def test_agent_args_not_dict_is_tolerated():
    # model emits args as a list; loop shouldn't crash
    model = SequenceModel(['{"tool": "list_files", "args": [1,2]}', tool("finish")])
    sb = FakeSandbox()
    ctx = Context(model=model, sandbox=sb)
    out = None
    for o in AgentRun(max_turns=4).run(ctx, "goal"):
        out = o
    assert "finish" in out
