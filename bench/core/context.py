"""Per-attempt execution context passed through the node pipeline.

Nodes are immutable configuration; all mutable state (LLM handles, the
container, conversation history, step recording) lives here. This is what
makes concurrent attempts of the same task safe.
"""

from __future__ import annotations

import inspect
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

from .extract import ThinkingClassifier, strip_thinking
from .sandbox import Sandbox
from . import streaming as streaming_mod

PYTHON_ENV = "python3"

# Which-model selectors used by LLMRun(llm=...)
LLM = "llm"
EVAL_LLM = "eval_llm"
VISION_EVAL_LLM = "vision_eval_llm"


class AttemptAborted(Exception):
    """Raised inside a pipeline when the orchestrator force-stops a run."""


@dataclass
class StepRecord:
    kind: str            # llm | extract | run | eval | setup | logic | job
    node: str
    input_text: str
    output_text: str
    ok: Optional[bool] = None
    meta: dict = field(default_factory=dict)
    duration_ms: int = 0


class LLMHandle:
    """Callable wrapper around a ChatModel that records every call as a step
    and accumulates token usage."""

    def __init__(self, model, ctx: "Context", role: str):
        self.model = model
        self.ctx = ctx
        self.role = role

    @property
    def name(self):
        return getattr(self.model, "name", "unknown")

    def __call__(self, conversation, json=False, add_image=None, max_tokens=None) -> str:
        self.ctx.check_abort()
        start = time.time()
        node = f"LLM[{self.role}]"
        input_text = _conv_text(conversation)

        has_stream = callable(getattr(self.model, "chat_stream", None))
        if not has_stream:
            return self._call_sync(conversation, json, add_image,
                                   max_tokens, input_text, node, start)

        # -- streaming path --------------------------------------------------
        # Pre-insert a running row (ok=NULL) and register on the accumulator
        # so the polling endpoint can serve live thinking. step_id is None
        # when no on_step_start is wired (e.g. in framework_tests); the
        # streaming code still runs, thinking just isn't observable live.
        step_id = self.ctx.open_step("llm", node, input_text)
        acc = getattr(self.ctx, "_accumulator", None) or streaming_mod.ACCUMULATOR
        classifier = ThinkingClassifier()
        if step_id is not None:
            acc.register(step_id)

        reasoning_parts: list[str] = []
        answer_parts: list[str] = []
        prompt_tokens = 0
        completion_tokens = 0

        def _drain(kind, text):
            if not text:
                return
            if kind == "thinking":
                reasoning_parts.append(text)
                if step_id is not None:
                    acc.append(step_id, "thinking", text)
            else:
                answer_parts.append(text)
                if step_id is not None:
                    acc.append(step_id, "answer", text)

        try:
            for chunk in self.model.chat_stream(
                    conversation, json_mode=json, image=add_image,
                    max_tokens=max_tokens,
                    abort_event=self.ctx.abort_event):
                if chunk.prompt_tokens:
                    prompt_tokens = chunk.prompt_tokens
                if chunk.completion_tokens:
                    completion_tokens = chunk.completion_tokens
                for kind, text in classifier.feed(chunk):
                    _drain(kind, text)
            for kind, text in classifier.finalize():
                _drain(kind, text)
        except Exception as e:
            thinking = "".join(reasoning_parts)
            partial_attr = getattr(e, "partial", None)
            output_text = (partial_attr if partial_attr is not None
                           else "".join(answer_parts)) or f"ERROR: {e}"
            self.ctx.record(StepRecord(
                kind="llm", node=node, input_text=input_text,
                output_text=output_text, ok=False,
                meta={"thinking": thinking, "partial": True,
                      "error": f"{type(e).__name__}: {e}",
                      "prompt_tokens": prompt_tokens,
                      "completion_tokens": completion_tokens},
                duration_ms=int((time.time() - start) * 1000),
            ), step_id=step_id)
            if step_id is not None:
                acc.release(step_id)
            raise

        text = "".join(answer_parts)
        thinking = "".join(reasoning_parts)
        if step_id is not None:
            acc.release(step_id)
        self.ctx.add_usage(prompt_tokens, completion_tokens)
        self.ctx.record(StepRecord(
            kind="llm", node=node, input_text=input_text,
            output_text=text, ok=True,
            meta={"prompt_tokens": prompt_tokens,
                  "completion_tokens": completion_tokens,
                  "model": getattr(self.model, "model_id", "unknown"),
                  "thinking": thinking},
            duration_ms=int((time.time() - start) * 1000),
        ), step_id=step_id)
        return text

    def _call_sync(self, conversation, json, add_image, max_tokens,
                   input_text, node, start) -> str:
        """Pre-existing synchronous path — used when the model has no
        chat_stream method. Preserves the exact pre-U4 behavior."""
        try:
            result = self.model.chat(conversation, json_mode=json,
                                     image=add_image, max_tokens=max_tokens,
                                     abort_event=self.ctx.abort_event)
        except Exception as e:
            self.ctx.record(StepRecord(
                kind="llm", node=node, input_text=input_text,
                output_text=f"ERROR: {e}", ok=False,
                duration_ms=int((time.time() - start) * 1000),
            ))
            raise
        self.ctx.add_usage(result.prompt_tokens, result.completion_tokens)
        self.ctx.record(StepRecord(
            kind="llm", node=node, input_text=input_text,
            output_text=result.text,
            meta={"prompt_tokens": result.prompt_tokens,
                  "completion_tokens": result.completion_tokens,
                  "model": result.model},
            duration_ms=result.duration_ms,
        ))
        return result.text


