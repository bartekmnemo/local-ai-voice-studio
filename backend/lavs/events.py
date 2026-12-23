"""Thread-safe fan-out of real backend events to connected windows."""
from __future__ import annotations

import asyncio
import threading
from typing import Any


class Bus:
    def __init__(self) -> None:
        self.loop: asyncio.AbstractEventLoop | None = None
        self.queues: set[asyncio.Queue] = set()
        self.lock = threading.Lock()

    def attach(self) -> asyncio.Queue:
        self.loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue(maxsize=500)
        with self.lock:
            self.queues.add(q)
        return q

    def detach(self, q: asyncio.Queue) -> None:
        with self.lock:
            self.queues.discard(q)

    def emit(self, kind: str, data: Any) -> None:
        loop = self.loop
        if loop is None or loop.is_closed():
            return
        with self.lock:
            targets = list(self.queues)

        def put() -> None:
            for q in targets:
                if q.full():
                    q.get_nowait()
                q.put_nowait({"type": kind, "data": data})
        try:
            loop.call_soon_threadsafe(put)
        except RuntimeError:
            pass


bus = Bus()
