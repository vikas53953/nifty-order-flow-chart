"""Read-only Market Data MCP server: raw Groww futures/option chain, Yahoo spot/BNF/VIX, VWAP/SD, Top-10 breadth."""
from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from engine import live_engine as _le
try:
    from engine import gocharting_feed as _gcf
except Exception:
    _gcf = None

IST = timezone(timedelta(hours=5, minutes=30))
LOT_SIZE = 65
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) VikasDesk/3.0"

_CACHE_LOCK = threading.RLock()
_PREV_OC_MAP: dict[str, Any] = {}
_LAST_VALID_OC: dict[str, Any] | None = None
_LAST_VALID_OC_DATE: str | None = None
_LAST_VALID_OC_EXPIRY: str | None = None
_LAST_FUT_OI: float | None = None
_LAST_FUT_OI_KEY: tuple[str, str] | None = None


def _cached_oc_for_today(today_str: str) -> dict[str, Any] | None:
    """Return cached option chain only if it is from today and not past expiry."""
    global _LAST_VALID_OC, _LAST_VALID_OC_DATE, _LAST_VALID_OC_EXPIRY, _PREV_OC_MAP
    with _CACHE_LOCK:
        if _LAST_VALID_OC is None:
            return None
        if _LAST_VALID_OC_DATE != today_str:
            _LAST_VALID_OC = None
            _LAST_VALID_OC_DATE = None
            _LAST_VALID_OC_EXPIRY = None
            _PREV_OC_MAP = {}
            return None
        if _LAST_VALID_OC_EXPIRY and _LAST_VALID_OC_EXPIRY < today_str:
            _LAST_VALID_OC = None
            _LAST_VALID_OC_DATE = None
            _LAST_VALID_OC_EXPIRY = None
            _PREV_OC_MAP = {}
            return None
        cached = dict(_LAST_VALID_OC)
        cached["stale_cache"] = True
        return cached


def list_tools() -> list[str]:
    return ["get_raw_tick", "get_option_chain_oi", "get_top10_breadth"]


