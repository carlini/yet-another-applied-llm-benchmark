"""Tests for GET /api/steps/{step_id}/streaming.

Covers R9, R12 / AE4, AE6 — the REST polling endpoint that the UI uses
to display live inline LLM thinking. Plus end-to-end integration tests
that thread a real streaming LLMHandle call through Context → accumulator
→ REST endpoint, observed from a second thread mid-flight (the exact
scenario the browser encounters).
"""

import json
import re
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from bench.core.context import Context
from bench.core.streaming import StreamingAccumulator
from bench.llm.dummy import DummyModel
from bench.web.app import create_app


@pytest.fixture
def app_and_store(tmp_path, monkeypatch):
    """Build a real create_app() with a tmp DB and isolated accumulator.

    The module-level ACCUMULATOR is patched per-test so concurrent tests
    don't see each other's entries."""
    db_path = tmp_path / "test.db"
    app = create_app(config_path=None, base_dir=str(tmp_path))
    store = app.state.store

    # Patch the module-level accumulator in the web module's import scope.
    # The route reads ACCUMULATOR at request time, so monkeypatching the
    # attribute on bench.core.streaming works because the web route looks
    # it up via the streaming module each call.
    import bench.core.streaming as streaming_mod
    acc = StreamingAccumulator()
    monkeypatch.setattr(streaming_mod, "ACCUMULATOR", acc)

    # Seed a run + attempt so we can attach steps.
    run_id = store.create_run(name="t", model="m", eval_model=None,
                               attempts=1, concurrency=1, config={},
                               tasks=["taskA"])
    attempt_id = store._conn().execute(
        "SELECT id FROM attempts").fetchone()["id"]
    return app, store, acc, attempt_id


def _client(app):
    return TestClient(app)


# -- live accumulator -----------------------------------------------------

def test_streaming_endpoint_live_running(app_and_store):
    """A registered accumulator entry returns running:true with current text."""
    app, store, acc, attempt_id = app_and_store
    step_id = store.add_step(attempt_id, 1, "llm", "LLM[test]", None,
                              "input", "", {}, 0)
    acc.register(step_id)
    acc.append(step_id, "thinking", "thinking so far")
    acc.append(step_id, "answer", "answer so far")

    r = _client(app).get(f"/api/steps/{step_id}/streaming")
    assert r.status_code == 200
    body = r.json()
    assert body["step_id"] == step_id
    assert body["running"] is True
    assert body["done"] is False
    assert body["thinking"] == "thinking so far"
    assert body["answer"] == "answer so far"


def test_streaming_endpoint_finalized(app_and_store):
    """After finalize, the snapshot reports running:false / done:true."""
    app, store, acc, attempt_id = app_and_store
    step_id = store.add_step(attempt_id, 1, "llm", "LLM[test]", None,
                              "input", "", {}, 0)
    acc.register(step_id)
    acc.append(step_id, "thinking", "complete reasoning")
    acc.append(step_id, "answer", "complete answer")
    acc.finalize(step_id)

    r = _client(app).get(f"/api/steps/{step_id}/streaming")
    body = r.json()
    assert body["running"] is False
    assert body["done"] is True
    assert body["thinking"] == "complete reasoning"
    assert body["answer"] == "complete answer"


def test_streaming_endpoint_released_falls_back_to_row(app_and_store):
    """After release (or process restart — same effect), the accumulator
    has nothing; the endpoint falls back to the SQLite row's meta.thinking
    and output_text."""
    app, store, acc, attempt_id = app_and_store
    step_id = store.add_step(
        attempt_id, 1, "llm", "LLM[test]", 1, "input", "final answer",
        {"thinking": "persisted reasoning"}, 0)
    # No accumulator registration — simulate post-release / post-restart.

    r = _client(app).get(f"/api/steps/{step_id}/streaming")
    body = r.json()
    assert body["running"] is False
    assert body["done"] is True
    assert body["ok"] is True
    assert body["thinking"] == "persisted reasoning"
    assert body["answer"] == "final answer"


def test_streaming_endpoint_failed_step_carries_partial(app_and_store):
    """A failed step row returns ok:false with its persisted partial
    thinking."""
    app, store, acc, attempt_id = app_and_store
    step_id = store.add_step(
        attempt_id, 1, "llm", "LLM[test]", 0, "input", "partial answer",
        {"thinking": "partial reasoning", "partial": True,
         "error": "LLMError: boom"}, 0)

    r = _client(app).get(f"/api/steps/{step_id}/streaming")
    body = r.json()
    assert body["done"] is True
    assert body["ok"] is False
    assert body["thinking"] == "partial reasoning"
    assert body["answer"] == "partial answer"
    assert body.get("error") == "LLMError: boom"


