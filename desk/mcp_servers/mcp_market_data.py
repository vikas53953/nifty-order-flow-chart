"""Read-only Market Data MCP server: raw Groww futures/option chain, Yahoo spot, VWAP/SD, Top-10 breadth."""
from __future__ import annotations

import json
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))
LOT_SIZE = 65
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) VikasDesk/3.0"


def list_tools() -> list[str]:
    return ["get_raw_tick", "get_option_chain_oi", "get_top10_breadth"]


def _now_ist_str() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")


def _demo_snapshot() -> dict[str, Any]:
    fut_ltp = 25945.0
    spot_ltp = 25921.8
    return {
        "ts_ist": _now_ist_str(),
        "feed_fresh": True,
        "symbol": "NIFTY26DECFUT",
        "fut_ltp": fut_ltp,
        "spot_ltp": spot_ltp,
        "basis": round(fut_ltp - spot_ltp, 2),
        "vwap": 25928.0,
        "sd_bands": {"plus_1sd": 25985.0, "minus_1sd": 25871.0},
        "dpoc": 25930.0,
        "prior_levels": {"pdh": 26040.0, "pdl": 25810.0, "pdc": 25895.0},
        "atm_pcr": 1.18,
        "call_wall": 26000,
        "put_wall": 25700,
        "ce": {
            "contract": "NIFTY 15 Dec 25900 CE",
            "ltp": 166.55,
            "lot_cost": int(round(166.55 * LOT_SIZE)),
            "delta": 0.54,
            "iv": 18.9,
            "theta": -37.1,
            "oi_change": -93480,
        },
        "pe": {
            "contract": "NIFTY 15 Dec 25950 PE",
            "ltp": 138.10,
            "lot_cost": int(round(138.10 * LOT_SIZE)),
            "delta": -0.52,
            "iv": 16.2,
            "theta": -27.4,
            "oi_change": 41926,
        },
        "top10_breadth": {
            "green": 8,
            "red": 2,
            "total": 10,
            "leaders": ["HDFCBANK +1.1%", "ICICIBANK +0.9%", "RELIANCE +0.8%", "SBIN +0.7%"],
        },
    }


def _fetch_yahoo_spot() -> float | None:
    url = "https://query1.finance.yahoo.com/v8/finance/chart/%5ENSEI?interval=1m&range=1d"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=4) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        meta = data["chart"]["result"][0]["meta"]
        price = meta.get("regularMarketPrice")
        return float(price) if price is not None else None
    except Exception:
        return None


def get_raw_tick(*, demo: bool = False) -> dict[str, Any]:
    """Fetch raw 3-minute market sensor numbers ONLY (zero trade or wake-gate rules)."""
    if demo:
        return _demo_snapshot()

    spot = _fetch_yahoo_spot()
    # Never fabricate futures, VWAP, option quotes, or breadth from demo data in live mode.
    # Mark feed_fresh=False until live Groww futures + option-chain quotes are confirmed.
    return {
        "ts_ist": _now_ist_str(),
        "feed_fresh": False,
        "symbol": "NIFTY26DECFUT",
        "fut_ltp": None,
        "spot_ltp": round(spot, 2) if spot is not None else None,
        "basis": None,
        "vwap": None,
        "sd_bands": {"plus_1sd": None, "minus_1sd": None},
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
    }


def get_option_chain_oi(*, demo: bool = False) -> dict[str, Any]:
    """Return read-only Groww option chain summary (walls, ATM PCR, 1-strike ITM CE & PE)."""
    snap = get_raw_tick(demo=demo)
    return {
        "ts_ist": snap["ts_ist"],
        "read_only": True,
        "atm_pcr": snap["atm_pcr"],
        "call_wall": snap["call_wall"],
        "put_wall": snap["put_wall"],
        "ce": snap["ce"],
        "pe": snap["pe"],
    }


def get_top10_breadth(*, demo: bool = False) -> dict[str, Any]:
    """Return read-only Nifty Top-10 heavyweight breadth count."""
    snap = get_raw_tick(demo=demo)
    return {
        "ts_ist": snap["ts_ist"],
        "read_only": True,
        "top10_breadth": snap["top10_breadth"],
    }
