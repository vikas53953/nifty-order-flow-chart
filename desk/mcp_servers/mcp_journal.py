"""Read-only Trade Journal MCP server with Dec 9-11 benchmark (+211.4 net pts across 8 trades)."""
from __future__ import annotations

import os
import sqlite3
from typing import Any

DEC9_11_BENCHMARK_TRADES: list[dict[str, Any]] = [
    {"id": "bm-1", "date": "2026-12-09", "dir": "SHORT", "pts": 72.6, "note": "Opening drive short (trail hit ~26,080)"},
    {"id": "bm-2", "date": "2026-12-09", "dir": "SHORT", "pts": -57.0, "note": "Chased 18 pts above 26,000 wall (lesson added)"},
    {"id": "bm-3", "date": "2026-12-10", "dir": "SHORT", "pts": 43.4, "note": "9:15 AM ORB breakdown short"},
    {"id": "bm-4", "date": "2026-12-10", "dir": "SHORT", "pts": 92.2, "note": "Trend continuation short (+135.6 day net)"},
    {"id": "bm-5", "date": "2026-12-11", "dir": "LONG", "pts": -18.1, "note": "Morning whipsaw #1"},
    {"id": "bm-6", "date": "2026-12-11", "dir": "SHORT", "pts": -8.0, "note": "Morning whipsaw #2"},
    {"id": "bm-7", "date": "2026-12-11", "dir": "LONG", "pts": 85.0, "note": "Trend-up runner (trail 15m low)"},
    {"id": "bm-8", "date": "2026-12-11", "dir": "LONG", "pts": 1.3, "note": "PM VWAP pullback re-entry"},
]


def list_tools() -> list[str]:
    return ["get_journal_summary", "list_trades"]


def list_trades(
    *,
    db_path: str | None = None,
    include_benchmark: bool = True,
) -> list[dict[str, Any]]:
    trades: list[dict[str, Any]] = []
    if include_benchmark:
        trades.extend(dict(t) for t in DEC9_11_BENCHMARK_TRADES)
    if db_path and os.path.isfile(db_path):
        try:
            with sqlite3.connect(db_path) as conn:
                conn.row_factory = sqlite3.Row
                exists = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='trades'"
                ).fetchone()
                if exists:
                    for row in conn.execute("SELECT * FROM trades ORDER BY id ASC").fetchall():
                        trades.append(dict(row))
        except Exception:
            pass
    return trades


def get_journal_summary(
    *,
    db_path: str | None = None,
    include_benchmark: bool = True,
) -> dict[str, Any]:
    bm_pts = round(sum(t["pts"] for t in DEC9_11_BENCHMARK_TRADES), 1)
    bm_wins = sum(1 for t in DEC9_11_BENCHMARK_TRADES if t["pts"] > 0)
    bm_losses = sum(1 for t in DEC9_11_BENCHMARK_TRADES if t["pts"] <= 0)
    all_trades = list_trades(db_path=db_path, include_benchmark=include_benchmark)
    return {
        "read_only": True,
        "benchmark_label": "Dec 9-11 Verified Benchmark",
        "benchmark_net_pts": bm_pts,
        "benchmark_trade_count": len(DEC9_11_BENCHMARK_TRADES),
        "benchmark_wins": bm_wins,
        "benchmark_losses": bm_losses,
        "total_listed_trades": len(all_trades),
        "daily_loss_lock_pts": -60.0,
    }
