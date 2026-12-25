"""In-process log hub: WebSocket fan-out with bounded queues and resync hint."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncIterator

RESYNC = {"type": "resync"}


class LogHub:
    def __init__(self, max_queue: int = 1000) -> None:
        self._max_queue = max_queue
        self._subs: dict[int, set[asyncio.Queue]] = {}

    def publish(self, run_id: int, event: dict) -> None:
        queues = self._subs.get(run_id, set())
        for q in list(queues):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                # slow consumer: drop its backlog and ask for a DB resync
                while not q.empty():
                    try:
                        q.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                try:
                    q.put_nowait(RESYNC)
                except asyncio.QueueFull:
                    pass

    @asynccontextmanager
    async def stream(self, run_id: int) -> AsyncIterator[dict]:
        q: asyncio.Queue = asyncio.Queue(maxsize=self._max_queue)
        subs = self._subs.setdefault(run_id, set())
        subs.add(q)
        try:
            while True:
                event = await q.get()
                yield event
        finally:
            subs.discard(q)
            if not subs:
                self._subs.pop(run_id, None)