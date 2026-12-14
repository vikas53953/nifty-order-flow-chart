"""Read-only Trade Journal MCP server with Dec 9-11 benchmark (+211.4 net pts across 8 trades)."""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))
DAILY_LOSS_LOCK_PTS = -60.0
MAX_TRADES_PER_DAY = 4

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


def get_today_pnl_pts(*, db_path: str | None = None, date_ist: str | None = None) -> float:
    """Return today's realized P&L in points from SQLite trades table (0.0 if none recorded)."""
    if not db_path or not os.path.isfile(db_path):
        return 0.0
    today_str = date_ist or datetime.now(IST).strftime("%Y-%m-%d")
    try:
        with sqlite3.connect(db_path) as conn:
            exists = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='trades'"
            ).fetchone()
            if not exists:
                return 0.0
            row = conn.execute(
                "SELECT COALESCE(SUM(pts), 0.0) FROM trades WHERE date = ?",
                (today_str,),
            ).fetchone()
            return round(float(row[0] or 0.0), 2)
    except Exception:
        return 0.0


def get_today_trade_count(*, db_path: str | None = None, date_ist: str | None = None) -> int:
    """Return today's logged trade count from SQLite trades table (0 if none recorded)."""
    if not db_path or not os.path.isfile(db_path):
        return 0
    today_str = date_ist or datetime.now(IST).strftime("%Y-%m-%d")
    try:
        with sqlite3.connect(db_path) as conn:
            exists = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='trades'"
            ).fetchone()
            if not exists:
                return 0
            row = conn.execute(
                "SELECT COUNT(*) FROM trades WHERE date = ?",
                (today_str,),
            ).fetchone()
            return int(row[0] or 0)
    except Exception:
        return 0


def get_journal_summary(
    *,
    db_path: str | None = None,
    include_benchmark: bool = True,
    date_ist: str | None = None,
    pnl_offset_pts: float = 0.0,
) -> dict[str, Any]:
    bm_pts = round(sum(t["pts"] for t in DEC9_11_BENCHMARK_TRADES), 1)
    bm_wins = sum(1 for t in DEC9_11_BENCHMARK_TRADES if t["pts"] > 0)
    bm_losses = sum(1 for t in DEC9_11_BENCHMARK_TRADES if t["pts"] <= 0)
    all_trades = list_trades(db_path=db_path, include_benchmark=include_benchmark)
    today_pnl = round(get_today_pnl_pts(db_path=db_path, date_ist=date_ist) + float(pnl_offset_pts or 0.0), 2)
    today_trade_count = get_today_trade_count(db_path=db_path, date_ist=date_ist)
    daily_loss_lock_active = today_pnl <= DAILY_LOSS_LOCK_PTS
    max_trades_lock_active = today_trade_count >= MAX_TRADES_PER_DAY
    return {
        "read_only": True,
        "benchmark_label": "Dec 9-11 Verified Benchmark",
        "benchmark_net_pts": bm_pts,
        "benchmark_trade_count": len(DEC9_11_BENCHMARK_TRADES),
        "benchmark_wins": bm_wins,
        "benchmark_losses": bm_losses,
        "today_net_pts": today_pnl,
        "today_trade_count": today_trade_count,
        "total_listed_trades": len(all_trades),
        "daily_loss_lock_pts": DAILY_LOSS_LOCK_PTS,
        "max_trades_per_day": MAX_TRADES_PER_DAY,
        "daily_loss_lock_active": daily_loss_lock_active,
        "max_trades_lock_active": max_trades_lock_active,
        "guardrails_active": daily_loss_lock_active or max_trades_lock_active,
    }


def _main(argv: list[str] | None = None) -> int:
    import argparse
    from desk.mcp_servers.stdio_server import run_stdio_server

    parser = argparse.ArgumentParser(description="Read-only Trade Journal MCP stdio server")
    parser.add_argument("--db-path", default=None, help="Path to SQLite desk.db")
    args = parser.parse_args(argv)
    default_db = args.db_path

    tools = {
        "get_journal_summary": {
            "description": "Read-only journal summary including today P&L, trade count, -60 pt loss lock, and max 4 trades/day status.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "include_benchmark": {"type": "boolean"},
                    "date_ist": {"type": "string"},
                },
                "additionalProperties": False,
            },
            "handler": lambda a: get_journal_summary(
                db_path=default_db,
                include_benchmark=bool(a.get("include_benchmark", True)),
                date_ist=a.get("date_ist"),
            ),
        },
        "list_trades": {
            "description": "List read-only logged paper/live trades and Dec 9-11 benchmark trades.",
            "inputSchema": {
                "type": "object",
                "properties": {"include_benchmark": {"type": "boolean"}},
                "additionalProperties": False,
            },
            "handler": lambda a: list_trades(
                db_path=default_db,
                include_benchmark=bool(a.get("include_benchmark", True)),
            ),
        },
    }
    run_stdio_server(server_name="mcp_journal", tools=tools)
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