def _conv_text(conversation) -> str:
    if isinstance(conversation, str):
        return conversation
    parts = []
    for i, msg in enumerate(conversation):
        role = "USER" if i % 2 == 0 else "ASSISTANT"
        parts.append(f"[{role}]\n{msg}")
    return "\n\n".join(parts)


class Conversation:
    """Multi-turn conversation state with the model under test."""

    def __init__(self, llm: LLMHandle, preamble: str = ""):
        self.llm = llm
        self.history: list[str] = []
        self.preamble = preamble

    def __call__(self, msg: str) -> str:
        if not self.history:
            msg = self.preamble + msg
        self.history.append(msg)
        out = self.llm(list(self.history))
        self.history.append(out)
        return out


class Context:
    def __init__(self, model, eval_model=None, vision_model=None,
                 sandbox: Optional[Sandbox] = None,
                 on_step: Optional[Callable[[StepRecord], None]] = None,
                 abort_event: Optional[threading.Event] = None,
                 strip_think: bool = True,
                 on_step_start: Optional[Callable[..., Optional[int]]] = None):
        self.llm = LLMHandle(model, self, "test")
        self.eval_llm = LLMHandle(eval_model, self, "eval") if eval_model else self.llm
        self.vision_eval_llm = (LLMHandle(vision_model, self, "vision")
                                if vision_model else None)
        self.conv = Conversation(self.llm)
        self.sandbox = sandbox
        self.on_step = on_step
        self.on_step_start = on_step_start
        self._on_step_accepts_step_id = self._callback_accepts_kwarg(
            on_step, "step_id")
        self.abort_event = abort_event
        self.strip_think_default = strip_think
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self._step_idx = 0

    @staticmethod
    def _callback_accepts_kwarg(cb: Optional[Callable], name: str) -> bool:
        """True if cb declares `name` as a parameter (positional or keyword)
        or accepts **kwargs. False for None or callbacks that don't.
        Used to keep legacy 1-arg on_step callbacks (e.g. list.append)
        working alongside the new step_id-aware seam."""
        if cb is None:
            return False
        try:
            sig = inspect.signature(cb)
        except (TypeError, ValueError):
            return False  # builtins like list.append — assume legacy
        for p in sig.parameters.values():
            if p.kind == inspect.Parameter.VAR_KEYWORD:
                return True
            if p.name == name:
                return True
        return False

    # -- recording -----------------------------------------------------

    def open_step(self, kind: str, node: str,
                  input_text: str = "") -> Optional[int]:
        """Fire on_step_start before the work runs. Returns the pre-inserted
        step id, or None if no callback is wired. Errors in the callback are
        swallowed — observability must never break the pipeline — and None is
        returned so the call site falls back to the legacy insert-on-record
        path."""
        if self.on_step_start is None:
            return None
        try:
            return self.on_step_start(kind, node, input_text)
        except Exception:
            return None

    def record(self, step: StepRecord, step_id: Optional[int] = None) -> None:
        self._step_idx += 1
        if self.on_step:
            try:
                if self._on_step_accepts_step_id:
                    self.on_step(step, step_id=step_id)
                else:
                    self.on_step(step)
            except Exception:
                pass  # never let observability break the pipeline

    def add_usage(self, prompt_tokens: int, completion_tokens: int) -> None:
        self.prompt_tokens += prompt_tokens
        self.completion_tokens += completion_tokens

    # -- control -------------------------------------------------------

    def check_abort(self) -> None:
        if self.abort_event is not None and self.abort_event.is_set():
            raise AttemptAborted()

    # -- sandbox helpers -----------------------------------------------

    def require_sandbox(self) -> Sandbox:
        if self.sandbox is None:
            raise RuntimeError("This task needs a container sandbox, but none is configured.")
        return self.sandbox

    def clean_response(self, text: str) -> str:
        return strip_thinking(text) if self.strip_think_default else text
