"""Tests for the agent-loop runaway guards: proxy-tool hints, protocol
breakdown, degenerate-loop detection, and the wall-clock budget.

Motivated by a real incident: a context-compression proxy (headroom) rewrote
conversation history and advertised a `headroom_retrieve` tool; the model under
test burned turns calling it and concluded the on-disk files were compressed.
"""

from bench.core.agent import (MAX_IDENTICAL_CALLS, MAX_PROTOCOL_ERRORS,
                              PROTOCOL_REMINDER_AFTER, run_agent)
from bench.core.context import Context

from .fakes import FakeSandbox
from .test_agent import SequenceModel, tool


def _run(model, max_turns=30, **kw):
    steps = []
    ctx = Context(model=model, sandbox=FakeSandbox(), on_step=steps.append)
    summary = run_agent(ctx, "goal", max_turns=max_turns, **kw)
    return steps, summary


def test_proxy_tool_gets_targeted_hint():
    model = SequenceModel([
        tool("headroom_retrieve", hash="df273b74ea60"),
        tool("bash", cmd="echo ok"),
        tool("finish"),
    ])
    steps, _ = _run(model)
    obs = [s for s in steps if s.node == "agent:headroom_retrieve"]
    assert obs and obs[0].ok is False
    assert "proxy" in obs[0].output_text
    assert "intact" in obs[0].output_text          # files-on-disk clarification
    assert any(s.node == "agent:finish" for s in steps)   # model recovered


def test_unknown_plain_tool_has_no_proxy_hint():
    model = SequenceModel([tool("frobnicate", x=1), tool("finish")])
    steps, _ = _run(model)
    obs = [s for s in steps if s.node == "agent:frobnicate"]
    assert obs and "proxy" not in obs[0].output_text


def test_protocol_breakdown_aborts_early():
    model = SequenceModel(["Let me think about this step by step."])  # never a tool call
    steps, _ = _run(model, max_turns=30)
    assert any(s.node == "agent:protocol_breakdown" for s in steps)
    llm_calls = sum(1 for s in steps if s.kind == "llm")
    assert llm_calls == MAX_PROTOCOL_ERRORS        # gave up well before 30 turns


def test_tools_doc_reinjected_after_repeated_parse_errors():
    model = SequenceModel(["prose"] * PROTOCOL_REMINDER_AFTER + [tool("finish")])
    steps, _ = _run(model)
    parse_errors = [s for s in steps if s.node == "agent:parse_error"]
    assert len(parse_errors) == PROTOCOL_REMINDER_AFTER
    assert "Available tools" in parse_errors[-1].output_text
    assert "Available tools" not in parse_errors[0].output_text


def test_identical_call_loop_aborts_early():
    model = SequenceModel([tool("bash", cmd="echo hi")])   # repeats forever
    steps, _ = _run(model, max_turns=30)
    assert any(s.node == "agent:loop_detected" for s in steps)
    llm_calls = sum(1 for s in steps if s.kind == "llm")
    assert llm_calls == MAX_IDENTICAL_CALLS


def test_varied_calls_do_not_trip_loop_guard():
    model = SequenceModel(
        [tool("bash", cmd=f"echo {i}") for i in range(8)] + [tool("finish")])
    steps, _ = _run(model)
    assert not any(s.node == "agent:loop_detected" for s in steps)
    assert any(s.node == "agent:finish" for s in steps)


def test_time_budget_zero_stops_before_first_turn():
    model = SequenceModel([tool("bash", cmd="echo hi")])
    steps, summary = _run(model, max_seconds=0)
    assert any(s.node == "agent:time_budget" for s in steps)
    assert sum(1 for s in steps if s.kind == "llm") == 0
    assert "0 turn(s)" in summary


def test_no_time_budget_by_default():
    model = SequenceModel([tool("finish")])
    steps, _ = _run(model)
    assert not any(s.node == "agent:time_budget" for s in steps)
