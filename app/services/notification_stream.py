"""In-memory per-user Server-Sent Events (SSE) broadcaster for real-time notifications."""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from typing import Any, Dict, Set


class NotificationStreamManager:
    """Manages active SSE subscriber queues keyed by user_id."""

    def __init__(self) -> None:
        self._subscribers: Dict[str, Set[asyncio.Queue[str]]] = defaultdict(set)

    def subscribe(self, user_id: str) -> asyncio.Queue[str]:
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=100)
        self._subscribers[str(user_id)].add(queue)
        return queue

    def unsubscribe(self, user_id: str, queue: asyncio.Queue[str]) -> None:
        uid = str(user_id)
        queues = self._subscribers.get(uid)
        if not queues:
            return
        queues.discard(queue)
        if not queues:
            self._subscribers.pop(uid, None)

    def publish(self, user_id: str, event_type: str, payload: Dict[str, Any]) -> None:
        uid = str(user_id)
        queues = self._subscribers.get(uid)
        if not queues:
            return
        data = json.dumps({"type": event_type, **payload}, default=str)
        frame = f"event: {event_type}\ndata: {data}\n\n"
        for q in list(queues):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(frame)
            except asyncio.QueueFull:
                pass


notification_stream = NotificationStreamManager()
