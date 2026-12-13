"""Realtime EventBus for SSE dashboard streaming."""
from __future__ import annotations

import queue
import threading
from collections import deque
from datetime import datetime, timezone
from typing import Any


class EventBus:
    def __init__(self, maxlen: int = 250):
        self._lock = threading.RLock()
        self._history: deque[dict[str, Any]] = deque(maxlen=maxlen)
        self._subscribers: list[queue.Queue] = []

    def publish(self, event_type: str, data: dict[str, Any]) -> dict[str, Any]:
        evt = {
            "type": event_type,
            "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            **data,
        }
        with self._lock:
            self._history.append(evt)
            dead: list[queue.Queue] = []
            for q in self._subscribers:
                try:
                    q.put_nowait(evt)
                except queue.Full:
                    dead.append(q)
            for q in dead:
                self._subscribers.remove(q)
        return evt

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=100)
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def recent(self, limit: int = 60) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._history)
        return items[-limit:]
