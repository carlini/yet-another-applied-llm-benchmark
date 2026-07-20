"""Tests for GET /api/steps/{step_id}/streaming.

Covers R9, R12 / AE4, AE6 — the REST polling endpoint that the UI uses
to display live inline LLM thinking.
"""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from bench.core.streaming import StreamingAccumulator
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
