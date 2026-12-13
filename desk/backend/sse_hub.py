"""Real-time Server-Sent Events (SSE) pub/sub hub for /api/stream."""
from __future__ import annotations

import json
import queue
import threading
from typing import Any


class SSEHub:
    """Thread-safe fan-out publisher for text/event-stream subscribers."""

    def __init__(self, max_queue_size: int = 200) -> None:
        self._lock = threading.RLock()
        self._subscribers: set[queue.Queue[str]] = set()
        self._max_queue_size = max_queue_size

    def subscribe(self) -> queue.Queue[str]:
        q: queue.Queue[str] = queue.Queue(maxsize=self._max_queue_size)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: queue.Queue[str]) -> None:
        with self._lock:
            self._subscribers.discard(q)

    @staticmethod
    def format_event(event_name: str, payload: dict[str, Any]) -> str:
        data_json = json.dumps(payload, default=str, ensure_ascii=False)
        return f"event: {event_name}\ndata: {data_json}\n\n"

    def publish(self, event_name: str, payload: dict[str, Any]) -> int:
        frame = self.format_event(event_name, payload)
        delivered = 0
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait(frame)
                delivered += 1
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(frame)
                    delivered += 1
                except queue.Full:
                    pass
        return delivered

    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)