def _now_ist(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(IST)
    return now.astimezone(IST) if now.tzinfo else now.replace(tzinfo=IST)


def _now_ist_str(now: datetime | None = None) -> str:
    return _now_ist(now).strftime("%Y-%m-%d %H:%M:%S IST")


def _demo_snapshot() -> dict[str, Any]:
    fut_ltp = 25945.0
    spot_ltp = 25921.8
    return {
        "ts_ist": _now_ist_str(),
        "feed_fresh": True,
        "symbol": "NIFTY26DECFUT",
        "order_flow_data_type": "snapshot_proxy",
        "order_flow_source": "groww_3m_rest_snapshot",
        "l2_tick_depth_available": False,
        "fut_ltp": fut_ltp,
        "fut_high": 25962.0,
        "fut_low": 25884.0,
        "fut_oi": 14250000.0,
        "fut_oi_3m": 240.0,
        "fut_volume": 124500,
        "book_sell_buy_ratio": 0.78,
        "order_flow_proxy": {
            "data_type": "snapshot_proxy",
            "l2_tick_depth_available": False,
            "tick_cvd_available": False,
            "total_buy_qty_snapshot": 250000.0,
            "total_sell_qty_snapshot": 195000.0,
            "book_sell_buy_ratio_proxy": 0.78,
            "fut_volume_snapshot": 124500,
            "fut_oi_3m_delta_proxy": 240.0,
            "warning": (
                "Groww 3m REST snapshot_proxy only (spoofable passive totalBuyQty/totalSellQty, "
                "cumulative volume, 3m OI delta). NOT L2 tick-level depth, CVD, or footprint."
            ),
        },
        "spot_ltp": spot_ltp,
        "bank_nifty": {"price": 54120.5, "pct": 0.65},
        "india_vix": {"price": 13.8, "pct": -1.2, "first_30m_pct": -0.4},
        "global_pulse": {
            "display_only": True,
            "veto_weight": 0,
            "read_only": True,
            "mode": "demo",
            "nasdaq_fut": {"symbol": "NQ=F", "price": 21450.0, "change_pct": 0.35, "status": "Mildly positive"},
            "india_vix": {"symbol": "^INDIAVIX", "value": 13.8, "change_pct": -0.4, "regime": "Balanced"},
            "usdinr": {"symbol": "INR=X", "value": 84.82, "change_pct": 0.02, "status": "Flat"},
        },
        "basis": round(fut_ltp - spot_ltp, 2),
        "vwap": 25928.0,
        "sd_bands": {
            "plus_1sd": 25985.0,
            "minus_1sd": 25871.0,
            "plus_2sd": 26042.0,
            "minus_2sd": 25814.0,
        },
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
        "fetch_errors": [],
    }


def _empty_option_leg() -> dict[str, Any]:
    return {
        "contract": None,
        "ltp": None,
        "lot_cost": None,
        "delta": None,
        "iv": None,
        "theta": None,
        "oi_change": None,
    }


def _pack_option_leg(pick: dict[str, Any] | None, oi_change: int | None = None) -> dict[str, Any]:
    if not isinstance(pick, dict):
        return _empty_option_leg()
    return {
        "contract": pick.get("name") or pick.get("contract"),
        "groww_contract_id": pick.get("contract") or None,
        "strike": pick.get("strike"),
        "ltp": pick.get("ltp"),
        "lot_cost": pick.get("lot_cost_inr"),
        "delta": pick.get("delta"),
        "iv": pick.get("iv_pct"),
        "theta": pick.get("theta_day"),
        "oi_change": oi_change,
    }


def _safe_future_result(
    fut: Any,
    label: str,
    errors: list[str],
    *,
    timeout: float,
    default: Any = None,
) -> Any:
    if fut is None:
        return default
    try:
        return fut.result(timeout=timeout)
    except FuturesTimeoutError:
        errors.append(f"{label}: timeout")
        return default
    except Exception as exc:
        errors.append(f"{label}: {type(exc).__name__}: {exc}")
        return default


def _build_top10_breadth(ydata: dict[str, dict[str, Any]]) -> dict[str, Any]:
    green = 0
    red = 0
    movers: list[tuple[float, str]] = []
    for sym, label, _weight in _le.TOP10:
        row = ydata.get(sym)
        if not row or row.get("pct") is None:
            continue
        pct = float(row["pct"])
        if pct >= 0:
            green += 1
        else:
            red += 1
        sign = "+" if pct >= 0 else ""
        movers.append((abs(pct), f"{label} {sign}{pct:.2f}%"))

    if green == 0 and red == 0:
        return {"green": None, "red": None, "total": len(_le.TOP10), "leaders": []}

    movers.sort(key=lambda item: item[0], reverse=True)
    return {
        "green": green,
        "red": red,
        "total": len(_le.TOP10),
        "leaders": [text for _mag, text in movers[:5]],
    }


def _load_last_db_fut_oi(db_path: str | None, symbol: str, today_str: str) -> float | None:
    """Read the most recent today's fut_oi for `symbol` from SQLite tick_snapshots (cross-process MCP baseline)."""
    if not db_path or db_path == ":memory:" or not os.path.isfile(db_path):
        return None
    import json
    import sqlite3

    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
        try:
            rows = conn.execute(
                "SELECT raw_json FROM tick_snapshots WHERE ts_ist LIKE ? ORDER BY id DESC LIMIT 10",
                (f"{today_str}%",),
            ).fetchall()
        finally:
            conn.close()
        for (raw_json,) in rows:
            try:
                snap = json.loads(raw_json)
            except Exception:
                continue
            if snap.get("symbol") == symbol and snap.get("fut_oi") is not None:
                return float(snap["fut_oi"])
    except Exception:
        return None
    return None


def _build_global_pulse(ydata: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Build display-only Global Pulse (NQ=F, ^INDIAVIX, INR=X; veto_weight = 0) from Yahoo quotes."""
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
        "display_only": True,
        "veto_weight": 0,
        "read_only": True,
        "mode": "live" if any_live else "live_unavailable",
        "nasdaq_fut": {"symbol": "NQ=F", "price": nq_price, "change_pct": nq_pct},
        "india_vix": {"symbol": "^INDIAVIX", "value": vix_val, "change_pct": vix_pct},
        "usdinr": {"symbol": "INR=X", "value": fx_val, "change_pct": fx_pct},
    }


def get_raw_tick(
    *,
    demo: bool = False,
    now: datetime | None = None,
    timeout_sec: float = 8.0,
    fetchers: dict[str, Callable[..., Any]] | None = None,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Fetch raw 3-minute market sensor numbers ONLY (zero trade or wake-gate rules).

    Reuses the proven Groww + Yahoo fetchers in `engine/live_engine.py` in parallel and
    degrades cleanly per endpoint on timeouts or HTTP errors without crashing.
    """
    if demo:
        return _demo_snapshot()

    global _PREV_OC_MAP, _LAST_VALID_OC, _LAST_VALID_OC_DATE, _LAST_VALID_OC_EXPIRY, _LAST_FUT_OI, _LAST_FUT_OI_KEY

    now_ist = _now_ist(now)
    today_str = now_ist.strftime("%Y-%m-%d")
    fmap = fetchers or {}

    fn_futures_quote = fmap.get("fetch_futures_quote", _le.fetch_futures_quote)
    fn_groww_candles = fmap.get("fetch_groww_candles", _le.fetch_groww_candles)
    fn_option_chain = fmap.get("fetch_option_chain_raw", _le.fetch_option_chain_raw)
    fn_yahoo = fmap.get("fetch_yahoo", _le.fetch_yahoo)

    base_symbol = _le.current_month_futures_symbol(now_ist)
    next_symbol = _le.next_month_futures_symbol(base_symbol)
    yahoo_syms = ["^NSEI", "^NSEBANK", "^INDIAVIX", "NQ=F", "INR=X"] + [s for s, _, _ in _le.TOP10]

    errors: list[str] = []
    ydata: dict[str, dict[str, Any]] = {}

    ex = ThreadPoolExecutor(max_workers=16)
    try:
        fq_fut = ex.submit(fn_futures_quote, base_symbol)
        next_fq_fut = ex.submit(fn_futures_quote, next_symbol) if next_symbol else None
        oc_fut = ex.submit(fn_option_chain)
        c1m_fut = ex.submit(fn_groww_candles, base_symbol, "daily", 1)
        c5m_fut = ex.submit(fn_groww_candles, base_symbol, "weekly", 5)
        gc_fut = ex.submit(_gcf.fetch_gocharting_snapshot, None, 2.0) if _gcf else None
        yfuts = {ex.submit(fn_yahoo, sym): sym for sym in yahoo_syms}

        curr_fq = _safe_future_result(fq_fut, "futures_quote", errors, timeout=timeout_sec, default=None)
        next_fq = _safe_future_result(next_fq_fut, "next_futures_quote", errors, timeout=timeout_sec, default=None)
        oc_raw = _safe_future_result(oc_fut, "option_chain", errors, timeout=timeout_sec, default=None)
        candles_1m = _safe_future_result(c1m_fut, "groww_1m_candles", errors, timeout=timeout_sec, default=[]) or []
        candles_5m_wk = _safe_future_result(c5m_fut, "groww_5m_weekly_candles", errors, timeout=timeout_sec, default=[]) or []
        gc_snap = _safe_future_result(gc_fut, "gocharting_cdp", errors, timeout=min(timeout_sec, 2.5), default=None) if gc_fut else None

        for fut, sym in yfuts.items():
            res = _safe_future_result(fut, f"yahoo:{sym}", errors, timeout=timeout_sec, default=(sym, None))
            if isinstance(res, tuple) and len(res) == 2 and res[1] is not None:
                ydata[res[0]] = res[1]
    finally:
        ex.shutdown(wait=False, cancel_futures=True)

    # Auto-detect monthly futures rollover using Groww expiryDates when available
    active_symbol = base_symbol
    fq = curr_fq if isinstance(curr_fq, dict) else {}
    exp_dates = ((oc_raw or {}).get("optionChain") or {}).get("expiryDetailsDto", {}).get("expiryDates") or []
    try:
        rollover = _le.detect_futures_rollover(
            base_symbol,
            fq,
            now_ist,
            next_fq=next_fq if isinstance(next_fq, dict) else None,
            expiry_dates=exp_dates,
            auto_mode=True,
        )
        active_symbol = rollover.get("active_symbol") or base_symbol
        if rollover.get("auto_rolled") and isinstance(next_fq, dict):
            fq = next_fq
            candles_1m = []
            candles_5m_wk = []
            try:
                candles_1m = fn_groww_candles(active_symbol, "daily", 1) or []
            except Exception as exc:
                errors.append(f"rolled_1m_candles: {type(exc).__name__}: {exc}")
            try:
                candles_5m_wk = fn_groww_candles(active_symbol, "weekly", 5) or []
            except Exception as exc:
                errors.append(f"rolled_5m_candles: {type(exc).__name__}: {exc}")
    except Exception as exc:
        errors.append(f"rollover_detect: {type(exc).__name__}: {exc}")

    raw_ltp = fq.get("ltp") if isinstance(fq, dict) else None
    fut_ltp = round(float(raw_ltp), 2) if raw_ltp is not None and float(raw_ltp) > 0 else None
    fut_high = round(float(fq["high"]), 2) if isinstance(fq, dict) and fq.get("high") else None
    fut_low = round(float(fq["low"]), 2) if isinstance(fq, dict) and fq.get("low") else None
    fut_oi = float(fq["openInterest"]) if isinstance(fq, dict) and fq.get("openInterest") is not None else None
    fut_vol = int(fq["volume"]) if isinstance(fq, dict) and fq.get("volume") is not None else None
    buy_q = float(fq.get("totalBuyQty") or 0) if isinstance(fq, dict) else 0.0
    sell_q = float(fq.get("totalSellQty") or 0) if isinstance(fq, dict) else 0.0
    book_ratio = round(sell_q / buy_q, 2) if buy_q > 0 else None

    oi_key = (active_symbol, today_str)
    with _CACHE_LOCK:
        prev_oi: float | None = None
        if _LAST_FUT_OI is not None and _LAST_FUT_OI_KEY == oi_key:
            prev_oi = _LAST_FUT_OI
        elif db_path:
            prev_oi = _load_last_db_fut_oi(db_path, active_symbol, today_str)

        if fut_oi is not None and prev_oi is not None:
            fut_oi_3m = round(fut_oi - prev_oi, 1)
        else:
            fut_oi_3m = None
        if fut_oi is not None:
            _LAST_FUT_OI = fut_oi
            _LAST_FUT_OI_KEY = oi_key

    spot_row = ydata.get("^NSEI") or {}
    spot_ltp = round(float(spot_row["price"]), 2) if spot_row.get("price") is not None else None
    bnf_row = ydata.get("^NSEBANK")
    vix_row = ydata.get("^INDIAVIX")
    india_vix_val = float(vix_row["price"]) if (vix_row and vix_row.get("price") is not None) else None
    basis = round(fut_ltp - spot_ltp, 2) if (fut_ltp is not None and spot_ltp is not None) else None

    # True session VWAP / SD / DPOC from real 1m Groww futures bars
    vwap_info = None
    try:
        vwap_info, _day_bars = _le.compute_vwap_from_1m_bars(candles_1m, target_date=today_str)
    except Exception as exc:
        errors.append(f"vwap_calc: {type(exc).__name__}: {exc}")

    # Prior-day structure (PDH, PDL, PDC, prior POC/VAH/VAL, Wed weekly open)
    prior_struct = None
    try:
        prior_struct = _le.compute_prior_structure(candles_5m_wk, today_str)
    except Exception as exc:
        errors.append(f"prior_structure: {type(exc).__name__}: {exc}")

    # Groww option chain parsed using Spot (^NSEI) with same-day, non-expired cache for blank ticks
    oc_summary: dict[str, Any] | None = None
    ref_fut = fut_ltp if fut_ltp is not None else (spot_ltp or 0.0)
    if oc_raw is not None and (spot_ltp or ref_fut > 0):
        try:
            with _CACHE_LOCK:
                prev_oc = dict(_PREV_OC_MAP) if _LAST_VALID_OC_DATE == today_str else {}
            parsed_oc, new_oc_map, _exp_dates = _le.parse_option_chain(
                oc_raw, spot_ltp, ref_fut, prev_oc, now_ist, india_vix=india_vix_val
            )
            if parsed_oc is not None:
                chain_expiry = parsed_oc.get("expiry") or (
                    ((oc_raw.get("optionChain") or {}).get("expiryDetailsDto") or {}).get("currentExpiry")
                )
                chain_expiry_str = str(chain_expiry).strip() if isinstance(chain_expiry, str) and chain_expiry.strip() else None
                if chain_expiry_str and chain_expiry_str < today_str:
                    errors.append(f"option_chain_expired: {chain_expiry_str} < {today_str}")
                    oc_summary = _cached_oc_for_today(today_str)
                else:
                    oc_summary = parsed_oc
                    with _CACHE_LOCK:
                        _PREV_OC_MAP = new_oc_map
                        _LAST_VALID_OC = dict(parsed_oc)
                        _LAST_VALID_OC_DATE = today_str
                        _LAST_VALID_OC_EXPIRY = chain_expiry_str
            else:
                oc_summary = _cached_oc_for_today(today_str)
        except Exception as exc:
            errors.append(f"option_chain_parse: {type(exc).__name__}: {exc}")
            oc_summary = _cached_oc_for_today(today_str)
    else:
        oc_summary = _cached_oc_for_today(today_str)

    ce_leg = _empty_option_leg()
    pe_leg = _empty_option_leg()
    atm_pcr = None
    call_wall = None
    put_wall = None
    gamma_walls = None
    straddle_range = None
    skew_25d = None

    if oc_summary:
        atm_pcr = oc_summary.get("pcr_atm_zone")
        call_wall = oc_summary.get("call_wall")
        put_wall = oc_summary.get("put_wall")
        gamma_walls = oc_summary.get("gamma_walls")
        straddle_range = oc_summary.get("straddle_range")
        skew_25d = oc_summary.get("skew_25d")
        gopts = oc_summary.get("groww_options") or {}
        ce_leg = _pack_option_leg(gopts.get("long_pick"), oi_change=oc_summary.get("call_wall_day_chg"))
        pe_leg = _pack_option_leg(gopts.get("short_pick"), oi_change=oc_summary.get("put_wall_day_chg"))

    top10_breadth = _build_top10_breadth(ydata)
    option_chain_stale = bool(oc_summary.get("stale_cache")) if oc_summary else True
    feed_fresh = bool(fut_ltp is not None and fut_ltp > 0)

    gc_fp = (gc_snap or {}).get("footprint") if isinstance(gc_snap, dict) else None
    gc_htf_15m = (gc_snap or {}).get("htf_15m") if isinstance(gc_snap, dict) else None
    if (not gc_htf_15m or not gc_htf_15m.get("available")) and _gcf is not None:
        fb_15m = _gcf.groww_candles_to_15m_bars(candles_5m_wk or candles_1m or [])
        if fb_15m:
            gc_htf_15m = _gcf.analyze_htf_15m_structure(fb_15m, source="groww_15m_resampled")

    fp_live = bool(gc_fp and gc_fp.get("available"))
    of_data_type = "gocharting_live_footprint" if fp_live else "snapshot_proxy"
    of_source = "gocharting_live_footprint_cdp" if fp_live else "groww_3m_rest_snapshot"

    return {
        "ts_ist": _now_ist_str(now_ist),
        "feed_fresh": feed_fresh,
        "option_chain_stale": option_chain_stale,
        "symbol": active_symbol,
        "order_flow_data_type": of_data_type,
        "order_flow_source": of_source,
        "l2_tick_depth_available": False,
        "fut_ltp": fut_ltp,
        "fut_high": fut_high,
        "fut_low": fut_low,
        "fut_oi": fut_oi,
        "fut_oi_3m": fut_oi_3m,
        "fut_volume": fut_vol,
        "book_sell_buy_ratio": book_ratio,
        "order_flow_proxy": {
            "data_type": of_data_type,
            "l2_tick_depth_available": False,
            "tick_cvd_available": fp_live,
            "total_buy_qty_snapshot": buy_q if buy_q > 0 else None,
            "total_sell_qty_snapshot": sell_q if sell_q > 0 else None,
            "book_sell_buy_ratio_proxy": book_ratio,
            "fut_volume_snapshot": fut_vol,
            "fut_oi_3m_delta_proxy": fut_oi_3m,
            "warning": (
                "Live GoCharting 1m footprint delta/imbalances/POC active via CDP."
                if fp_live
                else (
                    "Groww 3m REST snapshot_proxy only (spoofable passive totalBuyQty/totalSellQty, "
                    "cumulative volume, 3m OI delta). NOT L2 tick-level depth, CVD, or footprint."
                )
            ),
        },
        "gocharting_footprint": gc_fp or {"available": False, "status": "CDP_UNAVAILABLE"},
        "htf_15m_structure": gc_htf_15m or {"available": False, "source": "none"},
        "spot_ltp": spot_ltp,
        "spot_open": spot_row.get("open"),
        "spot_prev_close": spot_row.get("prev_close"),
        "spot_first_30m_pct": spot_row.get("first_30m_pct"),
        "bank_nifty": (
            {"price": bnf_row.get("price"), "pct": bnf_row.get("pct")}
            if isinstance(bnf_row, dict)
            else None
        ),
        "india_vix": (
            {
                "price": vix_row.get("price"),
                "pct": vix_row.get("pct"),
                "first_30m_pct": vix_row.get("first_30m_pct"),
            }
            if isinstance(vix_row, dict)
            else None
        ),
        "global_pulse": _build_global_pulse(ydata),
        "basis": basis,
        "vwap": vwap_info.get("vwap") if vwap_info else None,
        "sd_bands": {
            "plus_1sd": vwap_info.get("plus_1sd") if vwap_info else None,
            "minus_1sd": vwap_info.get("minus_1sd") if vwap_info else None,
            "plus_2sd": vwap_info.get("plus_2sd") if vwap_info else None,
            "minus_2sd": vwap_info.get("minus_2sd") if vwap_info else None,
        },
        "dpoc": vwap_info.get("dpoc") if vwap_info else None,
        "dvah": vwap_info.get("dvah") if vwap_info else None,
        "dval": vwap_info.get("dval") if vwap_info else None,
        "prior_levels": {
            "pdh": prior_struct.get("pdh") if prior_struct else None,
            "pdl": prior_struct.get("pdl") if prior_struct else None,
            "pdc": prior_struct.get("pdc") if prior_struct else None,
            "prior_poc": prior_struct.get("prior_poc") if prior_struct else None,
            "prior_vah": prior_struct.get("prior_vah") if prior_struct else None,
            "prior_val": prior_struct.get("prior_val") if prior_struct else None,
            "wednesday_weekly_open": prior_struct.get("wednesday_weekly_open") if prior_struct else None,
        },
        "atm_pcr": atm_pcr,
        "call_wall": call_wall,
        "put_wall": put_wall,
        "gamma_walls": gamma_walls,
        "straddle_range": straddle_range,
        "skew_25d": skew_25d,
        "ce": ce_leg,
        "pe": pe_leg,
        "top10_breadth": top10_breadth,
        "fetch_errors": errors,
    }


def get_option_chain_oi(*, demo: bool = False) -> dict[str, Any]:
    """Return read-only Groww option chain summary (walls, ATM PCR, 1-strike ITM CE & PE)."""
    snap = get_raw_tick(demo=demo)
    return {
        "ts_ist": snap["ts_ist"],
        "read_only": True,
        "order_flow_data_type": "snapshot_proxy",
        "l2_tick_depth_available": False,
        "atm_pcr": snap["atm_pcr"],
        "call_wall": snap["call_wall"],
        "put_wall": snap["put_wall"],
        "gamma_walls": snap.get("gamma_walls"),
        "straddle_range": snap.get("straddle_range"),
        "skew_25d": snap.get("skew_25d"),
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


def _main(argv: list[str] | None = None) -> int:
    import argparse
    from desk.mcp_servers.stdio_server import run_stdio_server

    parser = argparse.ArgumentParser(description="Read-only Nifty Market Data MCP stdio server")
    parser.add_argument("--demo", action="store_true", help="Serve deterministic demo snapshots")
    parser.add_argument("--db-path", default=None, help="Path to SQLite desk.db for prior OI baseline")
    args = parser.parse_args(argv)
    default_demo = bool(args.demo)
    default_db = args.db_path

    tools = {
        "get_raw_tick": {
            "description": "Fetch read-only 3m NIFTY futures/spot/VWAP/OI snapshot_proxy tick (not L2 tick depth/CVD).",
            "inputSchema": {
                "type": "object",
                "properties": {"demo": {"type": "boolean"}},
                "additionalProperties": False,
            },
            "handler": lambda a: get_raw_tick(
                demo=bool(a.get("demo", default_demo)),
                db_path=default_db,
            ),
        },
        "get_option_chain_oi": {
            "description": "Fetch read-only Groww option chain walls, ATM PCR, and 1-strike ITM CE/PE.",
            "inputSchema": {
                "type": "object",
                "properties": {"demo": {"type": "boolean"}},
                "additionalProperties": False,
            },
            "handler": lambda a: get_option_chain_oi(demo=bool(a.get("demo", default_demo))),
        },
        "get_top10_breadth": {
            "description": "Fetch read-only Nifty Top-10 heavyweight breadth count.",
            "inputSchema": {
                "type": "object",
                "properties": {"demo": {"type": "boolean"}},
                "additionalProperties": False,
            },
            "handler": lambda a: get_top10_breadth(demo=bool(a.get("demo", default_demo))),
        },
    }
    run_stdio_server(server_name="mcp_market_data", tools=tools)
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
