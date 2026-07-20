"""Process-wide registry of in-flight streaming LLM calls.

Keyed by step id. Each entry holds the accumulated thinking and answer
text plus a `running` flag. Thread-safe via per-step locks; the global
registry uses its own lock for register/release.

This is the bridge between the runner thread (which appends chunks as
they arrive from the LLM API) and the polling endpoint (which reads
snapshots for the UI). On step completion the runner drains the entry
to meta.thinking via Store.update_step and releases it.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field


@dataclass
class _Entry:
    thinking: str = ""
    answer: str = ""
    running: bool = True
    error: str | None = None
    started_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def reset(self) -> None:
        self.thinking = ""
        self.answer = ""
        self.running = True
        self.error = None
        now = time.time()
        self.started_at = now
        self.updated_at = now

    def append(self, kind: str, text: str) -> None:
        if kind == "thinking":
            self.thinking += text
        elif kind == "answer":
            self.answer += text
        self.updated_at = time.time()

    def snapshot(self) -> dict:
        return {
            "thinking": self.thinking,
            "answer": self.answer,
            "running": self.running,
            "error": self.error,
            "started_at": self.started_at,
            "updated_at": self.updated_at,
        }


class StreamingAccumulator:
    """Process-wide registry of in-flight streaming LLM calls.

    Each step id maps to an _Entry plus a per-step lock. Concurrent appends
    from different threads to the same step are serialized; appends to
    different steps proceed in parallel.

    Process death (runner crash) loses all entries — that is intentional
    per R8. Step rows in SQLite carry whatever the runner last persisted
    via Store.update_step; the accumulator is best-effort live state only.
    """

    def __init__(self):
        self._entries: dict[int, _Entry] = {}
        self._locks: dict[int, threading.Lock] = {}
        self._global = threading.Lock()

    def register(self, step_id: int) -> None:
        """Idempotent: registering an existing id resets its state."""
        with self._global:
            if step_id in self._entries:
                self._entries[step_id].reset()
            else:
                self._entries[step_id] = _Entry()
                self._locks[step_id] = threading.Lock()

    def append(self, step_id: int, kind: str, text: str) -> None:
        """Append a chunk. Silently drops if step_id is not registered."""
        with self._global:
            entry = self._entries.get(step_id)
            lock = self._locks.get(step_id)
        if entry is None or lock is None:
            return
        with lock:
            entry.append(kind, text)

    def get(self, step_id: int) -> dict | None:
        """Return a snapshot dict, or None if step_id is not registered."""
        with self._global:
            entry = self._entries.get(step_id)
            lock = self._locks.get(step_id)
        if entry is None or lock is None:
            return None
        with lock:
            return entry.snapshot()

    def finalize(self, step_id: int) -> None:
        """Mark the entry as no longer running. Snapshot remains readable
        until release()."""
        with self._global:
            entry = self._entries.get(step_id)
            lock = self._locks.get(step_id)
        if entry is None or lock is None:
            return
        with lock:
            entry.running = False

    def release(self, step_id: int) -> None:
        """Drop the entry entirely. Subsequent get() returns None."""
        with self._global:
            self._entries.pop(step_id, None)
            self._locks.pop(step_id, None)


# Process-wide singleton. The runner thread and the polling endpoint
# share this instance within a single bench serve process.
ACCUMULATOR = StreamingAccumulator()
