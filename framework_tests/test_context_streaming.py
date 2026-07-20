"""Integration tests for LLMHandle streaming.

Covers R1, R2, R6, R7, R8, R13 — the seam between LLMHandle.__call__,
the Context.open_step / record(step_id=...) plumbing from U3, and the
StreamingAccumulator from U3.

Test-first per U4 Execution note: these tests fail against the
pre-refactor LLMHandle.__call__ (no streaming path), then pass after
LLMHandle consumes ctx.open_step / ctx.record(step_id=...).
"""

import threading
import time
from pathlib import Path

import pytest

from bench.core.context import Context, StepRecord
from bench.core.streaming import StreamingAccumulator, ACCUMULATOR
from bench.llm.client import LLMResult, LLMStreamChunk, LLMError
from bench.llm.dummy import DummyModel
from bench.store import Store


# -- helpers ---------------------------------------------------------------

class NonStreamingModel:
    """A model that only implements chat() — exercises the sync fallback
    branch in LLMHandle.__call__."""
    name = "nonstream"
    model_id = "nonstream"
    hparams = {}

    def chat(self, conversation, json_mode=False, image=None,
             max_tokens=None, abort_event=None):
        prompt = conversation if isinstance(conversation, str) else conversation[-1]
        return LLMResult(text="sync answer", prompt_tokens=1,
                         completion_tokens=1, duration_ms=1, model="nonstream")


class MidStreamFailureModel:
    """Yields one chunk, then raises LLMError with .partial set — exercises
    the partial-thinking-on-failure path."""
    name = "midfail"
    model_id = "midfail"
    hparams = {}

    def chat_stream(self, conversation, json_mode=False, image=None,
                    max_tokens=None, abort_event=None):
        yield LLMStreamChunk(reasoning_content="thinking before crash",
                             content="")
        yield LLMStreamChunk(reasoning_content=" more thinking",
                             content="partial answer ")
        raise LLMError("boom mid-stream", partial="partial answer ")


@pytest.fixture
def fresh_store(tmp_path):
    store = Store(str(tmp_path / "test.db"))
    run_id = store.create_run(name="t", model="m", eval_model=None,
                               attempts=1, concurrency=1, config={},
                               tasks=["taskA"])
    attempt_id = store._conn().execute(
        "SELECT id FROM attempts").fetchone()["id"]
    return store, attempt_id


# -- streaming path populates accumulator mid-flight -----------------------

def test_streaming_populates_accumulator_mid_flight():
    """Covers AE1, AE2 / R1, R6: with chat_stream present and on_step_start
    wired, the accumulator is non-empty BEFORE __call__ returns."""
    acc = StreamingAccumulator()
    starts = []

    def on_step_start(kind, node, input_text):
        # Pre-insert a fake step_id and register on the accumulator.
        sid = 100
        starts.append(sid)
        acc.register(sid)
        return sid

    def on_step(step, step_id=None):
        pass  # don't care for this test

    model = DummyModel(stream_script={"q": [("", "a1"), ("", "a2"), ("", "a3")]},
                       chunk_delay=0.05)
    ctx = Context(model=model, on_step=on_step, on_step_start=on_step_start)
    # Hack: inject our test accumulator. The LLMHandle uses ctx._accumulator
    # if set, else falls back to the module-level ACCUMULATOR. We test the
    # module-level path separately below; here we wire the local one.
    ctx._accumulator = acc

    result = {}

    def worker():
        result["text"] = ctx.llm("q")

    t = threading.Thread(target=worker)
    t.start()
    # Wait long enough for chunk 1-2 to land but before the call returns.
    time.sleep(0.08)
    snap = acc.get(100)
    assert snap is not None, "accumulator must be populated mid-flight"
    assert snap["running"] is True
    assert snap["answer"] != "", "at least one chunk should have landed"
    t.join()
    assert result["text"] == "a1a2a3"


def test_streaming_step_row_pre_exists_then_transitions(fresh_store):
    """Covers AE4 / R7, R8: with on_step_start wired to Store.add_step,
    a step row exists with ok=NULL during the call, then transitions to
    ok=True with meta.thinking populated — no duplicate row."""
    store, attempt_id = fresh_store
    step_counter = {"i": 0}

    def on_step_start(kind, node, input_text):
        step_counter["i"] += 1
        return store.add_step(attempt_id, step_counter["i"], kind, node,
                              None, input_text, "", {}, 0)

    def on_step(step, step_id=None):
        store.update_step(step_id, ok=step.ok, output_text=step.output_text,
                          meta=step.meta, duration_ms=step.duration_ms)

    model = DummyModel(stream_script={
        "q": [("think1 think2", "answer part 1"), ("", " answer part 2")]},
        chunk_delay=0.1)
    ctx = Context(model=model, on_step=on_step, on_step_start=on_step_start)

    mid_flight_step_id = []

    def worker():
        mid_flight_step_id.append(
            ctx.llm("q"))  # returns text, not step_id; we check via DB

    t = threading.Thread(target=worker)
    t.start()
    time.sleep(0.05)  # let the call start
    rows = store.attempt_steps(attempt_id)
    assert len(rows) == 1, "pre-inserted row must exist during the call"
    assert rows[0]["ok"] is None, "pre-inserted row must have ok=NULL"
    t.join()

    rows = store.attempt_steps(attempt_id)
    assert len(rows) == 1, "no duplicate row after completion"
    assert rows[0]["ok"] == 1
    import json
    meta = json.loads(rows[0]["meta"])
    assert "thinking" in meta, "meta.thinking must be populated"
    assert meta["thinking"] == "think1 think2"
    assert rows[0]["output_text"] == "answer part 1 answer part 2"


