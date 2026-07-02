"""OpenAI-compatible chat client (vLLM, llama.cpp server, OpenAI, OpenRouter...).

Synchronous httpx client — pipeline attempts run in worker threads, so a
sync client keeps node code simple. Retries transient failures with backoff.
"""

from __future__ import annotations

import base64
import io
import logging
import threading
import time
from dataclasses import dataclass, field

import httpx

log = logging.getLogger(__name__)

RETRY_BACKOFF = [5, 10, 20, 40, 60]
DEFAULT_TIMEOUT = 1800  # generous: big local models can be slow at full context


class LLMError(RuntimeError):
    pass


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
             max_tokens: int | None = None) -> LLMResult:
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
        for attempt, backoff in enumerate([0] + RETRY_BACKOFF):
            if backoff:
                time.sleep(backoff)
            start = time.time()
            try:
                r = self._http().post("/chat/completions", json=payload)
            except httpx.HTTPError as e:
                last_err = e
                log.warning("LLM connection error (attempt %d): %s", attempt + 1, e)
                continue
            duration_ms = int((time.time() - start) * 1000)
            if r.status_code in (429, 500, 502, 503, 504):
                last_err = LLMError(f"HTTP {r.status_code}: {r.text[:500]}")
                log.warning("LLM transient error (attempt %d): HTTP %s", attempt + 1, r.status_code)
                continue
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
        raise LLMError(f"LLM request failed after retries: {last_err}")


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
