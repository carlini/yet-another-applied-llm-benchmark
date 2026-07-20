"""Dummy model for framework tests and dry runs — no GPU, no network.

By default it answers with a plausible-looking canned response. A `script`
mapping lets tests pin exact answers: keys are substrings matched against the
prompt, values are the responses. A `stream_script` mapping does the same
for chat_stream: values are lists of (reasoning_content, content) tuples
emitted as LLMStreamChunk deltas.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Iterator

from .client import LLMResult, LLMStreamChunk


@dataclass
class DummyModel:
    name: str = "dummy"
    script: dict | None = None
    stream_script: dict | None = None
    delay: float = 0.0
    chunk_delay: float = 0.0
    calls: list = field(default_factory=list)
    model_id: str = "dummy"
    hparams: dict = field(default_factory=dict)

    def chat(self, conversation, json_mode: bool = False, image=None,
             max_tokens: int | None = None,
             abort_event: "threading.Event | None" = None) -> LLMResult:
        prompt = conversation if isinstance(conversation, str) else str(conversation[-1])
        self.calls.append(prompt)
        if self.delay:
            time.sleep(self.delay)
        text = None
        if self.script:
            for key, value in self.script.items():
                if key in prompt:
                    text = value
                    break
        if text is None:
            if json_mode:
                text = "{}"
            else:
                text = ("I can't actually solve this — I'm the dummy model used "
                        "for framework testing.\n\n```python\nprint('dummy output')\n```")
        return LLMResult(text=text, prompt_tokens=len(prompt) // 4,
                         completion_tokens=len(text) // 4, duration_ms=1,
                         model="dummy")

    def chat_stream(self, conversation, json_mode: bool = False, image=None,
                    max_tokens: int | None = None,
                    abort_event: "threading.Event | None" = None
                    ) -> Iterator[LLMStreamChunk]:
        """Streaming variant of chat. Emits scripted chunks via stream_script
        when matched, otherwise falls back to the canned/script response as a
        single content chunk. Abides by abort_event between chunks.

        Token usage is emitted on the final chunk (prompt_tokens based on the
        last-message length, completion_tokens based on the assembled answer
        length) so downstream accounting in LLMHandle matches the sync path.
        """
        prompt = conversation if isinstance(conversation, str) else str(conversation[-1])
        self.calls.append(prompt)
        chunks: list[tuple[str, str]] | None = None
        if self.stream_script:
            for key, value in self.stream_script.items():
                if key in prompt:
                    chunks = list(value)
                    break
        if chunks is None:
            text = None
            if self.script:
                for key, value in self.script.items():
                    if key in prompt:
                        text = value
                        break
            if text is None:
                if json_mode:
                    text = "{}"
                else:
                    text = ("I can't actually solve this — I'm the dummy model used "
                            "for framework testing.\n\n```python\nprint('dummy output')\n```")
            chunks = [("", text)]
        total_completion = sum(len(cc) for _, cc in chunks)
        prompt_tokens = len(prompt) // 4
        completion_tokens = total_completion // 4
        last_i = len(chunks) - 1
        for i, (rc, cc) in enumerate(chunks):
            if abort_event is not None and abort_event.is_set():
                from .client import LLMAborted
                raise LLMAborted("aborted between dummy chunks")
            if self.chunk_delay:
                time.sleep(self.chunk_delay)
            if i == last_i:
                yield LLMStreamChunk(reasoning_content=rc, content=cc,
                                     prompt_tokens=prompt_tokens,
                                     completion_tokens=completion_tokens)
            else:
                yield LLMStreamChunk(reasoning_content=rc, content=cc)
