"""Dummy model for framework tests and dry runs — no GPU, no network.

By default it answers with a plausible-looking canned response. A `script`
mapping lets tests pin exact answers: keys are substrings matched against the
prompt, values are the responses.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from .client import LLMResult


@dataclass
class DummyModel:
    name: str = "dummy"
    script: dict | None = None
    delay: float = 0.0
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
