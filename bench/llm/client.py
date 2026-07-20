"""OpenAI-compatible chat client (vLLM, llama.cpp server, OpenAI, OpenRouter...).

Synchronous httpx client — pipeline attempts run in worker threads, so a
sync client keeps node code simple. Retries transient failures with backoff.
"""

from __future__ import annotations

import base64
import io
import logging
import random
import threading
import time
from dataclasses import dataclass, field

import httpx

log = logging.getLogger(__name__)

# Exponential backoff for 429 (overload) and transient 5xx / connection errors.
# Delay for retry n = min(BASE * 2**n, CAP), plus jitter. Honors Retry-After.
RETRY_BASE = 2.0        # seconds
RETRY_CAP = 120.0       # max single sleep
MAX_RETRIES = 8         # total attempts = MAX_RETRIES + 1
DEFAULT_TIMEOUT = 1800  # generous: big local models can be slow at full context

RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}


def _backoff_delay(attempt: int, retry_after: float | None = None) -> float:
    """Full-jitter exponential backoff. `attempt` is 0-based (0 = first retry)."""
    if retry_after is not None and retry_after > 0:
        # respect server hint, but still add a little jitter and cap it
        return min(retry_after, RETRY_CAP) + random.uniform(0, 1.0)
    ceiling = min(RETRY_BASE * (2 ** attempt), RETRY_CAP)
    return random.uniform(0, ceiling)


def _parse_retry_after(response: "httpx.Response") -> float | None:
    val = response.headers.get("retry-after")
    if not val:
        return None
    try:
        return float(val)  # delta-seconds form
    except ValueError:
        try:  # HTTP-date form
            from email.utils import parsedate_to_datetime
            dt = parsedate_to_datetime(val)
            return max(0.0, dt.timestamp() - time.time())
        except Exception:
            return None


class LLMError(RuntimeError):
    pass


class LLMAborted(LLMError):
    """Raised when an abort event fires during backoff."""


@dataclass
class LLMResult:
    text: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    duration_ms: int = 0
    model: str = ""


@dataclass
class ChatModel:
    name: str                       # display name, e.g. "qwen3.6-27b"
    model_id: str                   # the id sent to the API
    api_base: str                   # e.g. http://localhost:8000/v1
    api_key: str = "not-needed"
    hparams: dict = field(default_factory=dict)
    system_prompt: str = ""
    timeout: float = DEFAULT_TIMEOUT
    _client: httpx.Client | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def _http(self) -> httpx.Client:
        with self._lock:
            if self._client is None:
                self._client = httpx.Client(
                    base_url=self.api_base.rstrip("/"),
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    timeout=httpx.Timeout(self.timeout, connect=30),
                )
            return self._client

    # ------------------------------------------------------------------

    def _build_messages(self, conversation, image=None) -> list[dict]:
        """conversation: str, or list alternating [user, assistant, user, ...]."""
        messages: list[dict] = []
        if self.system_prompt:
            messages.append({"role": "system", "content": self.system_prompt})
        if isinstance(conversation, str):
            conversation = [conversation]
        for i, msg in enumerate(conversation):
            role = "user" if i % 2 == 0 else "assistant"
            messages.append({"role": role, "content": msg})
        if image is not None:
            data = _image_to_png_bytes(image)
            b64 = base64.b64encode(data).decode()
            last = messages[-1]
            last["content"] = [
                {"type": "text", "text": last["content"]},
                {"type": "image_url",
                 "image_url": {"url": f"data:image/png;base64,{b64}"}},
            ]
        return messages

    def chat(self, conversation, json_mode: bool = False, image=None,
             max_tokens: int | None = None,
             abort_event: threading.Event | None = None) -> LLMResult:
        payload: dict = {
            "model": self.model_id,
            "messages": self._build_messages(conversation, image=image),
        }
        payload.update(self.hparams or {})
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens

        last_err: Exception | None = None
        for attempt in range(MAX_RETRIES + 1):
            if abort_event is not None and abort_event.is_set():
                raise LLMAborted(f"aborted before attempt {attempt + 1}")
            start = time.time()
            try:
                r = self._http().post("/chat/completions", json=payload)
            except httpx.HTTPError as e:
                # connection reset / read timeout / DNS: retry with backoff
                last_err = e
                if attempt < MAX_RETRIES:
                    delay = _backoff_delay(attempt)
                    log.warning("LLM connection error (try %d/%d), retrying in %.1fs: %s",
                                attempt + 1, MAX_RETRIES + 1, delay, e)
                    if abort_event is not None:
                        abort_event.wait(delay)
                    else:
                        time.sleep(delay)
                    continue
                break
            duration_ms = int((time.time() - start) * 1000)

            if r.status_code in RETRYABLE_STATUS:
                last_err = LLMError(f"HTTP {r.status_code}: {r.text[:500]}")
                if attempt < MAX_RETRIES:
                    retry_after = _parse_retry_after(r)
                    delay = _backoff_delay(attempt, retry_after)
                    label = "overloaded (429)" if r.status_code == 429 else f"HTTP {r.status_code}"
                    log.warning("LLM %s (try %d/%d), backing off %.1fs%s",
                                label, attempt + 1, MAX_RETRIES + 1, delay,
                                f" (Retry-After={retry_after}s)" if retry_after else "")
                    if abort_event is not None:
                        abort_event.wait(delay)
                    else:
                        time.sleep(delay)
                    continue
                break

            if r.status_code != 200:
                raise LLMError(f"HTTP {r.status_code}: {r.text[:2000]}")

            data = r.json()
            try:
                choice = data["choices"][0]
                text = choice["message"].get("content") or ""
                # reasoning-only responses (some vLLM setups put text in reasoning_content)
                if not text.strip():
                    text = choice["message"].get("reasoning_content") or ""
            except (KeyError, IndexError) as e:
                raise LLMError(f"Malformed response: {data}") from e
            usage = data.get("usage") or {}
            return LLMResult(
                text=text,
                prompt_tokens=usage.get("prompt_tokens", 0),
                completion_tokens=usage.get("completion_tokens", 0),
                duration_ms=duration_ms,
                model=data.get("model", self.model_id),
            )
        raise LLMError(f"LLM request failed after {MAX_RETRIES + 1} attempts: {last_err}")


def _image_to_png_bytes(image) -> bytes:
    if isinstance(image, bytes):
        return image
    try:
        from PIL import Image  # optional dependency
        if isinstance(image, Image.Image):
            buf = io.BytesIO()
            image.convert("RGB").save(buf, format="PNG")
            return buf.getvalue()
    except ImportError:
        pass
    raise LLMError(f"Cannot serialize image of type {type(image)}")


def build_model(spec: dict, system_prompt_default: str = "") -> "ChatModel":
    """Build a ChatModel from a config dict (see config.example.yaml)."""
    if spec.get("provider") == "dummy" or spec.get("name") == "dummy":
        from .dummy import DummyModel
        return DummyModel(name=spec.get("name", "dummy"),
                          script=spec.get("script"))
    name = spec["name"]
    return ChatModel(
        name=name,
        model_id=spec.get("model") or name,
        api_base=spec.get("api_base", "http://localhost:8000/v1"),
        api_key=spec.get("api_key", "not-needed"),
        hparams=dict(spec.get("hparams") or {}),
        system_prompt=spec.get("system_prompt", system_prompt_default) or "",
        timeout=float(spec.get("timeout", DEFAULT_TIMEOUT)),
    )
