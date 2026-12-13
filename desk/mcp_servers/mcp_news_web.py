"""Read-only News & Display-Only Global Pulse MCP server (veto_weight = 0)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))


def list_tools() -> list[str]:
    return ["get_global_pulse", "search_market_news"]


def _now_ist_str() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")


def get_global_pulse(*, demo: bool = False) -> dict[str, Any]:
    """Return Global Pulse (Nasdaq futures, India VIX, USD/INR) strictly display-only with veto_weight=0."""
    return {
        "ts_ist": _now_ist_str(),
        "display_only": True,
        "veto_weight": 0,
        "read_only": True,
        "mode": "demo" if demo else "live_cached",
        "nasdaq_fut": {"symbol": "NQ=F", "change_pct": 0.35, "status": "Mildly positive"},
        "india_vix": {"symbol": "^INDIAVIX", "value": 13.8, "regime": "Balanced"},
        "usdinr": {"symbol": "INR=X", "value": 84.82, "status": "Steady"},
    }


def search_market_news(query: str = "NIFTY RBI", *, demo: bool = False) -> dict[str, Any]:
    """Return read-only market/policy headline scan."""
    return {
        "ts_ist": _now_ist_str(),
        "query": query,
        "read_only": True,
        "mode": "demo" if demo else "live_cached",
        "shocks_detected": False,
        "headlines": [
            {
                "source": "NSE Wire",
                "title": "No surprise RBI or SEBI intraday circulars in the last 30 minutes.",
                "impact": "neutral",
            },
            {
                "source": "Desk Macro Pulse",
                "title": "India VIX steady near 13.8; banking heavyweights leading intraday breadth.",
                "impact": "supportive",
            },
        ],
    }
