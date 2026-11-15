"""Server-sent-events bus shared by all background jobs and the web UI."""
from __future__ import annotations

import asyncio
import json
import threading
import time
from collections import deque
from typing import Any

from .utils import json_safe, utcnow


class EventBus:
    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._subscribers: set[asyncio.Queue] = set()
        self._history: deque[dict] = deque(maxlen=1000)
        self._seq = 0
        self._lock = threading.Lock()

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def publish(self, event_type: str, **data: Any) -> dict:
        with self._lock:
            self._seq += 1
            event = {
                "seq": self._seq,
                "type": event_type,
                "ts": utcnow(),
                **json_safe(data),
            }
            replayable = event_type not in {"token", "agent_token"}
            if replayable:
                self._history.append(event)
            subscribers = list(self._subscribers)
        if self._loop and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._deliver, subscribers, event)
        else:
            self._deliver(subscribers, event)
        return event

    def _deliver(self, subscribers: list[asyncio.Queue], event: dict) -> None:
        for queue in subscribers:
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                try:
                    queue.get_nowait()
                    queue.put_nowait(event)
                except Exception:
                    pass

    def subscribe(self, last_event_id: int = 0) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=512)
        with self._lock:
            self._subscribers.add(queue)
            replay = [e for e in self._history if e["seq"] > last_event_id]
        for event in replay:
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                break
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        with self._lock:
            self._subscribers.discard(queue)

    async def stream(self, last_event_id: int = 0):
        queue = self.subscribe(last_event_id)
        try:
            # Initial keep-alive comment is sent by the route.
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                payload = json.dumps(event, ensure_ascii=False)
                yield f"id: {event['seq']}\nevent: {event['type']}\ndata: {payload}\n\n"
        finally:
            self.unsubscribe(queue)


bus = EventBus()
