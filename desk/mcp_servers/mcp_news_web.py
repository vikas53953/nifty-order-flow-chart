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
    if demo:
        return {
            "ts_ist": _now_ist_str(),
            "display_only": True,
            "veto_weight": 0,
            "read_only": True,
            "mode": "demo",
            "nasdaq_fut": {"symbol": "NQ=F", "change_pct": 0.35, "status": "Mildly positive"},
            "india_vix": {"symbol": "^INDIAVIX", "value": 13.8, "regime": "Balanced"},
            "usdinr": {"symbol": "INR=X", "value": 84.82, "status": "Steady"},
        }
    return {
        "ts_ist": _now_ist_str(),
        "display_only": True,
        "veto_weight": 0,
        "read_only": True,
        "mode": "live_unavailable",
        "nasdaq_fut": {"symbol": "NQ=F", "change_pct": None, "status": "Unavailable"},
        "india_vix": {"symbol": "^INDIAVIX", "value": None, "regime": "Unavailable"},
        "usdinr": {"symbol": "INR=X", "value": None, "status": "Unavailable"},
    }


def search_market_news(query: str = "NIFTY RBI", *, demo: bool = False) -> dict[str, Any]:
    """Return read-only market/policy headline scan."""
    if demo:
        return {
            "ts_ist": _now_ist_str(),
            "query": query,
            "read_only": True,
            "mode": "demo",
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
    return {
        "ts_ist": _now_ist_str(),
        "query": query,
        "read_only": True,
        "mode": "live_unavailable",
        "shocks_detected": False,
        "headlines": [],
    }


def _main(argv: list[str] | None = None) -> int:
    import argparse
    from desk.mcp_servers.stdio_server import run_stdio_server

    parser = argparse.ArgumentParser(description="Read-only News & Global Pulse MCP stdio server")
    parser.add_argument("--demo", action="store_true", help="Serve deterministic demo pulse/news")
    args = parser.parse_args(argv)
    default_demo = bool(args.demo)

    tools = {
        "get_global_pulse": {
            "description": "Read-only display-only Global Pulse (Nasdaq, VIX, USD/INR; veto_weight = 0).",
            "inputSchema": {
                "type": "object",
                "properties": {"demo": {"type": "boolean"}},
                "additionalProperties": False,
            },
            "handler": lambda a: get_global_pulse(demo=bool(a.get("demo", default_demo))),
        },
        "search_market_news": {
            "description": "Read-only market/policy headline scan for RBI/SEBI/macro shocks.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "demo": {"type": "boolean"},
                },
                "additionalProperties": False,
            },
            "handler": lambda a: search_market_news(
                query=str(a.get("query") or "NIFTY RBI"),
                demo=bool(a.get("demo", default_demo)),
            ),
        },
    }
    run_stdio_server(server_name="mcp_news_web", tools=tools)
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
