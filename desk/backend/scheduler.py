"""Pure AI-First 3-minute raw-data scheduler (ZERO trade rules, ZERO wake-gate filters)."""
from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from desk.backend.db import DeskDB
from desk.backend.sse_hub import SSEHub
from desk.mcp_servers import mcp_market_data

IST = timezone(timedelta(hours=5, minutes=30))


def is_nse_market_hours(now_ist: datetime | None = None) -> bool:
    """Return True during NSE regular trading hours (Mon-Fri 09:15-15:30 IST)."""
    dt = now_ist or datetime.now(IST)
    if dt.weekday() >= 5:
        return False
    mins = dt.hour * 60 + dt.minute
    return (9 * 60 + 15) <= mins <= (15 * 60 + 30)


def _degraded_snapshot(error_msg: str) -> dict[str, Any]:
    """Return a pure raw sensor fallback snapshot when a live endpoint raises unexpectedly."""
    ts = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
    return {
        "ts_ist": ts,
        "feed_fresh": False,
        "symbol": "NIFTYFUT",
        "fut_ltp": None,
        "spot_ltp": None,
        "basis": None,
        "vwap": None,
        "sd_bands": {"plus_1sd": None, "minus_1sd": None, "plus_2sd": None, "minus_2sd": None},
        "dpoc": None,
        "prior_levels": {"pdh": None, "pdl": None, "pdc": None},
        "atm_pcr": None,
        "call_wall": None,
        "put_wall": None,
        "ce": {
            "contract": None,
            "ltp": None,
            "lot_cost": None,
            "delta": None,
            "iv": None,
            "theta": None,
            "oi_change": None,
        },
        "pe": {
            "contract": None,
            "ltp": None,
            "lot_cost": None,
            "delta": None,
            "iv": None,
            "theta": None,
            "oi_change": None,
        },
        "top10_breadth": {"green": None, "red": None, "total": 10, "leaders": []},
        "fetch_errors": [error_msg],
    }


def build_live_raw_fetcher(
    *,
    demo: bool = False,
    timeout_sec: float = 8.0,
) -> Callable[[], dict[str, Any]]:
    """Build the default 3-minute raw sensor fetcher (live Groww + Yahoo in non-demo mode)."""

    def _fetch() -> dict[str, Any]:
        return mcp_market_data.get_raw_tick(demo=demo, timeout_sec=timeout_sec)

    return _fetch


class RawTickScheduler:
    """Fetches raw 3-minute snapshots and hands EVERY tick straight to the AI brain."""

    def __init__(
        self,
        *,
        db: DeskDB,
        fetch_raw_fn: Callable[[], dict[str, Any]] | None = None,
        on_tick_ai_fn: Callable[[dict[str, Any]], Any],
        interval_sec: int = 180,
        sse_hub: SSEHub | None = None,
        enforce_market_hours: bool = True,
        demo: bool = False,
        fetch_timeout_sec: float = 8.0,
    ) -> None:
        self.db = db
        self.fetch_raw_fn = fetch_raw_fn or build_live_raw_fetcher(
            demo=demo, timeout_sec=fetch_timeout_sec
        )
        self.on_tick_ai_fn = on_tick_ai_fn
        self.interval_sec = max(1, int(interval_sec))
        self.sse_hub = sse_hub
        self.enforce_market_hours = enforce_market_hours

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def run_once(self) -> dict[str, Any]:
        """Fetch raw market sensor snapshot, persist to SQLite + JSONL, and invoke AI unconditionally."""
        try:
            raw_snapshot = dict(self.fetch_raw_fn())
        except Exception as exc:
            raw_snapshot = _degraded_snapshot(f"fetch_raw_fn: {type(exc).__name__}: {exc}")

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