def test_streaming_endpoint_unknown_step_404(app_and_store):
    """Unknown step id → 404."""
    app, store, acc, attempt_id = app_and_store
    r = _client(app).get("/api/steps/999999/streaming")
    assert r.status_code == 404


def test_streaming_endpoint_null_ok_row(app_and_store):
    """A pre-inserted 'running' step row (ok=NULL) with no accumulator
    entry returns running:false / done:false (we genuinely don't know if
    it's still in-flight from this side — the row alone is ambiguous) but
    the endpoint doesn't crash and surfaces what's persisted."""
    app, store, acc, attempt_id = app_and_store
    step_id = store.add_step(attempt_id, 1, "llm", "LLM[test]", None,
                              "input", "", {}, 0)
    r = _client(app).get(f"/api/steps/{step_id}/streaming")
    assert r.status_code == 200
    body = r.json()
    assert body["running"] is False
    assert body["done"] is False
    assert body["ok"] is None
    assert body["thinking"] == ""
    assert body["answer"] == ""


# -- /api/attempts/{id} contract for UI rendering --------------------------

def test_attempt_endpoint_returns_meta_with_thinking(app_and_store):
    """The UI parses meta (as JSON string) from /api/attempts/{id} and
    conditionally renders a thinking section. Verify the contract:
    meta is a JSON-encoded string with `thinking` and optional `partial`
    fields that the client-side template can parse."""
    app, store, acc, attempt_id = app_and_store
    step_id = store.add_step(
        attempt_id, 1, "llm", "LLM[test]", 1, "input", "answer",
        {"thinking": "the reasoning", "prompt_tokens": 10,
         "completion_tokens": 5, "model": "dummy"}, 0)

    r = _client(app).get(f"/api/attempts/{attempt_id}")
    assert r.status_code == 200
    body = r.json()
    matching = [s for s in body["steps"] if s["id"] == step_id]
    assert len(matching) == 1
    step = matching[0]
    assert step["kind"] == "llm"
    assert step["ok"] == 1
    meta = json.loads(step["meta"])  # meta is a JSON string the UI parses
    assert meta["thinking"] == "the reasoning"
    assert meta["prompt_tokens"] == 10


def test_attempt_endpoint_partial_flag_visible(app_and_store):
    """A mid-stream-failure step exposes meta.partial via the attempt
    endpoint so the UI can render the 'partial' badge."""
    app, store, acc, attempt_id = app_and_store
    step_id = store.add_step(
        attempt_id, 1, "llm", "LLM[test]", 0, "input", "partial answer",
        {"thinking": "partial reasoning", "partial": True,
         "error": "LLMError: boom"}, 0)
    r = _client(app).get(f"/api/attempts/{attempt_id}")
    step = next(s for s in r.json()["steps"] if s["id"] == step_id)
    meta = json.loads(step["meta"])
    assert meta["partial"] is True
    assert step["ok"] == 0


# -- static SPA smoke ------------------------------------------------------

def test_index_html_serves_and_contains_streaming_hooks():
    """The SPA must serve and contain the function names the UI relies on
    for live thinking display. Catches accidental removal/rename during
    refactors that the JSON-contract tests would not see."""
    app = create_app(config_path=None)
    r = TestClient(app).get("/")
    assert r.status_code == 200
    body = r.text
    # JS hooks — these are the wiring between the JSON contract and the DOM.
    assert "pollStepStreaming" in body, "pollStepStreaming must be defined"
    assert "toggleFollowTail" in body, "toggleFollowTail must be defined"
    assert "/api/steps/" in body, "endpoint URL pattern must appear"
    # CSS classes the UI conditional-renders on.
    assert "thinking-section" in body
    assert "follow-toggle" in body
    assert "partial-badge" in body
    # Balanced-brace sanity on inline <script> — cheap syntax check.
    assert body.count("{") == body.count("}"), "unbalanced braces in page"
    assert body.count("(") == body.count(")"), "unbalanced parens in page"


# -- end-to-end integration (U3 + U4 + U5) ---------------------------------

