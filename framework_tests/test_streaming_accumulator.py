"""Tests for the StreamingAccumulator, Store.update_step, and the
Context.open_step / record(step_id=...) seam.

Covers R6 (in-memory accumulator), R7 (drain to meta.thinking on
completion), R8 (process death loses the entry but step row persists).
"""

import threading
import time
from pathlib import Path

import pytest

from bench.core.context import Context, StepRecord
from bench.core.streaming import StreamingAccumulator
from bench.llm.dummy import DummyModel
from bench.store import Store


# -- StreamingAccumulator basics ------------------------------------------

def test_register_append_get():
    acc = StreamingAccumulator()
    acc.register(1)
    acc.append(1, "thinking", "hi")
    snap = acc.get(1)
    assert snap is not None
    assert snap["thinking"] == "hi"
    assert snap["answer"] == ""
    assert snap["running"] is True


def test_append_answer_routes_correctly():
    acc = StreamingAccumulator()
    acc.register(2)
    acc.append(2, "answer", "the answer")
    snap = acc.get(2)
    assert snap["answer"] == "the answer"
    assert snap["thinking"] == ""


def test_get_unknown_returns_none():
    acc = StreamingAccumulator()
    assert acc.get(999) is None


def test_append_unknown_silently_drops():
    """Appending to an unregistered id does not raise."""
    acc = StreamingAccumulator()
    acc.append(999, "thinking", "nope")  # no error
    assert acc.get(999) is None


def test_finalize_marks_not_running():
    acc = StreamingAccumulator()
    acc.register(3)
    acc.append(3, "thinking", "x")
    acc.finalize(3)
    snap = acc.get(3)
    assert snap["running"] is False


def test_register_overwrites_existing():
    acc = StreamingAccumulator()
    acc.register(4)
    acc.append(4, "thinking", "old")
    acc.register(4)  # reset
    snap = acc.get(4)
    assert snap["thinking"] == ""
    assert snap["running"] is True


def test_release_removes_entry():
    acc = StreamingAccumulator()
    acc.register(5)
    acc.release(5)
    assert acc.get(5) is None


# -- Concurrency ----------------------------------------------------------

def test_concurrent_appends_no_corruption():
    """Two threads appending to the same step id must not corrupt state."""
    acc = StreamingAccumulator()
    acc.register(10)

    def worker(text):
        for _ in range(100):
            acc.append(10, "thinking", text)

    t1 = threading.Thread(target=worker, args=("A",))
    t2 = threading.Thread(target=worker, args=("B",))
    t1.start(); t2.start()
    t1.join(); t2.join()
    snap = acc.get(10)
    # 200 total appends of 1-char strings
    assert len(snap["thinking"]) == 200
    assert snap["thinking"].count("A") == 100
    assert snap["thinking"].count("B") == 100


# -- Process death simulation ---------------------------------------------

def test_drop_accumulator_simulates_process_death():
    """Covers R8 / AE6: dropping the accumulator reference (simulating a
    runner crash) returns None on next get. Step row state is independent."""
    acc = StreamingAccumulator()
    acc.register(99)
    acc.append(99, "thinking", "in-flight reasoning")
    del acc  # process death
    acc2 = StreamingAccumulator()
    assert acc2.get(99) is None


# -- Store.update_step -----------------------------------------------------

@pytest.fixture
def fresh_store(tmp_path):
    store = Store(str(tmp_path / "test.db"))
    # Create a run + attempt so we have an attempt_id to attach steps to.
    run_id = store.create_run(name="t", model="m", eval_model=None,
                               attempts=1, concurrency=1, config={},
                               tasks=["taskA"])
    attempt_id = store._conn().execute(
        "SELECT id FROM attempts").fetchone()["id"]
    return store, attempt_id


def test_update_step_persists_meta_thinking(fresh_store):
    """update_step writes meta.thinking; attempt_steps reads it back."""
    store, attempt_id = fresh_store
    step_id = store.add_step(attempt_id, 1, "llm", "LLM[test]", None,
                              "input", "", {}, 0)
    store.update_step(step_id, ok=True, output_text="answer",
                       meta={"thinking": "the thinking", "model": "x"})
    rows = store.attempt_steps(attempt_id)
    assert len(rows) == 1
    assert rows[0]["ok"] == 1
    assert rows[0]["output_text"] == "answer"
    import json
    meta = json.loads(rows[0]["meta"])
    assert meta["thinking"] == "the thinking"
    assert meta["model"] == "x"


