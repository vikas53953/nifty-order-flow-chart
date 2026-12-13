"""Pure AI-First 3-minute raw-data scheduler (ZERO trade rules, ZERO wake-gate filters)."""
from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from desk.backend.db import DeskDB
from desk.backend.sse_hub import SSEHub

IST = timezone(timedelta(hours=5, minutes=30))


def is_nse_market_hours(now_ist: datetime | None = None) -> bool:
    """Return True during NSE regular trading hours (Mon-Fri 09:15-15:30 IST)."""
    dt = now_ist or datetime.now(IST)
    if dt.weekday() >= 5:
        return False
    mins = dt.hour * 60 + dt.minute
    return (9 * 60 + 15) <= mins <= (15 * 60 + 30)


class RawTickScheduler:
    """Fetches raw 3-minute snapshots and hands EVERY tick straight to the AI brain."""

    def __init__(
        self,
        *,
        db: DeskDB,
        fetch_raw_fn: Callable[[], dict[str, Any]],
        on_tick_ai_fn: Callable[[dict[str, Any]], Any],
        interval_sec: int = 180,
        sse_hub: SSEHub | None = None,
        enforce_market_hours: bool = True,
    ) -> None:
        self.db = db
        self.fetch_raw_fn = fetch_raw_fn
        self.on_tick_ai_fn = on_tick_ai_fn
        self.interval_sec = max(1, int(interval_sec))
        self.sse_hub = sse_hub
        self.enforce_market_hours = enforce_market_hours

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def run_once(self) -> dict[str, Any]:
        """Fetch raw market sensor snapshot, persist to SQLite + JSONL, and invoke AI unconditionally."""
        raw_snapshot = dict(self.fetch_raw_fn())
        snapshot_id = self.db.record_tick_snapshot(raw_snapshot)
        if self.sse_hub is not None:
            self.sse_hub.publish(
                "tick_snapshot",
                {"snapshot_id": snapshot_id, "snapshot": raw_snapshot},
            )
        ai_result = self.on_tick_ai_fn(raw_snapshot)
        return {
            "snapshot_id": snapshot_id,
            "raw_snapshot": raw_snapshot,
            "ai_result": ai_result,
        }

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name="desk-raw-tick-loop", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            if not self.enforce_market_hours or is_nse_market_hours():
                try:
                    self.run_once()
                except Exception:
                    pass
            self._stop_event.wait(timeout=self.interval_sec)