def test_e2e_streaming_visible_via_rest_mid_flight(app_and_store):
    """The whole point: while a streaming LLM call is in flight, the REST
    endpoint serves live thinking + answer text the UI can render.

    Threads the real path: Context → LLMHandle → StreamingAccumulator →
    `/api/steps/{step_id}/streaming`. The slow DummyModel keeps the call
    in flight long enough for the main thread to observe it.
    """
    app, store, acc, attempt_id = app_and_store
    step_counter = {"i": 0}

    def on_step_start(kind, node, input_text):
        step_counter["i"] += 1
        return store.add_step(attempt_id, step_counter["i"], kind, node,
                              None, input_text, "", {}, 0)

    def on_step(step, step_id=None):
        store.update_step(step_id, ok=step.ok, output_text=step.output_text,
                          meta=step.meta, duration_ms=step.duration_ms)

    model = DummyModel(stream_script={
        "q": [("thinking chunk A ", "answer chunk A "),
              ("thinking chunk B ", "answer chunk B "),
              ("thinking chunk C", "answer chunk C")]},
        chunk_delay=0.15)
    ctx = Context(model=model, on_step=on_step, on_step_start=on_step_start)

    mid_flight = {}

    def worker():
        try:
            mid_flight["text"] = ctx.llm("q")
        except Exception as e:
            mid_flight["error"] = e

    t = threading.Thread(target=worker)
    t.start()
    time.sleep(0.20)  # midway through the 3-chunk, 0.45s stream

    # Query the endpoint from the main thread — same process, so the
    # module-level ACCUMULATOR has the live entry.
    step_id = step_counter["i"] > 0 and store._conn().execute(
        "SELECT id FROM steps WHERE attempt_id=? ORDER BY id DESC LIMIT 1",
        (attempt_id,)).fetchone()["id"]
    assert step_id is not None, "pre-inserted step row must exist mid-flight"

    r = _client(app).get(f"/api/steps/{step_id}/streaming")
    assert r.status_code == 200
    body = r.json()
    assert body["running"] is True
    assert body["done"] is False
    assert body["thinking"].startswith("thinking chunk"), \
        f"expected live thinking text, got: {body['thinking']!r}"
    assert body["answer"].startswith("answer chunk"), \
        f"expected live answer text, got: {body['answer']!r}"

    t.join(timeout=5)
    assert "text" in mid_flight, f"worker failed: {mid_flight.get('error')}"
    assert mid_flight["text"] == "answer chunk A answer chunk B answer chunk C"

    # After completion, the accumulator entry is released; the endpoint
    # must now serve the persisted row with done:true.
    r = _client(app).get(f"/api/steps/{step_id}/streaming")
    body = r.json()
    assert body["done"] is True
    assert body["running"] is False
    assert body["ok"] is True
    assert body["thinking"] == "thinking chunk A thinking chunk B thinking chunk C"
    assert body["answer"] == "answer chunk A answer chunk B answer chunk C"


def test_e2e_streaming_persists_on_mid_stream_failure(app_and_store):
    """Full-stack version of test_streaming_mid_stream_failure_persists_partial
    that also verifies the REST endpoint surfaces the partial state after
    the call raises."""
    from bench.llm.client import LLMError

    class BoomMidStream:
        name = "boom"
        model_id = "boom"
        hparams = {}

        def chat_stream(self, conversation, json_mode=False, image=None,
                        max_tokens=None, abort_event=None):
            yield __import__("bench.llm.client", fromlist=["LLMStreamChunk"]).LLMStreamChunk(
                reasoning_content="r1", content="a1")
            yield __import__("bench.llm.client", fromlist=["LLMStreamChunk"]).LLMStreamChunk(
                reasoning_content="r2", content="a2")
            raise LLMError("boom mid-stream", partial="a1a2")

    app, store, acc, attempt_id = app_and_store
    step_counter = {"i": 0}

    def on_step_start(kind, node, input_text):
        step_counter["i"] += 1
        return store.add_step(attempt_id, step_counter["i"], kind, node,
                              None, input_text, "", {}, 0)

    def on_step(step, step_id=None):
        store.update_step(step_id, ok=step.ok, output_text=step.output_text,
                          meta=step.meta, duration_ms=step.duration_ms)

    ctx = Context(model=BoomMidStream(), on_step=on_step,
                  on_step_start=on_step_start)
    with pytest.raises(LLMError):
        ctx.llm("q")

    step_id = store._conn().execute(
        "SELECT id FROM steps WHERE attempt_id=? ORDER BY id DESC LIMIT 1",
        (attempt_id,)).fetchone()["id"]
    r = _client(app).get(f"/api/steps/{step_id}/streaming")
    body = r.json()
    assert body["done"] is True
    assert body["ok"] is False
    assert body["thinking"] == "r1r2"
    assert body["answer"] == "a1a2"
    # Error message must be surfaced for the UI to display.
    assert "boom" in (body.get("error") or "")