def test_streaming_mid_stream_failure_persists_partial(fresh_store):
    """Covers AE6 / R8, R13: when chat_stream raises mid-stream, the step
    is marked ok=False with meta.partial=true and the partial thinking is
    preserved."""
    store, attempt_id = fresh_store
    step_counter = {"i": 0}

    def on_step_start(kind, node, input_text):
        step_counter["i"] += 1
        return store.add_step(attempt_id, step_counter["i"], kind, node,
                              None, input_text, "", {}, 0)

    def on_step(step, step_id=None):
        store.update_step(step_id, ok=step.ok, output_text=step.output_text,
                          meta=step.meta, duration_ms=step.duration_ms)

    ctx = Context(model=MidStreamFailureModel(),
                  on_step=on_step, on_step_start=on_step_start)

    with pytest.raises(LLMError):
        ctx.llm("q")

    rows = store.attempt_steps(attempt_id)
    assert len(rows) == 1
    assert rows[0]["ok"] == 0
    import json
    meta = json.loads(rows[0]["meta"])
    assert meta.get("partial") is True
    assert "thinking" in meta
    assert meta["thinking"] == "thinking before crash more thinking"


def test_streaming_unwired_on_step_start_returns_none():
    """When on_step_start is None (the framework-tests default), open_step
    returns None, no accumulator entry is created, but the streaming code
    path still runs to completion and returns the full text."""
    recorded = []
    ctx = Context(model=DummyModel(stream_script={
        "q": [("thinking here", "answer text")]}),
                  on_step=recorded.append)
    sid = ctx.open_step("llm", "LLM[test]", "q")
    assert sid is None
    text = ctx.llm("q")
    assert text == "answer text"
    assert len(recorded) == 1
    # StepRecord.meta must carry the thinking even without an accumulator
    assert recorded[0].meta.get("thinking") == "thinking here"


def test_sync_fallback_when_no_chat_stream():
    """A model without chat_stream follows the pre-existing sync path —
    no accumulator registration, no pre-inserted row, normal StepRecord."""
    recorded = []
    starts = []
    ctx = Context(model=NonStreamingModel(),
                  on_step=recorded.append,
                  on_step_start=lambda k, n, i: starts.append((k, n)) or None)
    text = ctx.llm("q")
    assert text == "sync answer"
    assert len(recorded) == 1
    assert recorded[0].output_text == "sync answer"
    assert "thinking" not in recorded[0].meta  # no thinking on sync path
    assert len(starts) == 0, "on_step_start must NOT fire on the sync path"


def test_call_sites_receive_single_str():
    """Regression: LLMHandle.__call__ still returns a single str, so
    LLMRun / LLMConversation / ExtractCode / ExtractJSON / _dispatch_tool
    work unchanged."""
    ctx = Context(model=DummyModel(stream_script={
        "q": [("think", "answer")]}))
    result = ctx.llm("q")
    assert isinstance(result, str)
    assert result == "answer"


def test_sync_fallback_no_pre_inserted_row(fresh_store):
    """Covers AE3 / R5: when a non-streaming model is used, no row with
    ok=NULL is pre-inserted — the sync path goes through add_step directly."""
    store, attempt_id = fresh_store
    step_counter = {"i": 0}

    def on_step_start(kind, node, input_text):
        step_counter["i"] += 1
        return store.add_step(attempt_id, step_counter["i"], kind, node,
                              None, input_text, "", {}, 0)

    def on_step(step, step_id=None):
        # If step_id is None (sync path), add_step; else update_step.
        if step_id is None:
            store.add_step(attempt_id, step_counter["i"], step.kind, step.node,
                           step.ok, step.input_text, step.output_text,
                           step.meta, step.duration_ms)
        else:
            store.update_step(step_id, ok=step.ok, output_text=step.output_text,
                              meta=step.meta, duration_ms=step.duration_ms)

    ctx = Context(model=NonStreamingModel(),
                  on_step=on_step, on_step_start=on_step_start)
    ctx.llm("q")

    rows = store.attempt_steps(attempt_id)
    # On the sync path, on_step_start must NOT fire — so on_step is called
    # with step_id=None and inserts a single completed row. The sync path
    # preserves the pre-U4 success semantic (ok=None — informational), which
    # the UI renders as no checkmark; only streaming flips to ok=True.
    assert len(rows) == 1
    assert rows[0]["ok"] is None
    assert rows[0]["output_text"] == "sync answer"