def test_update_step_accepts_none_ok(fresh_store):
    """update_step tolerates ok=None for pre-inserted running rows."""
    store, attempt_id = fresh_store
    step_id = store.add_step(attempt_id, 1, "llm", "LLM[test]", None,
                              "input", "", {}, 0)
    store.update_step(step_id, ok=None)
    rows = store.attempt_steps(attempt_id)
    assert rows[0]["ok"] is None


def test_update_step_clips_large_text(fresh_store):
    """update_step clips output_text via _clip just like add_step."""
    store, attempt_id = fresh_store
    step_id = store.add_step(attempt_id, 1, "llm", "LLM[test]", None,
                              "", "", {}, 0)
    huge = "x" * (500 * 1024)
    store.update_step(step_id, output_text=huge)
    rows = store.attempt_steps(attempt_id)
    assert len(rows[0]["output_text"]) < len(huge)


def test_update_step_unknown_id_no_op(fresh_store):
    """Updating a non-existent step id affects zero rows, raises nothing."""
    store, _ = fresh_store
    affected = store.update_step(999999, ok=True)
    assert affected == 0


# -- Context.open_step seam ------------------------------------------------

def test_open_step_returns_none_without_callback():
    """Default Context has no on_step_start; open_step returns None and the
    later record() still inserts via the on_step path."""
    recorded = []
    ctx = Context(model=DummyModel(), on_step=recorded.append)
    sid = ctx.open_step("llm", "LLM[test]", "hello")
    assert sid is None
    # record still works without a step_id
    ctx.record(StepRecord(kind="llm", node="LLM[test]",
                          input_text="hello", output_text="world"))
    assert len(recorded) == 1


def test_open_step_returns_id_when_wired():
    """When on_step_start is wired, open_step returns a step id; later
    record(step_id=...) routes the same id back to on_step."""
    starts = []
    records = []

    def on_step_start(kind, node, input_text):
        starts.append((kind, node, input_text))
        return 42  # the pre-inserted step id

    def on_step(step, step_id=None):
        records.append((step, step_id))

    ctx = Context(model=DummyModel(),
                  on_step=on_step, on_step_start=on_step_start)
    sid = ctx.open_step("llm", "LLM[test]", "hello")
    assert sid == 42
    assert starts == [("llm", "LLM[test]", "hello")]

    ctx.record(StepRecord(kind="llm", node="LLM[test]",
                          input_text="hello", output_text="world"),
               step_id=sid)
    assert len(records) == 1
    assert records[0][1] == 42  # step_id threaded through


def test_legacy_on_step_callback_still_works():
    """Existing on_step callbacks that don't accept step_id (like
    list.append) keep working when record() is called without step_id."""
    recorded = []
    ctx = Context(model=DummyModel(), on_step=recorded.append)
    ctx.record(StepRecord(kind="llm", node="LLM[test]",
                          input_text="", output_text="x"))
    assert len(recorded) == 1


def test_legacy_on_step_callback_with_step_id_no_breakage():
    """When a legacy callback (no step_id param) is used and record() is
    called WITH a step_id, the callback receives just the step — step_id
    is silently dropped (not an error)."""
    recorded = []
    ctx = Context(model=DummyModel(), on_step=recorded.append)
    # Even with step_id passed, the legacy callback only receives the step.
    ctx.record(StepRecord(kind="llm", node="LLM[test]",
                          input_text="", output_text="x"),
               step_id=999)
    assert len(recorded) == 1
    assert recorded[0].output_text == "x"


def test_on_step_start_exception_does_not_break_pipeline():
    """Observability must never break the pipeline — a faulty on_step_start
    returns None and the call site falls back gracefully."""
    def bad_on_step_start(kind, node, input_text):
        raise RuntimeError("boom")

    ctx = Context(model=DummyModel(),
                  on_step=lambda s: None,
                  on_step_start=bad_on_step_start)
    # Should not raise
    sid = ctx.open_step("llm", "LLM[test]", "hello")
    assert sid is None
