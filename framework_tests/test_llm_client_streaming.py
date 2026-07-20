"""Tests for the streaming chat client and DummyModel streaming variant.

Covers R1 (streaming mode), R2 (yields as chunks arrive), R13 (sync path
unchanged), and the mid-stream failure contract (partial output via
LLMError.partial).
"""

import json
import threading
import time

import httpx
import pytest

from bench.llm.client import (
    ChatModel,
    LLMAborted,
    LLMError,
    LLMStreamChunk,
)
from bench.llm.dummy import DummyModel


# -- DummyModel streaming --------------------------------------------------

def test_dummy_chat_stream_field_separation():
    """Happy path: three-chunk script yields three chunks with correct field
    separation. Covers AE2 (DeepSeek-R1-style field-based streaming)."""
    chunks = [("plan...", ""), ("refine...", ""), ("", "the answer")]
    m = DummyModel(stream_script={"q": chunks})
    out = list(m.chat_stream("q"))
    assert len(out) == 3
    assert out[0].reasoning_content == "plan..." and out[0].content == ""
    assert out[1].reasoning_content == "refine..." and out[1].content == ""
    assert out[2].reasoning_content == "" and out[2].content == "the answer"


def test_dummy_chat_stream_chunk_delay():
    """chunk_delay yields chunks over time, not all at once."""
    m = DummyModel(stream_script={"q": [("a", ""), ("b", "")]}, chunk_delay=0.05)
    start = time.time()
    first_chunk_at = None
    for chunk in m.chat_stream("q"):
        if first_chunk_at is None:
            first_chunk_at = time.time() - start
    # First chunk comes after one delay, not zero
    assert first_chunk_at >= 0.04


def test_dummy_chat_stream_falls_back_to_script_text():
    """When stream_script is None but script is set, the scripted text is
    emitted as a single content chunk."""
    m = DummyModel(script={"q": "hello"})
    out = list(m.chat_stream("q"))
    assert len(out) == 1
    assert out[0].content == "hello"
    assert out[0].reasoning_content == ""


def test_dummy_chat_stream_records_call():
    """chat_stream records the prompt in calls just like chat does."""
    m = DummyModel(stream_script={"q": [("", "a")]})
    list(m.chat_stream("q"))
    assert m.calls == ["q"]


# -- ChatModel.chat_stream -------------------------------------------------

def _sse_lines(*chunks):
    """Build SSE-formatted text from a sequence of delta dicts.

    Each chunk is a dict like {"content": "hi"} or
    {"reasoning_content": "thinking"}; the final [DONE] sentinel is
    appended automatically.
    """
    lines = []
    for delta in chunks:
        body = {"choices": [{"delta": delta}]}
        lines.append(f"data: {json.dumps(body)}")
    lines.append("data: [DONE]")
    return "\n\n".join(lines) + "\n\n"


class _FakeStreamResponse:
    """Minimal shape that ChatModel.chat_stream consumes: iter_lines() and
    a context-manager close."""

    def __init__(self, status_code, lines, headers=None, text=""):
        self.status_code = status_code
        self.headers = headers or {}
        self._lines = lines
        self.text = text
        self.closed = False

    def iter_lines(self):
        for line in self._lines:
            yield line

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True
        return False


class _FakeStreamHTTP:
    """Fake transport whose .stream() method returns a queued response.

    Pass a list of responses to simulate retry; the first response is used
    for the first attempt, etc.
    """

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = 0

    def stream(self, method, path, json=None, **kwargs):
        r = self._responses[self.calls]
        self.calls += 1
        return r


def _stream_client_with(monkeypatch, responses):
    """Build a ChatModel whose _http() returns a FakeStreamHTTP."""
    m = ChatModel(name="t", model_id="mid", api_base="http://x/v1")
    fake = _FakeStreamHTTP(responses)
    monkeypatch.setattr(m, "_http", lambda: fake)
    return m, fake


def test_chat_stream_yields_chunks_as_they_arrive(monkeypatch):
    """Covers R2: chunks yield as they arrive, not buffered to the end."""
    sse = _sse_lines(
        {"reasoning_content": "thinking..."},
        {"content": "answer"},
    )
    lines = sse.split("\n\n")
    flat = [ln for ln in lines if ln]

    # Wrap each top-level SSE event so iter_lines yields one entry per event
    # (the real httpx iter_lines yields one line per non-empty line).
    response_lines = []
    for event in flat:
        for sub in event.split("\n"):
            response_lines.append(sub)
        response_lines.append("")

    m, _ = _stream_client_with(monkeypatch, [_FakeStreamResponse(200, response_lines)])
    chunks = list(m.chat_stream("hi"))
    assert len(chunks) == 2
    assert chunks[0].reasoning_content == "thinking..."
    assert chunks[0].content == ""
    assert chunks[1].reasoning_content == ""
    assert chunks[1].content == "answer"


def test_chat_stream_pre_stream_retry(monkeypatch):
    """Covers R1 retry semantics: connection error before any chunk retries
    and succeeds on the second attempt."""
    sse = _sse_lines({"content": "ok"})
    response_lines = [ln for ln in sse.split("\n") if ln != ""]

    first = _FakeStreamResponse(503, [], text="overloaded")
    second = _FakeStreamResponse(200, response_lines)
    m, fake = _stream_client_with(monkeypatch, [first, second])

    # Speed up the retry by patching the backoff sleep to a no-op.
    monkeypatch.setattr("bench.llm.client.time.sleep", lambda *_: None)
    monkeypatch.setattr(
        "bench.llm.client.threading.Event.wait", lambda self, timeout=None: None
    )

    chunks = list(m.chat_stream("hi"))
    assert fake.calls == 2
    assert len(chunks) == 1
    assert chunks[0].content == "ok"


