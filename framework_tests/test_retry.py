"""Exponential backoff on 429 / transient errors."""

import httpx
import pytest
import threading

from bench.llm import client as C
from bench.llm.client import ChatModel, LLMError, LLMAborted, _backoff_delay


def test_backoff_grows_and_caps():
    delays = [_backoff_delay(n) for n in range(10)]
    # each is within [0, min(base*2^n, cap)] (full jitter)
    for n, d in enumerate(delays):
        assert 0 <= d <= min(C.RETRY_BASE * (2 ** n), C.RETRY_CAP) + 0.001
    assert max(delays) <= C.RETRY_CAP + 1.001


def test_backoff_respects_retry_after():
    d = _backoff_delay(0, retry_after=7.0)
    assert 7.0 <= d <= 8.5


class _Resp:
    def __init__(self, status, body="", headers=None):
        self.status_code = status
        self.text = body
        self.headers = headers or {}

    def json(self):
        import json
        return json.loads(self.text)


def _model(monkeypatch, script):
    """script: list of _Resp or Exception, consumed per call."""
    m = ChatModel(name="t", model_id="t", api_base="http://x/v1")
    calls = {"n": 0}

    class FakeHTTP:
        def post(self, path, json=None):
            i = calls["n"]; calls["n"] += 1
            item = script[min(i, len(script) - 1)]
            if isinstance(item, Exception):
                raise item
            return item

    monkeypatch.setattr(m, "_http", lambda: FakeHTTP())
    monkeypatch.setattr(C.time, "sleep", lambda s: None)  # don't actually wait
    return m, calls


def _make_model(monkeypatch, script):
    """Like _model but returns only the ChatModel instance (no call counter)."""
    m = ChatModel(name="t", model_id="t", api_base="http://x/v1")

    i = [0]
    class FakeHTTP:
        def post(self, path, json=None):
            i[0] += 1
            item = script[min(i[0] - 1, len(script) - 1)]
            if isinstance(item, Exception):
                raise item
            return item

    monkeypatch.setattr(m, "_http", lambda: FakeHTTP())
    return m


OK_BODY = '{"choices":[{"message":{"content":"hello"}}],"usage":{"prompt_tokens":1,"completion_tokens":1},"model":"t"}'


def test_retries_429_then_succeeds(monkeypatch):
    m, calls = _model(monkeypatch, [_Resp(429, "busy"), _Resp(429, "busy"), _Resp(200, OK_BODY)])
    r = m.chat("hi")
    assert r.text == "hello"
    assert calls["n"] == 3


def test_gives_up_after_max_retries(monkeypatch):
    m, calls = _model(monkeypatch, [_Resp(429, "busy")])
    with pytest.raises(LLMError):
        m.chat("hi")
    assert calls["n"] == C.MAX_RETRIES + 1


def test_retries_connection_error(monkeypatch):
    m, calls = _model(monkeypatch, [httpx.ConnectError("reset"), _Resp(200, OK_BODY)])
    assert m.chat("hi").text == "hello"
    assert calls["n"] == 2


def test_non_retryable_4xx_raises_immediately(monkeypatch):
    m, calls = _model(monkeypatch, [_Resp(400, "bad request")])
    with pytest.raises(LLMError):
        m.chat("hi")
    assert calls["n"] == 1


def test_abort_during_backoff(monkeypatch):
    """When abort_event fires, chat() raises LLMAborted instead of exhausting retries."""
    event = threading.Event()
    m = _make_model(monkeypatch, [_Resp(429, "busy")])
    # Fire the abort event after a short delay — while chat() is in backoff.
    def fire_abort():
        threading.Event().wait(0.05)
        event.set()
    threading.Thread(target=fire_abort, daemon=True).start()
    with pytest.raises(LLMAborted):
        m.chat("hi", abort_event=event)


def test_no_abort_event_unchanged(monkeypatch):
    """Without abort_event, retry behavior is bit-identical to before."""
    m, calls = _model(monkeypatch, [_Resp(429, "busy")])
    with pytest.raises(LLMError):
        m.chat("hi")  # no abort_event arg
    assert calls["n"] == C.MAX_RETRIES + 1


def test_abort_before_call(monkeypatch):
    """Pre-set abort_event raises LLMAborted without issuing HTTP call."""
    event = threading.Event()
    event.set()
    m = _make_model(monkeypatch, [_Resp(200, OK_BODY)])
    with pytest.raises(LLMAborted):
        m.chat("hi", abort_event=event)
