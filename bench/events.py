"""Thread-safe pub/sub event bus bridged to asyncio for SSE streaming."""

from __future__ import annotations

import asyncio
import json
import threading
import time


class EventBus:
    def __init__(self):
        self._lock = threading.Lock()
        self._subscribers: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = []

    def subscribe(self) -> asyncio.Queue:
        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue(maxsize=2000)
        with self._lock:
            self._subscribers.append((loop, q))
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        with self._lock:
            self._subscribers = [(l, x) for (l, x) in self._subscribers if x is not q]

    def publish(self, event_type: str, data: dict) -> None:
        """Callable from any thread."""
        payload = {"type": event_type, "ts": time.time(), **data}
        with self._lock:
            subs = list(self._subscribers)
        for loop, q in subs:
            def _put(q=q, payload=payload):
                try:
                    q.put_nowait(payload)
                except asyncio.QueueFull:
                    pass  # slow consumer: drop; UI reconciles via REST
            try:
                loop.call_soon_threadsafe(_put)
            except RuntimeError:
                pass  # loop closed

    @staticmethod
    def sse_format(payload: dict) -> str:
        return f"data: {json.dumps(payload)}\n\n"