def test_chat_stream_mid_stream_failure_no_retry(monkeypatch):
    """Covers AE6 / KTD3: mid-stream failure does not retry; partial output
    is exposed via LLMError.partial."""
    first = 'data: {"choices":[{"delta":{"reasoning_content":"partial thinking"}}]}'
    second = 'data: {"choices":[{"delta":{"content":"first bit"}}]}'

    class _BoomResponse(_FakeStreamResponse):
        def iter_lines(self):
            yield first
            yield ""
            yield second
            # Connection drops before [DONE] is sent
            raise httpx.ReadError("connection reset mid-stream")

    m, fake = _stream_client_with(monkeypatch, [_BoomResponse(200, [])])
    monkeypatch.setattr("bench.llm.client.time.sleep", lambda *_: None)

    with pytest.raises(LLMError) as ei:
        list(m.chat_stream("hi"))
    # Single attempt — no retry after mid-stream failure
    assert fake.calls == 1
    # Partial output is exposed
    assert "partial thinking" in ei.value.partial
    assert "first bit" in ei.value.partial


def test_chat_stream_abort_between_chunks(monkeypatch):
    """Abort event set between chunks raises LLMAborted."""
    sse = _sse_lines({"content": "a"}, {"content": "b"})
    response_lines = [ln for ln in sse.split("\n") if ln != ""]

    abort = threading.Event()

    class _SlowResponse(_FakeStreamResponse):
        def iter_lines(self):
            yield response_lines[0]
            yield response_lines[1]
            abort.set()  # trip abort before the second chunk
            yield response_lines[2]

    m, _ = _stream_client_with(monkeypatch, [_SlowResponse(200, response_lines)])
    with pytest.raises(LLMAborted):
        list(m.chat_stream("hi", abort_event=abort))


def test_chat_stream_ignores_heartbeat_and_done(monkeypatch):
    """SSE comments (`:` heartbeat) and the `[DONE]` sentinel are skipped."""
    sse_lines = [
        ": heartbeat",
        "",
        'data: {"choices":[{"delta":{"content":"hi"}}]}',
        "",
        "data: [DONE]",
        "",
    ]
    m, _ = _stream_client_with(monkeypatch, [_FakeStreamResponse(200, sse_lines)])
    chunks = list(m.chat_stream("hi"))
    assert len(chunks) == 1
    assert chunks[0].content == "hi"


def test_chat_stream_skips_empty_deltas(monkeypatch):
    """Chunks with no content and no reasoning_content are skipped."""
    sse_lines = [
        'data: {"choices":[{"delta":{}}]}',
        "",
        'data: {"choices":[{"delta":{"content":"x"}}]}',
        "",
        "data: [DONE]",
        "",
    ]
    m, _ = _stream_client_with(monkeypatch, [_FakeStreamResponse(200, sse_lines)])
    chunks = list(m.chat_stream("hi"))
    assert len(chunks) == 1
    assert chunks[0].content == "x"


def test_chat_stream_404_raises_immediately(monkeypatch):
    """Non-retryable status raises without retry."""
    m, fake = _stream_client_with(
        monkeypatch, [_FakeStreamResponse(404, [], text="not found")]
    )
    with pytest.raises(LLMError):
        list(m.chat_stream("hi"))
    assert fake.calls == 1


def test_chat_stream_passes_stream_true(monkeypatch):
    """The POST payload includes stream=true."""
    captured = {}

    class _CaptureHTTP:
        def stream(self, method, path, json=None, **kwargs):
            captured.update(json or {})
            return _FakeStreamResponse(200, ["data: [DONE]", ""])

    m = ChatModel(name="t", model_id="mid", api_base="http://x/v1")
    monkeypatch.setattr(m, "_http", lambda: _CaptureHTTP())
    list(m.chat_stream("hi"))
    assert captured.get("stream") is True


# -- Synchronous fallback --------------------------------------------------

def test_chat_still_works_after_stream_added(monkeypatch):
    """Covers R13: the synchronous chat() path is unchanged on the same
    ChatModel instance."""
    body = ('{"choices":[{"message":{"content":"hello"}}],'
            '"usage":{"prompt_tokens":1,"completion_tokens":1},"model":"m"}')

    class _SyncHTTP:
        def post(self, path, json=None):
            r = httpx.Response(200, text=body)
            return r

    m = ChatModel(name="t", model_id="mid", api_base="http://x/v1")
    monkeypatch.setattr(m, "_http", lambda: _SyncHTTP())
    result = m.chat("hi")
    assert result.text == "hello"


def test_dummy_chat_still_works_after_stream_added():
    """DummyModel.chat() unchanged on the same instance."""
    m = DummyModel(stream_script={"q": [("", "streamed")]}, script={"q2": "sync"})
    assert m.chat("q2") is not None
    list(m.chat_stream("q"))
    # chat() still works after a stream call
    assert m.chat("q2").text == "sync"
