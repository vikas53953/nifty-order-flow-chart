"""Read-only News & Display-Only Global Pulse MCP server (veto_weight = 0)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from engine import live_engine as _le

IST = timezone(timedelta(hours=5, minutes=30))


def list_tools() -> list[str]:
    return ["get_global_pulse", "search_market_news"]


def _now_ist_str() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")


def _vix_regime(val: float | None) -> str:
    if val is None:
        return "Unavailable"
    if val < 12.0:
        return "Low / Calm"
    if val <= 16.0:
        return "Balanced"
    if val <= 20.0:
        return "Elevated"
    return "High Stress"


def _pct_status(pct: float | None) -> str:
    if pct is None:
        return "Unavailable"
    if pct >= 0.4:
        return "Positive"
    if pct > 0.05:
        return "Mildly positive"
    if pct <= -0.4:
        return "Negative"
    if pct < -0.05:
        return "Mildly negative"
    return "Flat"


def get_global_pulse(
    *,
    demo: bool = False,
    fetch_yahoo_fn: Callable[[str], tuple[str, dict[str, Any] | None]] | None = None,
    timeout_sec: float = 6.0,
) -> dict[str, Any]:
    """Return Global Pulse (Nasdaq futures, India VIX, USD/INR) strictly display-only with veto_weight=0."""
    if demo:
        return {
            "ts_ist": _now_ist_str(),
            "display_only": True,
            "veto_weight": 0,
            "read_only": True,
            "mode": "demo",
            "nasdaq_fut": {"symbol": "NQ=F", "price": 21450.0, "change_pct": 0.35, "status": "Mildly positive"},
            "india_vix": {"symbol": "^INDIAVIX", "value": 13.8, "change_pct": -0.4, "regime": "Balanced"},
            "usdinr": {"symbol": "INR=X", "value": 84.82, "change_pct": 0.02, "status": "Flat"},
        }

    fn_yahoo = fetch_yahoo_fn or _le.fetch_yahoo
    syms = ("NQ=F", "^INDIAVIX", "INR=X")
    ydata: dict[str, dict[str, Any]] = {}
    ex = ThreadPoolExecutor(max_workers=3)
    try:
        futs = {ex.submit(fn_yahoo, sym): sym for sym in syms}
        for fut, sym in futs.items():
            try:
                res = fut.result(timeout=timeout_sec)
                if isinstance(res, tuple) and len(res) == 2 and isinstance(res[1], dict):
                    ydata[res[0]] = res[1]
            except Exception:
                pass
    finally:
        ex.shutdown(wait=False, cancel_futures=True)

    nq = ydata.get("NQ=F") or {}
    vix = ydata.get("^INDIAVIX") or {}
    fx = ydata.get("INR=X") or {}

    nq_pct = round(float(nq["pct"]), 2) if nq.get("pct") is not None else None
    nq_price = round(float(nq["price"]), 2) if nq.get("price") is not None else None
    vix_val = round(float(vix["price"]), 2) if vix.get("price") is not None else None
    vix_pct = round(float(vix["pct"]), 2) if vix.get("pct") is not None else None
    fx_val = round(float(fx["price"]), 2) if fx.get("price") is not None else None
    fx_pct = round(float(fx["pct"]), 2) if fx.get("pct") is not None else None

    any_live = any(x is not None for x in (nq_pct, nq_price, vix_val, fx_val))
    return {
        "ts_ist": _now_ist_str(),
        "display_only": True,
        "veto_weight": 0,
        "read_only": True,
        "mode": "live" if any_live else "live_unavailable",
        "nasdaq_fut": {
            "symbol": "NQ=F",
            "price": nq_price,
            "change_pct": nq_pct,
            "status": _pct_status(nq_pct),
        },
        "india_vix": {
            "symbol": "^INDIAVIX",
            "value": vix_val,
            "change_pct": vix_pct,
            "regime": _vix_regime(vix_val),
        },
        "usdinr": {
            "symbol": "INR=X",
            "value": fx_val,
            "change_pct": fx_pct,
            "status": _pct_status(fx_pct),
        },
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
