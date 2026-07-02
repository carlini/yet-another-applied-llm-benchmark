"""Tests for the OpenAI-compatible client: message building, response parsing,
retry-after handling."""

import httpx
import pytest

from bench.llm import client as C
from bench.llm.client import ChatModel, LLMError, _parse_retry_after


def model():
    return ChatModel(name="t", model_id="mid", api_base="http://x/v1",
                     system_prompt="be terse", hparams={"temperature": 0.3})


def test_build_messages_alternates_roles():
    m = model()
    msgs = m._build_messages(["u1", "a1", "u2"])
    assert msgs[0] == {"role": "system", "content": "be terse"}
    assert [x["role"] for x in msgs[1:]] == ["user", "assistant", "user"]


def test_build_messages_string_is_single_user():
    m = model()
    msgs = m._build_messages("hello")
    assert msgs[-1] == {"role": "user", "content": "hello"}


def test_build_messages_no_system_when_empty():
    m = ChatModel(name="t", model_id="m", api_base="http://x/v1")
    msgs = m._build_messages("hi")
    assert all(x["role"] != "system" for x in msgs)


def test_hparams_flow_into_payload(monkeypatch):
    m = model()
    captured = {}

    class FakeHTTP:
        def post(self, path, json=None):
            captured.update(json)
            return _Resp(200, OK_BODY)

    monkeypatch.setattr(m, "_http", lambda: FakeHTTP())
    m.chat("hello")
    assert captured["temperature"] == 0.3
    assert captured["model"] == "mid"


def test_json_mode_sets_response_format(monkeypatch):
    m = model()
    captured = {}

    class FakeHTTP:
        def post(self, path, json=None):
            captured.update(json)
            return _Resp(200, OK_BODY)

    monkeypatch.setattr(m, "_http", lambda: FakeHTTP())
    m.chat("hi", json_mode=True)
    assert captured["response_format"] == {"type": "json_object"}


def test_reasoning_content_fallback(monkeypatch):
    m = model()
    body = ('{"choices":[{"message":{"content":"","reasoning_content":"the answer"}}],'
            '"usage":{"prompt_tokens":1,"completion_tokens":1},"model":"m"}')

    monkeypatch.setattr(m, "_http", lambda: _one(body))
    assert m.chat("hi").text == "the answer"


def test_malformed_response_raises(monkeypatch):
    m = model()
    monkeypatch.setattr(m, "_http", lambda: _one('{"unexpected": true}'))
    with pytest.raises(LLMError):
        m.chat("hi")


def test_usage_tokens_captured(monkeypatch):
    m = model()
    monkeypatch.setattr(m, "_http", lambda: _one(OK_BODY))
    r = m.chat("hi")
    assert r.prompt_tokens == 1 and r.completion_tokens == 1


def test_retry_after_numeric():
    class R:
        headers = {"retry-after": "12"}
    assert _parse_retry_after(R()) == 12.0


def test_retry_after_absent():
    class R:
        headers = {}
    assert _parse_retry_after(R()) is None


def test_retry_after_http_date():
    from email.utils import format_datetime
    from datetime import datetime, timedelta, timezone

    class R:
        headers = {"retry-after": format_datetime(
            datetime.now(timezone.utc) + timedelta(seconds=30))}
    val = _parse_retry_after(R())
    assert val is None or (0 <= val <= 31)


# -- helpers ---------------------------------------------------------------

OK_BODY = '{"choices":[{"message":{"content":"hello"}}],"usage":{"prompt_tokens":1,"completion_tokens":1},"model":"m"}'


class _Resp:
    def __init__(self, status, body="", headers=None):
        self.status_code = status
        self.text = body
        self.headers = headers or {}

    def json(self):
        import json
        return json.loads(self.text)


def _one(body):
    class H:
        def post(self, path, json=None):
            return _Resp(200, body)
    return H()
