#!/usr/bin/env python3
"""Institutional Nifty Futures Live Intraday Rule Engine v4.

v3 foundation:
1. Spot-based (^NSEI) option strike selection, ATM PCR, and call/put walls
2. Persistent trade state in live_state.json (entry, stop, T1, 15m runner trail, day P&L, loss lock)
3. Real 1-minute Groww session bar VWAP, +/-1SD/2SD, DPOC/DVAH/DVAL (no fake 250-lot fallback)
4. Prior-day structure levels (PDH, PDL, PDC, prior POC/VAH/VAL, Wednesday weekly open)
5. Groww option quality checks (BS IV, delta, gamma, theta, moneyness, Tuesday expiry theta warning) + last-valid OC cache
6. Monthly futures rollover auto-detection before expiry (e.g. Dec 29 -> NIFTY27JANFUT)
7. Global Pulse (Nasdaq/VIX/USDINR) strictly display-only context (zero veto weight)
8. Hard account risk guardrails (-60 pts daily max loss, max 4 trades/day) + optional rupee capital 1% lot sizing
9. Automatic trade journaling to trade_journal.csv + trade_journal_report.html on trade close

v4 confirmed edges wired:
- Edge 1: Shallow PDH/PDL SFP stop-hunt fade (0-40 pts, <=4 bars) + hard >40-pt fade veto on 5m
- Edge 2: Prior Month High/Low (PMH/PML) HTF SFP edge (with 60m >40-pt wick snap-back allowed)
- Edge 3: Asymmetric Gap Playbook (small/med gap-up fade days 4-27 skipping days 28-3 SIP bid, small/med gap-down cont short, panic -0.5% to -1.0% bounce)
- Edge 4: Initial Balance (IB) width regime filter (Wide >0.85x ATR never fade, Normal standard, Narrow <0.45x ATR require extra OI/absorption confirm)
- Edge 5: India VIX & VRP regime switch (<12 compression, 12-16 balanced ORB, >16 wider stops/sweep, >18 or VRP<0 uncapped runner, first-30m Spot DN + VIX UP warning)
- Edge 6: Tuesday weekly expiry afternoon gamma-blast mode (lift 2:24 PM absorption exit when 9:15-13:30 range breaks with wall OI unwinding)
- Edge 7: Gamma-weighted walls (Gamma x OI) + ATM straddle +/-0.5SD and +/-1SD implied range + 25D Put-Call IV skew
- Edge 8: Time-of-day microstructure (9:15-10:15 high-priority, 11:15-14:15 strict midday chop, no naked shorts past 15:15) + monthly T-3 short drift flag
- Edge 9: AMT Poor High/Low magnets + 1.8x-volume pin-bar absorption proxy at walls
- Telemetry: 3-minute snapshots logged to live_metrics_log.jsonl for future calibration
"""
import argparse
import calendar
import datetime
import json
import math
import os
import re
import sys
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import journal  # noqa: E402
try:
    import gocharting_feed  # noqa: E402
except Exception:
    gocharting_feed = None

HDR = {"User-Agent": "Mozilla/5.0"}
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
STATE_FILE = os.path.join(SCRIPT_DIR, "live_state.json")
RISK_CONFIG_FILE = os.path.join(SCRIPT_DIR, "risk_config.json")
METRICS_LOG_FILE = os.path.join(SCRIPT_DIR, "live_metrics_log.jsonl")
ENGINE_VERSION = "v4"
RISK_FREE_RATE = 0.065

MONTH_CODES = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]

DEFAULT_RISK_CONFIG = {
    "max_daily_loss_pts": 60.0,
    "max_trades_per_day": 4,
    "min_rr": 1.5,
    "capital_inr": None,
    "risk_per_trade_pct": 1.0,
    "lot_size": 65,
}

TOP10 = [
    ("HDFCBANK.NS", "HDFCBANK", 11.5),
    ("RELIANCE.NS", "RELIANCE", 9.2),
    ("ICICIBANK.NS", "ICICIBANK", 8.5),
    ("INFY.NS", "INFY", 6.2),
    ("BHARTIARTL.NS", "BHARTIARTL", 4.3),
    ("LT.NS", "LT", 4.1),
    ("ITC.NS", "ITC", 4.0),
    ("TCS.NS", "TCS", 3.9),
    ("SBIN.NS", "SBIN", 3.3),
    ("AXISBANK.NS", "AXISBANK", 3.1),
]


def get_json(url, timeout=8):
    req = urllib.request.Request(url, headers=HDR)
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode())


def nearest_wall(price, step=100):
    lower = int(price // step) * step
    upper = lower + step
    return lower, round(price - lower, 1), upper, round(upper - price, 1)


# ---------------------------------------------------------------------------
# Risk Config & Position Sizing
# ---------------------------------------------------------------------------

def load_risk_config(path=RISK_CONFIG_FILE):
    cfg = dict(DEFAULT_RISK_CONFIG)
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                cfg.update(data)
        except Exception:
            pass
    return cfg


def save_risk_config(cfg, path=RISK_CONFIG_FILE):
    merged = dict(DEFAULT_RISK_CONFIG)
    merged.update(cfg)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(merged, f, indent=2)
    return merged


def calculate_position_size(
    stop_pts,
    capital_inr=None,
    risk_pct=1.0,
    lot_size=65,
    option_ltp=None,
    option_delta=0.55,
):
    stop_pts = max(float(stop_pts or 0.0), 0.1)
    lot_size = int(lot_size or 65)
    risk_pct = float(risk_pct or 1.0)
    fut_risk_per_lot = round(stop_pts * lot_size, 2)
    opt_delta_abs = max(min(abs(float(option_delta or 0.55)), 1.0), 0.15)
    est_opt_stop_pts = round(stop_pts * opt_delta_abs, 2)
    opt_risk_per_lot = round(est_opt_stop_pts * lot_size, 2)
    opt_lot_cost = round(float(option_ltp) * lot_size, 2) if option_ltp and option_ltp > 0 else None

    out = {
        "capital_configured": capital_inr is not None and float(capital_inr) > 0,
        "capital_inr": float(capital_inr) if capital_inr else None,
        "risk_per_trade_pct": risk_pct,
        "max_risk_inr": None,
        "stop_pts": round(stop_pts, 2),
        "lot_size": lot_size,
        "futures": {
            "risk_per_lot_inr": int(round(fut_risk_per_lot)),
            "recommended_lots": None,
        },
        "options": {
            "assumed_delta": round(opt_delta_abs, 2),
            "est_option_stop_pts": est_opt_stop_pts,
            "risk_per_lot_inr": int(round(opt_risk_per_lot)),
            "lot_cost_inr": int(round(opt_lot_cost)) if opt_lot_cost else None,
            "recommended_lots": None,
            "max_affordable_lots": None,
        },
    }

    if out["capital_configured"]:
        cap = float(capital_inr)
        max_risk = round(cap * (risk_pct / 100.0), 2)
        out["max_risk_inr"] = int(round(max_risk))
        out["futures"]["recommended_lots"] = int(math.floor(max_risk / fut_risk_per_lot)) if fut_risk_per_lot > 0 else 0
        opt_by_risk = int(math.floor(max_risk / opt_risk_per_lot)) if opt_risk_per_lot > 0 else 0
        if opt_lot_cost and opt_lot_cost > 0:
            max_aff = int(math.floor(cap / opt_lot_cost))
            out["options"]["max_affordable_lots"] = max_aff
            out["options"]["recommended_lots"] = min(opt_by_risk, max_aff)
        else:
            out["options"]["recommended_lots"] = opt_by_risk
    return out


# ---------------------------------------------------------------------------
# Black-Scholes IV, Delta, Theta & Option Quality Checks
# ---------------------------------------------------------------------------

def _norm_cdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_pdf(x):
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def bs_price(spot, strike, t_years, r, sigma, side):
    if t_years <= 0 or sigma <= 0 or spot <= 0 or strike <= 0:
        return max(spot - strike, 0.0) if side == "CE" else max(strike - spot, 0.0)
    sqrt_t = math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (r + 0.5 * sigma * sigma) * t_years) / (sigma * sqrt_t)
    d2 = d1 - sigma * sqrt_t
    if side == "CE":
        return spot * _norm_cdf(d1) - strike * math.exp(-r * t_years) * _norm_cdf(d2)
    return strike * math.exp(-r * t_years) * _norm_cdf(-d2) - spot * _norm_cdf(-d1)


def implied_volatility(spot, strike, t_years, r, market_price, side):
    if market_price <= 0 or spot <= 0 or strike <= 0 or t_years <= 0:
        return None
    intrinsic = max(spot - strike * math.exp(-r * t_years), 0.0) if side == "CE" else max(strike * math.exp(-r * t_years) - spot, 0.0)
    if market_price <= intrinsic + 0.05:
        return 0.05
    lo, hi = 0.01, 3.0
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        px = bs_price(spot, strike, t_years, r, mid, side)
        if abs(px - market_price) < 1e-4:
            return mid
        if px < market_price:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def bs_gamma(spot, strike, t_years, r, sigma):
    if t_years <= 0 or not sigma or sigma <= 0 or spot <= 0 or strike <= 0:
        return 0.0
    sqrt_t = math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (r + 0.5 * sigma * sigma) * t_years) / (sigma * sqrt_t)
    return _norm_pdf(d1) / (spot * sigma * sqrt_t)


def bs_greeks(spot, strike, t_years, r, sigma, side):
    if t_years <= 0 or not sigma or sigma <= 0 or spot <= 0 or strike <= 0:
        delta = (1.0 if spot > strike else 0.0) if side == "CE" else (-1.0 if spot < strike else 0.0)
        return {"delta": round(delta, 3), "gamma": 0.0, "theta_per_day": 0.0}
    sqrt_t = math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (r + 0.5 * sigma * sigma) * t_years) / (sigma * sqrt_t)
    d2 = d1 - sigma * sqrt_t
    pdf_d1 = _norm_pdf(d1)
    gamma = pdf_d1 / (spot * sigma * sqrt_t)
    if side == "CE":
        delta = _norm_cdf(d1)
        theta_yr = -(spot * pdf_d1 * sigma) / (2.0 * sqrt_t) - r * strike * math.exp(-r * t_years) * _norm_cdf(d2)
    else:
        delta = _norm_cdf(d1) - 1.0
        theta_yr = -(spot * pdf_d1 * sigma) / (2.0 * sqrt_t) + r * strike * math.exp(-r * t_years) * _norm_cdf(-d2)
    return {
        "delta": round(delta, 3),
        "gamma": round(gamma, 6),
        "theta_per_day": round(theta_yr / 365.0, 2),
    }


def evaluate_option_quality(spot, strike, side, ltp, expiry_str, now, india_vix=None):
    warnings = []
    intrinsic = max(spot - strike, 0.0) if side == "CE" else max(strike - spot, 0.0)
    extrinsic = max(ltp - intrinsic, 0.0) if ltp > 0 else 0.0
    extrinsic_pct = round((extrinsic / ltp) * 100.0, 1) if ltp > 0 else 0.0
    if intrinsic > 0:
        moneyness = "ITM"
    elif abs(spot - strike) <= 25:
        moneyness = "ATM"
    else:
        moneyness = "OTM"

    dte_days = None
    is_expiry_day = False
    is_tuesday_expiry = False
    t_years = 1.0 / 365.0
    if expiry_str:
        try:
            exp_date = datetime.date.fromisoformat(expiry_str)
            exp_dt = datetime.datetime(exp_date.year, exp_date.month, exp_date.day, 15, 30, tzinfo=IST)
            hours_left = max((exp_dt - now).total_seconds() / 3600.0, 0.25)
            dte_days = round(hours_left / 24.0, 2)
            t_years = max(hours_left / (365.0 * 24.0), 1.0 / (365.0 * 24.0))
            is_expiry_day = (now.date() == exp_date)
            is_tuesday_expiry = (exp_date.weekday() == 1)
            if is_expiry_day or hours_left <= 28.0:
                warnings.append(
                    f"TUESDAY_EXPIRY_THETA_WARNING ({dte_days:.2f}d to {expiry_str} expiry; extrinsic {extrinsic_pct:.0f}%)"
                    if is_tuesday_expiry
                    else f"EXPIRY_THETA_WARNING ({dte_days:.2f}d to {expiry_str})"
                )
        except Exception:
            pass

    iv = implied_volatility(spot, strike, t_years, RISK_FREE_RATE, ltp, side) if ltp > 0 else None
    iv_pct = round(iv * 100.0, 2) if iv is not None else None
    greeks = bs_greeks(spot, strike, t_years, RISK_FREE_RATE, iv, side) if iv is not None else {"delta": None, "theta_per_day": None}

    if ltp <= 0:
        warnings.append("ZERO_OR_STALE_LTP")
    if iv_pct is not None:
        if iv_pct >= 22.0 or (india_vix and india_vix > 0 and iv_pct >= max(18.0, india_vix * 1.45)):
            warnings.append(f"HIGH_IV_WARNING (IV {iv_pct:.1f}%)")
    if greeks["delta"] is not None and abs(greeks["delta"]) < 0.45:
        warnings.append(f"LOW_DELTA_WARNING (delta {greeks['delta']:+.2f})")
    if moneyness == "OTM":
        warnings.append(f"OTM_STRIKE_WARNING (spot {spot:.1f} vs strike {strike})")

    if "ZERO_OR_STALE_LTP" in warnings or len(warnings) >= 2:
        grade = "AVOID"
    elif len(warnings) == 1:
        grade = "CAUTION"
    else:
        grade = "GOOD"

    return {
        "moneyness": moneyness,
        "intrinsic": round(intrinsic, 2),
        "extrinsic": round(extrinsic, 2),
        "extrinsic_pct": extrinsic_pct,
        "dte_days": dte_days,
        "is_expiry_day": is_expiry_day,
        "iv_pct": iv_pct,
        "delta": greeks["delta"],
        "theta_per_day": greeks["theta_per_day"],
        "quality_grade": grade,
        "quality_warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Futures Rollover Detection
# ---------------------------------------------------------------------------

def _last_tuesday_of_month(year, month):
    last_day = calendar.monthrange(year, month)[1]
    d = datetime.date(year, month, last_day)
    while d.weekday() != 1:  # Tuesday
        d -= datetime.timedelta(days=1)
    return d


def parse_futures_symbol(symbol):
    m = re.match(r"^NIFTY(\d{2})([A-Z]{3})FUT$", str(symbol or "").upper())
    if not m:
        return None
    yy = int(m.group(1))
    mon_str = m.group(2)
    if mon_str not in MONTH_CODES:
        return None
    return 2000 + yy, MONTH_CODES.index(mon_str) + 1


def format_futures_symbol(year, month):
    return f"NIFTY{year % 100:02d}{MONTH_CODES[month - 1]}FUT"


def next_month_futures_symbol(symbol):
    parsed = parse_futures_symbol(symbol)
    if not parsed:
        return None
    y, m = parsed
    if m == 12:
        return format_futures_symbol(y + 1, 1)
    return format_futures_symbol(y, m + 1)


def current_month_futures_symbol(now):
    return format_futures_symbol(now.year, now.month)


def resolve_monthly_expiry(year, month, expiry_dates=None):
    if expiry_dates:
        ym_prefix = f"{year:04d}-{month:02d}-"
        matching = sorted(d for d in expiry_dates if str(d).startswith(ym_prefix))
        if matching:
            try:
                return datetime.date.fromisoformat(matching[-1])
            except Exception:
                pass
    return _last_tuesday_of_month(year, month)


def detect_futures_rollover(symbol, curr_fq, now, next_fq=None, expiry_dates=None, auto_mode=False):
    parsed = parse_futures_symbol(symbol)
    if not parsed:
        return {
            "active_symbol": symbol,
            "current_month_symbol": symbol,
            "next_month_symbol": None,
            "expiry_date": None,
            "days_to_expiry": None,
            "current_oi": float((curr_fq or {}).get("openInterest") or 0),
            "next_oi": None,
            "rollover_ratio": None,
            "rollover_recommended": False,
            "auto_rolled": False,
            "rollover_alert": None,
        }

    y, m = parsed
    exp_date = resolve_monthly_expiry(y, m, expiry_dates=expiry_dates)
    days_to_exp = (exp_date - now.date()).days
    next_sym = next_month_futures_symbol(symbol)
    curr_oi = float((curr_fq or {}).get("openInterest") or 0)
    next_oi = float((next_fq or {}).get("openInterest") or 0) if next_fq else None
    ratio = round(next_oi / curr_oi, 3) if (next_oi is not None and curr_oi > 0) else None

    oi_flipped = (next_oi is not None and next_oi > curr_oi and next_oi > 0)
    near_expiry = days_to_exp <= 3
    rollover_rec = bool(near_expiry or oi_flipped)

    alert = None
    if oi_flipped:
        alert = f"FUTURES_ROLLOVER_REQUIRED: {next_sym} OI ({int(next_oi)}) > {symbol} OI ({int(curr_oi)})"
    elif near_expiry:
        alert = f"FUTURES_ROLLOVER_DUE: {symbol} expires {exp_date.isoformat()} ({days_to_exp}d left); switch to {next_sym}"
    elif days_to_exp <= 5 or (ratio is not None and ratio >= 0.4):
        alert = f"FUTURES_ROLLOVER_WATCH: {symbol} expires {exp_date.isoformat()} ({days_to_exp}d left, next/curr OI {ratio})"

    active_sym = next_sym if (auto_mode and rollover_rec and next_sym and next_fq) else symbol
    return {
        "active_symbol": active_sym,
        "current_month_symbol": symbol,
        "next_month_symbol": next_sym,
        "expiry_date": exp_date.isoformat(),
        "days_to_expiry": days_to_exp,
        "current_oi": curr_oi,
        "next_oi": next_oi,
        "rollover_ratio": ratio,
        "rollover_recommended": rollover_rec,
        "auto_rolled": active_sym != symbol,
        "rollover_alert": alert,
    }


# ---------------------------------------------------------------------------
# Market Data Fetchers & Institutional Computations
# ---------------------------------------------------------------------------

def fetch_yahoo(sym):
    try:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?interval=1m&range=1d"
        d = get_json(url, timeout=6)
        res = d["chart"]["result"][0]
        m = res["meta"]
        p = float(m["regularMarketPrice"])
        pc = float(m.get("previousClose") or m.get("chartPreviousClose") or p)
        pct = round((p - pc) / pc * 100, 2) if pc else 0.0

        day_open = None
        first_30m_pct = None
        timestamps = res.get("timestamp") or []
        quote = ((res.get("indicators") or {}).get("quote") or [{}])[0]
        opens = quote.get("open") or []
        closes = quote.get("close") or []
        if timestamps and closes:
            valid_open = next((float(o) for o in opens if o is not None and o > 0), None)
            if valid_open is not None:
                day_open = round(valid_open, 2)
            # First-30m change (09:15 to 09:45 IST) for Spot vs VIX divergence (Edge 5)
            f30_closes = []
            for ts, cl in zip(timestamps, closes):
                if cl is None or cl <= 0:
                    continue
                hhmm = datetime.datetime.fromtimestamp(ts, IST).strftime("%H:%M")
                if "09:15" <= hhmm <= "09:45":
                    f30_closes.append(float(cl))
            if day_open and f30_closes:
                first_30m_pct = round((f30_closes[-1] - day_open) / day_open * 100.0, 2)

        return sym, {
            "price": round(p, 2),
            "pct": pct,
            "open": day_open,
            "prev_close": round(pc, 2),
            "first_30m_pct": first_30m_pct,
        }
    except Exception:
        return sym, None


def fetch_yahoo_daily_history(sym="^NSEI", range_str="3mo"):
    """Fetch daily OHLC bars from Yahoo for 14d ATR, 20d RV, and Prior Month High/Low (PMH/PML)."""
    try:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?interval=1d&range={range_str}"
        d = get_json(url, timeout=8)
        res = d["chart"]["result"][0]
        timestamps = res.get("timestamp") or []
        quote = ((res.get("indicators") or {}).get("quote") or [{}])[0]
        opens = quote.get("open") or []
        highs = quote.get("high") or []
        lows = quote.get("low") or []
        closes = quote.get("close") or []
        bars = []
        for ts, o, h, l, c in zip(timestamps, opens, highs, lows, closes):
            if None in (o, h, l, c) or c <= 0:
                continue
            dt = datetime.datetime.fromtimestamp(ts, IST).strftime("%Y-%m-%d")
            bars.append({
                "date": dt,
                "open": round(float(o), 2),
                "high": round(float(h), 2),
                "low": round(float(l), 2),
                "close": round(float(c), 2),
            })
        return bars
    except Exception:
        return []


def fetch_futures_quote(symbol):
    return get_json(f"https://groww.in/v1/api/stocks_fo_data/v1/tr_live_prices/exchange/NSE/segment/FNO/{symbol}/latest", timeout=8)


def fetch_groww_candles(symbol, range_kind="daily", interval_min=1):
    try:
        url = (
            f"https://groww.in/v1/api/stocks_fo_data/v1/charting_service/chart/"
            f"exchange/NSE/segment/FNO/{symbol}/{range_kind}?intervalInMinutes={interval_min}"
        )
        d = get_json(url, timeout=8)
        return d.get("candles") or []
    except Exception:
        return []


def fetch_option_chain_raw():
    try:
        return get_json("https://groww.in/v1/api/option_chain_service/v1/option_chain/nifty", timeout=8)
    except Exception:
        return None


def compute_option_chain_v4_metrics(chains, ref_price, expiry_str, now, prev_oc=None):
    """Edge 7: Gamma-weighted walls (Gamma x OI), ATM straddle +/-0.5SD and +/-1SD implied range, and 25D IV skew."""
    t_years = 1.0 / 365.0
    if expiry_str:
        try:
            exp_date = datetime.date.fromisoformat(expiry_str)
            exp_dt = datetime.datetime(exp_date.year, exp_date.month, exp_date.day, 15, 30, tzinfo=IST)
            hours_left = max((exp_dt - now).total_seconds() / 3600.0, 0.25)
            t_years = max(hours_left / (365.0 * 24.0), 1.0 / (365.0 * 24.0))
        except Exception:
            pass

    atm_50 = int(round(ref_price / 50.0) * 50)
    atm_100 = int(round(ref_price / 100.0) * 100)
    by_strike = {}
    for row in chains:
        sp = int(round((row.get("strikePrice") or 0) / 100.0))
        if sp > 0:
            by_strike[sp] = row

    # ATM straddle implied move (+/-0.5SD and +/-1SD)
    atm_row = by_strike.get(atm_50) or by_strike.get(atm_100) or {}
    atm_ce_ltp = float((atm_row.get("callOption") or {}).get("ltp") or 0.0)
    atm_pe_ltp = float((atm_row.get("putOption") or {}).get("ltp") or 0.0)
    atm_straddle_px = round(atm_ce_ltp + atm_pe_ltp, 2) if (atm_ce_ltp > 0 and atm_pe_ltp > 0) else None
    implied_move_pct = round((atm_straddle_px / ref_price) * 100.0, 2) if (atm_straddle_px and ref_price > 0) else None
    straddle_range = None
    if atm_straddle_px is not None:
        straddle_range = {
            "atm_strike": atm_50 if atm_50 in by_strike else atm_100,
            "atm_ce_ltp": round(atm_ce_ltp, 2),
            "atm_pe_ltp": round(atm_pe_ltp, 2),
            "atm_straddle_px": atm_straddle_px,
            "implied_move_pct": implied_move_pct,
            "plus_05sd": round(ref_price + 0.5 * atm_straddle_px, 1),
            "minus_05sd": round(ref_price - 0.5 * atm_straddle_px, 1),
            "plus_1sd": round(ref_price + atm_straddle_px, 1),
            "minus_1sd": round(ref_price - atm_straddle_px, 1),
        }

    # Scan strikes within +/-1000 pts for Gamma x OI walls and 25D Put-Call IV skew
    call_gamma_candidates = []
    put_gamma_candidates = []
    best_25d_call = None  # (abs(delta - 0.25), strike, iv_pct, delta)
    best_25d_put = None   # (abs(delta + 0.25), strike, iv_pct, delta)

    for sp, row in sorted(by_strike.items()):
        if abs(sp - ref_price) > 1000:
            continue
        ce = row.get("callOption") or {}
        pe = row.get("putOption") or {}
        ce_ltp = float(ce.get("ltp") or 0.0)
        pe_ltp = float(pe.get("ltp") or 0.0)
        ce_oi = int(ce.get("openInterest") or 0)
        pe_oi = int(pe.get("openInterest") or 0)
        p_row = (prev_oc or {}).get(str(sp), {})
        ce_3m = ce_oi - int(p_row.get("ce_oi", ce_oi))
        pe_3m = pe_oi - int(p_row.get("pe_oi", pe_oi))

        if ce_ltp > 0:
            ce_iv = implied_volatility(ref_price, sp, t_years, RISK_FREE_RATE, ce_ltp, "CE")
            if ce_iv is not None:
                ce_g = bs_greeks(ref_price, sp, t_years, RISK_FREE_RATE, ce_iv, "CE")
                gamma_oi = round(ce_g["gamma"] * ce_oi, 4)
                if sp >= atm_50 and ce_oi > 0:
                    call_gamma_candidates.append({
                        "strike": sp,
                        "ce_oi": ce_oi,
                        "ce_3m": ce_3m,
                        "gamma": ce_g["gamma"],
                        "gamma_oi": gamma_oi,
                    })
                if sp >= ref_price and ce_g["delta"] is not None:
                    diff = abs(ce_g["delta"] - 0.25)
                    if best_25d_call is None or diff < best_25d_call[0]:
                        best_25d_call = (diff, sp, round(ce_iv * 100.0, 2), ce_g["delta"])

        if pe_ltp > 0:
            pe_iv = implied_volatility(ref_price, sp, t_years, RISK_FREE_RATE, pe_ltp, "PE")
            if pe_iv is not None:
                pe_g = bs_greeks(ref_price, sp, t_years, RISK_FREE_RATE, pe_iv, "PE")
                gamma_oi = round(pe_g["gamma"] * pe_oi, 4)
                if sp <= atm_50 and pe_oi > 0:
                    put_gamma_candidates.append({
                        "strike": sp,
                        "pe_oi": pe_oi,
                        "pe_3m": pe_3m,
                        "gamma": pe_g["gamma"],
                        "gamma_oi": gamma_oi,
                    })
                if sp <= ref_price and pe_g["delta"] is not None:
                    diff = abs(pe_g["delta"] + 0.25)
                    if best_25d_put is None or diff < best_25d_put[0]:
                        best_25d_put = (diff, sp, round(pe_iv * 100.0, 2), pe_g["delta"])

    call_gw = max(call_gamma_candidates, key=lambda x: x["gamma_oi"]) if call_gamma_candidates else None
    put_gw = max(put_gamma_candidates, key=lambda x: x["gamma_oi"]) if put_gamma_candidates else None

    skew_25d = None
    if best_25d_call and best_25d_put:
        skew_pts = round(best_25d_put[2] - best_25d_call[2], 2)
        if skew_pts >= 2.0:
            skew_regime = "PUT_SKEW_HEDGING"
        elif skew_pts <= -2.0:
            skew_regime = "CALL_SKEW_GREED"
        else:
            skew_regime = "BALANCED_SKEW"
        skew_25d = {
            "call_25d_strike": best_25d_call[1],
            "call_25d_iv_pct": best_25d_call[2],
            "call_25d_delta": best_25d_call[3],
            "put_25d_strike": best_25d_put[1],
            "put_25d_iv_pct": best_25d_put[2],
            "put_25d_delta": best_25d_put[3],
            "skew_25d_pts": skew_pts,
            "skew_regime": skew_regime,
        }

    return {
        "call_gamma_wall": call_gw["strike"] if call_gw else None,
        "call_gamma_wall_oi": call_gw["ce_oi"] if call_gw else None,
        "call_gamma_wall_gex": call_gw["gamma_oi"] if call_gw else None,
        "call_gamma_wall_3m": call_gw["ce_3m"] if call_gw else 0,
        "put_gamma_wall": put_gw["strike"] if put_gw else None,
        "put_gamma_wall_oi": put_gw["pe_oi"] if put_gw else None,
        "put_gamma_wall_gex": put_gw["gamma_oi"] if put_gw else None,
        "put_gamma_wall_3m": put_gw["pe_3m"] if put_gw else 0,
        "straddle_range": straddle_range,
        "skew_25d": skew_25d,
    }


def parse_option_chain(raw_data, spot_price, fut_price, prev_oc, now, india_vix=None):
    """Parse Groww option chain using Spot (^NSEI) for strikes, ATM PCR, Gamma x OI walls, straddle range & 25D skew."""
    if not raw_data:
        return None, prev_oc, []
    oc_root = raw_data.get("optionChain") or {}
    chains = oc_root.get("optionChains") or []
    exp_dto = oc_root.get("expiryDetailsDto") or {}
    expiry_dates = exp_dto.get("expiryDates") or []
    if not chains:
        return None, prev_oc, expiry_dates

    use_spot = spot_price is not None and spot_price > 0
    ref_price = float(spot_price) if use_spot else float(fut_price)
    pricing_ref = "SPOT" if use_spot else "FUTURES_FALLBACK"
    atm = int(round(ref_price / 100.0) * 100)

    strikes_map = {}
    all_oi_map = {}
    total_nonzero_oi = 0
    for row in chains:
        sp_raw = row.get("strikePrice") or 0
        sp = int(round(sp_raw / 100.0))
        if abs(sp - atm) <= 600:
            ce = row.get("callOption") or {}
            pe = row.get("putOption") or {}
            ce_oi = int(ce.get("openInterest") or 0)
            pe_oi = int(pe.get("openInterest") or 0)
            ce_prev = int(ce.get("prevOpenInterest") or ce_oi)
            pe_prev = int(pe.get("prevOpenInterest") or pe_oi)
            p_row = (prev_oc or {}).get(str(sp), {})
            ce_3m = ce_oi - int(p_row.get("ce_oi", ce_oi))
            pe_3m = pe_oi - int(p_row.get("pe_oi", pe_oi))
            entry = {
                "strike": sp,
                "ce_oi": ce_oi,
                "ce_day_chg": ce_oi - ce_prev,
                "ce_3m": ce_3m,
                "pe_oi": pe_oi,
                "pe_day_chg": pe_oi - pe_prev,
                "pe_3m": pe_3m,
            }
            all_oi_map[str(sp)] = entry
            if abs(sp - atm) <= 300 and sp % 100 == 0:
                total_nonzero_oi += ce_oi + pe_oi
                strikes_map[str(sp)] = entry

    # Treat blank Groww ticks (all-zero OI) as invalid so caller uses last-valid cache
    if not strikes_map or total_nonzero_oi <= 0:
        return None, prev_oc, expiry_dates

    rows = sorted(strikes_map.values(), key=lambda x: x["strike"])
    above = [r for r in rows if r["strike"] >= atm]
    below = [r for r in rows if r["strike"] <= atm]
    call_wall = max(above, key=lambda r: r["ce_oi"]) if above else max(rows, key=lambda r: r["ce_oi"])
    put_wall = max(below, key=lambda r: r["pe_oi"]) if below else max(rows, key=lambda r: r["pe_oi"])

    near = [r for r in rows if abs(r["strike"] - atm) <= 200]
    tot_ce = sum(r["ce_oi"] for r in near)
    tot_pe = sum(r["pe_oi"] for r in near)
    pcr = round(tot_pe / tot_ce, 2) if tot_ce > 0 else 0.0

    expiry = exp_dto.get("currentExpiry", "")
    lot_size = int(exp_dto.get("expiryLotSize") or 65)

    # Edge 7: Gamma-weighted walls, ATM straddle +/-0.5SD/1SD range, 25D skew
    v4_oc = compute_option_chain_v4_metrics(chains, ref_price, expiry, now, prev_oc=prev_oc)

    # 1-strike ITM relative to Spot (^NSEI)
    itm_ce_strike = int(math.floor((ref_price - 0.01) / 50.0) * 50)
    itm_pe_strike = int(math.ceil((ref_price + 0.01) / 50.0) * 50)
    by_strike = {int(round((r.get("strikePrice") or 0) / 100.0)): r for r in chains}

    def pack_opt(strike, side):
        row = by_strike.get(strike, {})
        obj = row.get("callOption" if side == "CE" else "putOption") or {}
        ltp_v = float(obj.get("ltp") or 0)
        qual = evaluate_option_quality(ref_price, strike, side, ltp_v, expiry, now, india_vix=india_vix)
        return {
            "name": obj.get("longDisplayName", f"NIFTY {strike} {side}"),
            "contract": obj.get("growwContractId", ""),
            "strike": strike,
            "side": side,
            "ltp": round(ltp_v, 2),
            "day_chg_pct": round(float(obj.get("dayChangePerc") or 0), 2),
            "lot_size": lot_size,
            "lot_cost_inr": int(round(ltp_v * lot_size)),
            **qual,
        }

    groww_options = {
        "expiry": expiry,
        "lot_size": lot_size,
        "pricing_ref": pricing_ref,
        "ref_price": round(ref_price, 2),
        "long_pick": pack_opt(itm_ce_strike, "CE"),
        "short_pick": pack_opt(itm_pe_strike, "PE"),
    }

    oc_summary = {
        "stale_cache": False,
        "pricing_ref": pricing_ref,
        "ref_price": round(ref_price, 2),
        "groww_options": groww_options,
        "atm": atm,
        "pcr_atm_zone": pcr,
        "call_wall": call_wall["strike"],
        "call_wall_oi": call_wall["ce_oi"],
        "call_wall_3m": call_wall["ce_3m"],
        "call_wall_day_chg": call_wall["ce_day_chg"],
        "put_wall": put_wall["strike"],
        "put_wall_oi": put_wall["pe_oi"],
        "put_wall_3m": put_wall["pe_3m"],
        "put_wall_day_chg": put_wall["pe_day_chg"],
        "gamma_walls": {
            "call_gamma_wall": v4_oc["call_gamma_wall"],
            "call_gamma_wall_oi": v4_oc["call_gamma_wall_oi"],
            "call_gamma_wall_gex": v4_oc["call_gamma_wall_gex"],
            "call_gamma_wall_3m": v4_oc["call_gamma_wall_3m"],
            "put_gamma_wall": v4_oc["put_gamma_wall"],
            "put_gamma_wall_oi": v4_oc["put_gamma_wall_oi"],
            "put_gamma_wall_gex": v4_oc["put_gamma_wall_gex"],
            "put_gamma_wall_3m": v4_oc["put_gamma_wall_3m"],
        },
        "straddle_range": v4_oc["straddle_range"],
        "skew_25d": v4_oc["skew_25d"],
        "key_strikes": [r for r in rows if abs(r["strike"] - atm) <= 100],
    }
    return oc_summary, all_oi_map, expiry_dates


def _extract_bar_volumes(bars):
    """Convert Groww cumulative session volume to per-bar delta volume cleanly."""
    vols = [float(b[5] or 0) for b in bars]
    if not vols:
        return []
    # Groww FNO candles report cumulative intraday volume (monotonically non-decreasing).
    is_cumulative = len(vols) >= 3 and all(vols[i] <= vols[i + 1] for i in range(len(vols) - 1)) and vols[-1] > vols[0]
    if not is_cumulative:
        return [max(v, 0.0) for v in vols]
    deltas = [max(vols[0], 0.0)]
    for i in range(1, len(vols)):
        deltas.append(max(vols[i] - vols[i - 1], 0.0))
    return deltas


def _compute_value_area(buckets, value_area_pct=0.70):
    if not buckets:
        return None, None, None
    sorted_levels = sorted(buckets.keys())
    poc = max(buckets.items(), key=lambda kv: kv[1])[0]
    total_v = sum(buckets.values())
    if total_v <= 0:
        return poc, poc, poc
    target = total_v * value_area_pct
    poc_idx = sorted_levels.index(poc)
    lo_idx = poc_idx
    hi_idx = poc_idx
    cum = buckets[poc]
    while cum < target and (lo_idx > 0 or hi_idx < len(sorted_levels) - 1):
        up_v = buckets[sorted_levels[hi_idx + 1]] if hi_idx + 1 < len(sorted_levels) else -1.0
        dn_v = buckets[sorted_levels[lo_idx - 1]] if lo_idx - 1 >= 0 else -1.0
        if up_v >= dn_v and hi_idx + 1 < len(sorted_levels):
            hi_idx += 1
            cum += up_v
        elif lo_idx - 1 >= 0:
            lo_idx -= 1
            cum += dn_v
        else:
            break
    return poc, sorted_levels[hi_idx], sorted_levels[lo_idx]


def compute_vwap_from_1m_bars(candles, target_date=None):
    """Compute true session VWAP, +/-1SD/2SD, DPOC/DVAH/DVAL from real 1m OHLCV bars."""
    if not candles:
        return None, []
    by_day = {}
    for c in candles:
        if len(c) < 6:
            continue
        day = datetime.datetime.fromtimestamp(c[0], IST).strftime("%Y-%m-%d")
        by_day.setdefault(day, []).append(c)
    if not by_day:
        return None, []

    chosen_day = target_date if target_date in by_day else sorted(by_day.keys())[-1]
    day_bars = sorted(by_day[chosen_day], key=lambda x: x[0])
    bar_vols = _extract_bar_volumes(day_bars)

    total_pv = 0.0
    total_v = 0.0
    buckets = {}
    pts = []
    bars_used = 0
    for bar, dv in zip(day_bars, bar_vols):
        hi, lo, cl = float(bar[2] or 0), float(bar[3] or 0), float(bar[4] or 0)
        if cl <= 0 or dv <= 0:
            continue
        tp = (hi + lo + cl) / 3.0 if (hi > 0 and lo > 0) else cl
        total_pv += tp * dv
        total_v += dv
        pts.append((tp, dv))
        b = int(round(tp / 10.0) * 10)
        buckets[b] = buckets.get(b, 0.0) + dv
        bars_used += 1

    if total_v <= 0 or bars_used == 0:
        return None, day_bars

    vwap = total_pv / total_v
    var = sum(dv * ((tp - vwap) ** 2) for tp, dv in pts) / total_v
    sd = math.sqrt(var)
    dpoc, dvah, dval = _compute_value_area(buckets)
    return {
        "source": "groww_1m_bars",
        "session_date": chosen_day,
        "bars_used": bars_used,
        "total_volume": int(round(total_v)),
        "vwap": round(vwap, 1),
        "sd": round(sd, 1),
        "plus_1sd": round(vwap + sd, 1),
        "minus_1sd": round(vwap - sd, 1),
        "plus_2sd": round(vwap + 2 * sd, 1),
        "minus_2sd": round(vwap - 2 * sd, 1),
        "dpoc": dpoc,
        "dvah": dvah,
        "dval": dval,
    }, day_bars


def compute_vwap_from_snapshots(history):
    """Fallback VWAP using ONLY real positive snapshot dvol (no fake 250-lot fallback)."""
    if not history:
        return None
    total_pv = 0.0
    total_v = 0.0
    buckets = {}
    pts = []
    bars_used = 0
    for h in history:
        p = float(h.get("ltp") or 0)
        dv = float(h.get("dvol") or 0)
        if p <= 0 or dv <= 0:
            continue
        total_pv += p * dv
        total_v += dv
        pts.append((p, dv))
        b = int(round(p / 10.0) * 10)
        buckets[b] = buckets.get(b, 0.0) + dv
        bars_used += 1
    if total_v <= 0 or bars_used == 0:
        return None
    vwap = total_pv / total_v
    var = sum(dv * ((p - vwap) ** 2) for p, dv in pts) / total_v
    sd = math.sqrt(var)
    dpoc, dvah, dval = _compute_value_area(buckets)
    return {
        "source": "snapshot_fallback",
        "bars_used": bars_used,
        "total_volume": int(round(total_v)),
        "vwap": round(vwap, 1),
        "sd": round(sd, 1),
        "plus_1sd": round(vwap + sd, 1),
        "minus_1sd": round(vwap - sd, 1),
        "plus_2sd": round(vwap + 2 * sd, 1),
        "minus_2sd": round(vwap - 2 * sd, 1),
        "dpoc": dpoc,
        "dvah": dvah,
        "dval": dval,
    }


def compute_prior_structure(weekly_candles, today_str):
    """Compute PDH, PDL, PDC, prior POC/VAH/VAL, and Wednesday weekly open from 5m weekly candles."""
    if not weekly_candles:
        return None
    by_day = {}
    for c in weekly_candles:
        if len(c) < 6:
            continue
        day = datetime.datetime.fromtimestamp(c[0], IST).strftime("%Y-%m-%d")
        by_day.setdefault(day, []).append(c)
    if not by_day:
        return None

    sorted_days = sorted(by_day.keys())
    prior_candidates = [d for d in sorted_days if d < today_str]
    prior_day = prior_candidates[-1] if prior_candidates else sorted_days[-1]
    prior_bars = sorted(by_day[prior_day], key=lambda x: x[0])
    prior_vols = _extract_bar_volumes(prior_bars)

    pdh = round(max(float(b[2]) for b in prior_bars), 1)
    pdl = round(min(float(b[3]) for b in prior_bars), 1)
    pdc = round(float(prior_bars[-1][4]), 1)

    buckets = {}
    for b, dv in zip(prior_bars, prior_vols):
        if dv <= 0:
            continue
        tp = (float(b[2]) + float(b[3]) + float(b[4])) / 3.0
        lvl = int(round(tp / 10.0) * 10)
        buckets[lvl] = buckets.get(lvl, 0.0) + dv
    prior_poc, prior_vah, prior_val = _compute_value_area(buckets)

    wed_open = None
    wed_date = None
    for d in reversed(sorted_days):
        if d <= today_str and datetime.date.fromisoformat(d).weekday() == 2:
            w_bars = sorted(by_day[d], key=lambda x: x[0])
            wed_open = round(float(w_bars[0][1]), 1)
            wed_date = d
            break

    return {
        "prior_date": prior_day,
        "pdh": pdh,
        "pdl": pdl,
        "pdc": pdc,
        "prior_poc": prior_poc,
        "prior_vah": prior_vah,
        "prior_val": prior_val,
        "wednesday_weekly_open": wed_open,
        "wednesday_open_date": wed_date,
    }


def get_session_window(hhmm):
    """Edge 8: Time-of-day microstructure windows (strict midday chop 11:15-14:15, no naked shorts >=15:15)."""
    if "09:15" <= hhmm < "10:15":
        return {
            "name": "OPENING_DRIVE",
            "priority": "HIGH",
            "strict_chop_filter": False,
            "no_naked_shorts": False,
            "rule": "High-priority ORB/gap/SFP window; allow wider stops and press confirmed breakouts",
        }
    if "10:15" <= hhmm < "11:15":
        return {
            "name": "POST_IB_TRANSITION",
            "priority": "NORMAL",
            "strict_chop_filter": False,
            "no_naked_shorts": False,
            "rule": "IB complete at 10:15; evaluate IB width regime and first extension",
        }
    if "11:15" <= hhmm < "14:15":
        return {
            "name": "MIDDAY_CHOP",
            "priority": "LOW",
            "strict_chop_filter": True,
            "no_naked_shorts": False,
            "rule": "Strict midday chop filter (11:15-14:15): require >=7/10 breadth + OI + absorption/wall confirmation",
        }
    if "14:15" <= hhmm < "15:15":
        return {
            "name": "AFTERNOON_EXPANSION",
            "priority": "HIGH",
            "strict_chop_filter": False,
            "no_naked_shorts": False,
            "rule": "Watch 2:30 PM institutional covering & Tuesday expiry afternoon gamma-blast breakouts",
        }
    if "15:15" <= hhmm <= "15:30":
        return {
            "name": "CLOSING_NO_NAKED_SHORTS",
            "priority": "DEFENSIVE",
            "strict_chop_filter": False,
            "no_naked_shorts": True,
            "rule": "No new naked shorts past 15:15 IST (closing ramp +6.78 bps, t=3.22); trail runners tight",
        }
    return {
        "name": "OFF_HOURS",
        "priority": "NONE",
        "strict_chop_filter": False,
        "no_naked_shorts": False,
        "rule": "Market closed",
    }


# ---------------------------------------------------------------------------
# v4 Confirmed Edges (Edges 1-6, 8-9) & 3-Minute Telemetry Logger
# ---------------------------------------------------------------------------

def resample_bars(candles, period_min=5, target_date=None):
    """Resample Groww [ts, o, h, l, c, v] bars into period_min OHLCV bar dicts."""
    if not candles:
        return []
    by_day = {}
    for c in candles:
        if len(c) < 6:
            continue
        day = datetime.datetime.fromtimestamp(c[0], IST).strftime("%Y-%m-%d")
        if target_date and day != target_date:
            continue
        by_day.setdefault(day, []).append(c)

    out = []
    for day in sorted(by_day.keys()):
        day_bars = sorted(by_day[day], key=lambda x: x[0])
        vols = _extract_bar_volumes(day_bars)
        buckets = {}
        for bar, dv in zip(day_bars, vols):
            dt = datetime.datetime.fromtimestamp(bar[0], IST)
            hhmm = dt.strftime("%H:%M")
            if hhmm < "09:15" or hhmm > "15:30":
                continue
            mins_from_open = (dt.hour * 60 + dt.minute) - (9 * 60 + 15)
            b_idx = mins_from_open // period_min
            b_start_mins = (9 * 60 + 15) + b_idx * period_min
            b_hhmm = f"{b_start_mins // 60:02d}:{b_start_mins % 60:02d}"
            o, h, l, cl = float(bar[1]), float(bar[2]), float(bar[3]), float(bar[4])
            if cl <= 0:
                continue
            if b_idx not in buckets:
                buckets[b_idx] = {
                    "ts": int(bar[0]),
                    "date": day,
                    "hhmm": b_hhmm,
                    "open": o,
                    "high": h,
                    "low": l,
                    "close": cl,
                    "volume": float(dv),
                }
            else:
                cur = buckets[b_idx]
                cur["high"] = max(cur["high"], h)
                cur["low"] = min(cur["low"], l)
                cur["close"] = cl
                cur["volume"] += float(dv)
        for b_idx in sorted(buckets.keys()):
            b = buckets[b_idx]
            b["volume"] = round(b["volume"], 1)
            out.append(b)
    return out


def compute_daily_metrics_and_htf(daily_bars, today_str):
    """Compute strictly zero-lookahead 14d ATR, 20d Realized Vol (RV20), and Prior Month High/Low (PMH/PML)."""
    if not daily_bars:
        return {
            "atr_14": None,
            "rv_20_pct": None,
            "prev_close": None,
            "pmh": None,
            "pml": None,
            "prior_month": None,
        }
    prior = sorted([b for b in daily_bars if b["date"] < today_str], key=lambda x: x["date"])
    if not prior:
        return {
            "atr_14": None,
            "rv_20_pct": None,
            "prev_close": None,
            "pmh": None,
            "pml": None,
            "prior_month": None,
        }

    prev_close = prior[-1]["close"]

    # 14-day ATR (True Range)
    trs = []
    for i in range(1, len(prior)):
        h, l, pc = prior[i]["high"], prior[i]["low"], prior[i - 1]["close"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    atr_14 = round(sum(trs[-14:]) / len(trs[-14:]), 1) if len(trs) >= 5 else None

    # 20-day annualized Realized Volatility (log-return stdev * sqrt(252) * 100)
    rv_20_pct = None
    if len(prior) >= 11:
        closes = [b["close"] for b in prior[-21:]]
        rets = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes)) if closes[i - 1] > 0 and closes[i] > 0]
        if len(rets) >= 10:
            mean_r = sum(rets) / len(rets)
            var_r = sum((r - mean_r) ** 2 for r in rets) / max(len(rets) - 1, 1)
            rv_20_pct = round(math.sqrt(var_r * 252.0) * 100.0, 2)

    # Edge 2: Strictly prior completed calendar month High/Low (PMH/PML)
    today_dt = datetime.date.fromisoformat(today_str)
    if today_dt.month == 1:
        pm_y, pm_m = today_dt.year - 1, 12
    else:
        pm_y, pm_m = today_dt.year, today_dt.month - 1
    pm_prefix = f"{pm_y:04d}-{pm_m:02d}-"
    pm_bars = [b for b in prior if b["date"].startswith(pm_prefix)]
    pmh = round(max(b["high"] for b in pm_bars), 1) if pm_bars else None
    pml = round(min(b["low"] for b in pm_bars), 1) if pm_bars else None

    return {
        "atr_14": atr_14,
        "rv_20_pct": rv_20_pct,
        "prev_close": prev_close,
        "pmh": pmh,
        "pml": pml,
        "prior_month": f"{pm_y:04d}-{pm_m:02d}" if pm_bars else None,
    }


def _scan_5m_sfp_level(bars_5m, level, level_name, direction, max_depth=40.0, max_bars=4):
    """Scan 5m bars for shallow SFP (0-40 pts, <=4 bars) or hard >40-pt fade veto."""
    if not bars_5m or level is None:
        return None
    n = len(bars_5m)
    latest_signal = None
    i = 0
    while i < n:
        b = bars_5m[i]
        breached = (b["high"] > level) if direction == "SHORT" else (b["low"] < level)
        if not breached:
            i += 1
            continue
        # Track excursion until reclaim or end of window
        extreme = b["high"] if direction == "SHORT" else b["low"]
        reclaim_idx = None
        for j in range(i, min(i + max_bars, n)):
            bj = bars_5m[j]
            if direction == "SHORT":
                extreme = max(extreme, bj["high"])
                if bj["close"] < level:
                    reclaim_idx = j
                    break
            else:
                extreme = min(extreme, bj["low"])
                if bj["close"] > level:
                    reclaim_idx = j
                    break
        depth = round((extreme - level) if direction == "SHORT" else (level - extreme), 1)
        bars_taken = (reclaim_idx - i + 1) if reclaim_idx is not None else (min(i + max_bars, n) - i)
        if depth > max_depth:
            latest_signal = {
                "level_name": level_name,
                "level": level,
                "direction": direction,
                "timeframe": "5m",
                "depth_pts": depth,
                "bars_to_reclaim": bars_taken,
                "reclaimed": reclaim_idx is not None,
                "status": "VETO_DEEP_BREAK",
                "vetoed": True,
                "bar_time": bars_5m[reclaim_idx]["hhmm"] if reclaim_idx is not None else bars_5m[min(i + max_bars - 1, n - 1)]["hhmm"],
                "flag": f"SFP_5M_DEEP_BREAK_VETO_{level_name} (depth {depth}pts > 40pts; never fade on 5m)",
            }
            i = (reclaim_idx + 1) if reclaim_idx is not None else (i + max_bars)
        elif reclaim_idx is not None and 0 < depth <= max_depth and bars_taken <= max_bars:
            latest_signal = {
                "level_name": level_name,
                "level": level,
                "direction": direction,
                "timeframe": "5m",
                "depth_pts": depth,
                "bars_to_reclaim": bars_taken,
                "reclaimed": True,
                "status": "SHALLOW_SFP_CONFIRMED",
                "vetoed": False,
                "bar_time": bars_5m[reclaim_idx]["hhmm"],
                "flag": f"{level_name}_SHALLOW_SFP_{direction} (depth {depth}pts in {bars_taken} bars)",
            }
            i = reclaim_idx + 1
        else:
            i += 1
    return latest_signal


def _scan_60m_htf_wick_snapback(bars_60m, level, level_name, direction):
    """Edge 2: On 60m HTF PMH/PML, wick snap-back >40 pts IS allowed (not vetoed by 5m >40pt rule)."""
    if not bars_60m or level is None:
        return None
    latest = None
    for b in bars_60m:
        if direction == "SHORT" and b["high"] > level and b["close"] < level:
            depth = round(b["high"] - level, 1)
            latest = {
                "level_name": level_name,
                "level": level,
                "direction": "SHORT",
                "timeframe": "60m",
                "depth_pts": depth,
                "bars_to_reclaim": 1,
                "reclaimed": True,
                "status": "HTF_60M_WICK_SNAPBACK",
                "vetoed": False,
                "deep_wick_allowed": depth > 40.0,
                "bar_time": b["hhmm"],
                "flag": f"{level_name}_60M_WICK_SNAPBACK_SHORT (60m wick {depth}pts > PMH {level}, closed back below)",
            }
        elif direction == "LONG" and b["low"] < level and b["close"] > level:
            depth = round(level - b["low"], 1)
            latest = {
                "level_name": level_name,
                "level": level,
                "direction": "LONG",
                "timeframe": "60m",
                "depth_pts": depth,
                "bars_to_reclaim": 1,
                "reclaimed": True,
                "status": "HTF_60M_WICK_SNAPBACK",
                "vetoed": False,
                "deep_wick_allowed": depth > 40.0,
                "bar_time": b["hhmm"],
                "flag": f"{level_name}_60M_WICK_SNAPBACK_LONG (60m wick {depth}pts < PML {level}, closed back above)",
            }
    return latest


def evaluate_sfp_signals(bars_5m, bars_60m, prior_struct, htf_levels):
    """Edges 1 & 2: Shallow PDH/PDL SFP (0-40pts, <=4 bars) + hard >40pt 5m veto + PMH/PML HTF SFP (60m >40pt wick allowed)."""
    signals = []
    vetoes = []
    pdh = (prior_struct or {}).get("pdh")
    pdl = (prior_struct or {}).get("pdl")
    pmh = (htf_levels or {}).get("pmh")
    pml = (htf_levels or {}).get("pml")

    for lvl, name, side in [(pdh, "PDH", "SHORT"), (pdl, "PDL", "LONG"), (pmh, "PMH", "SHORT"), (pml, "PML", "LONG")]:
        res = _scan_5m_sfp_level(bars_5m, lvl, name, side, max_depth=40.0, max_bars=4)
        if res:
            if res["vetoed"]:
                vetoes.append(res)
            else:
                signals.append(res)

    # Edge 2: 60m PMH/PML wick snap-back (allows >40pt wick on 60m)
    for lvl, name, side in [(pmh, "PMH", "SHORT"), (pml, "PML", "LONG")]:
        res60 = _scan_60m_htf_wick_snapback(bars_60m, lvl, name, side)
        if res60:
            signals.append(res60)

    return {
        "pdh": pdh,
        "pdl": pdl,
        "pmh": pmh,
        "pml": pml,
        "prior_month": (htf_levels or {}).get("prior_month"),
        "signals": signals,
        "vetoes": vetoes,
        "fade_vetoed_5m": len(vetoes) > 0,
    }


def evaluate_gap_playbook(open_price, prev_close, today_date, india_vix=None):
    """Edge 3: Asymmetric Gap Playbook with Turn-of-Month (days 28-3) SIP bid filter."""
    if not open_price or not prev_close or prev_close <= 0:
        return {
            "gap_pts": None,
            "gap_pct": None,
            "day_of_month": today_date.day if today_date else None,
            "is_turn_of_month_sip": False,
            "regime": "UNKNOWN",
            "bias": "NEUTRAL",
            "actionable": False,
            "flag": None,
        }

    gap_pts = round(float(open_price) - float(prev_close), 1)
    gap_pct = round((gap_pts / float(prev_close)) * 100.0, 2)
    dom = today_date.day
    is_tom = (dom >= 28 or dom <= 3)

    regime = "FLAT_OPEN"
    bias = "NEUTRAL"
    actionable = False
    flag = None
    note = "Flat open (-0.10% to +0.10%)"

    if 0.10 <= gap_pct <= 0.50:
        if is_tom:
            regime = "GAP_UP_SKIPPED_TOM_SIP"
            bias = "NEUTRAL"
            actionable = False
            note = f"Small/medium gap-up (+{gap_pct:.2f}%) on day {dom} (28-3 ToM SIP bid) — skip short fade"
            flag = f"GAP_UP_FADE_SKIPPED_TOM_SIP_BID (+{gap_pct:.2f}%, day {dom})"
        else:
            regime = "GAP_UP_FADE_SHORT"
            bias = "SHORT"
            actionable = True
            vix_sweet = (india_vix is not None and 13.0 <= india_vix <= 18.0)
            note = f"Mid-month (day {dom}) small/med gap-up (+{gap_pct:.2f}%): short fade edge (PF 1.78)" + (" [VIX 13-18 prime]" if vix_sweet else "")
            flag = f"GAP_UP_FADE_SHORT_EDGE (+{gap_pct:.2f}%, day {dom}" + (", VIX 13-18 prime)" if vix_sweet else ")")
    elif gap_pct > 0.50:
        regime = "LARGE_GAP_UP_NO_FADE"
        bias = "NEUTRAL"
        actionable = False
        note = f"Large gap-up (+{gap_pct:.2f}% > 0.50%): do NOT fade (negative expectancy in 10y backtest)"
        flag = f"LARGE_GAP_UP_NO_FADE (+{gap_pct:.2f}%)"
    elif -0.50 <= gap_pct <= -0.10:
        regime = "GAP_DOWN_CONTINUATION_SHORT"
        bias = "SHORT"
        actionable = True
        vix_prime = (india_vix is not None and (india_vix < 13.0 or india_vix > 18.0))
        note = f"Small/medium gap-down ({gap_pct:.2f}%): continuation short edge (PF 1.93), do NOT fade"
        flag = f"GAP_DOWN_CONTINUATION_SHORT ({gap_pct:.2f}%" + (", VIX prime)" if vix_prime else ")")
    elif -1.00 <= gap_pct < -0.50:
        regime = "PANIC_GAP_DOWN_BOUNCE_LONG"
        bias = "LONG"
        actionable = True
        note = f"Panic gap-down ({gap_pct:.2f}% in -0.50% to -1.00%): oversold bounce long edge (PF 1.57)"
        flag = f"PANIC_GAP_DOWN_BOUNCE_LONG ({gap_pct:.2f}%)"
    elif gap_pct < -1.00:
        regime = "EXTREME_GAP_DOWN_CAUTION"
        bias = "NEUTRAL"
        actionable = False
        note = f"Extreme gap-down ({gap_pct:.2f}% < -1.00%): wait for confirmed structure"
        flag = f"EXTREME_GAP_DOWN_CAUTION ({gap_pct:.2f}%)"

    return {
        "gap_pts": gap_pts,
        "gap_pct": gap_pct,
        "day_of_month": dom,
        "is_turn_of_month_sip": is_tom,
        "regime": regime,
        "bias": bias,
        "actionable": actionable,
        "note": note,
        "flag": flag,
    }


def evaluate_ib_regime(day_1m_bars, atr_14, hhmm, ib_high=None, ib_low=None):
    """Edge 4: Initial Balance (09:15-10:15) width regime vs 14-day ATR."""
    if (ib_high is None or ib_low is None) and day_1m_bars:
        ib_bars = []
        for b in day_1m_bars:
            if len(b) < 5:
                continue
            t = datetime.datetime.fromtimestamp(b[0], IST).strftime("%H:%M")
            if "09:15" <= t < "10:15":
                ib_bars.append(b)
        if ib_bars:
            ib_high = round(max(float(b[2]) for b in ib_bars), 1)
            ib_low = round(min(float(b[3]) for b in ib_bars), 1)

    ib_complete = (hhmm >= "10:15")
    if ib_high is None or ib_low is None or not atr_14 or atr_14 <= 0:
        return {
            "ib_high": ib_high,
            "ib_low": ib_low,
            "ib_width_pts": round(ib_high - ib_low, 1) if (ib_high is not None and ib_low is not None) else None,
            "atr_14": atr_14,
            "ib_atr_ratio": None,
            "ib_complete": ib_complete,
            "regime": "UNKNOWN",
            "fade_allowed": True,
            "require_extra_oi_absorption": False,
            "flag": None,
        }

    ib_width = round(float(ib_high) - float(ib_low), 1)
    ratio = round(ib_width / float(atr_14), 2)
    if ratio > 0.85:
        regime = "WIDE"
        fade_allowed = False
        extra_confirm = False
        flag = f"WIDE_IB_NEVER_FADE (IB {ib_width}pts = {ratio:.2f}x ATR; breakout PF 2.77, fade PF 0.30)"
    elif ratio < 0.45:
        regime = "NARROW"
        fade_allowed = True
        extra_confirm = True
        flag = f"NARROW_IB_REQUIRE_EXTRA_OI_ABSORPTION (IB {ib_width}pts = {ratio:.2f}x ATR; naive BO PF 0.77)"
    else:
        regime = "NORMAL"
        fade_allowed = True
        extra_confirm = False
        flag = None

    return {
        "ib_high": round(float(ib_high), 1),
        "ib_low": round(float(ib_low), 1),
        "ib_width_pts": ib_width,
        "atr_14": round(float(atr_14), 1),
        "ib_atr_ratio": ratio,
        "ib_complete": ib_complete,
        "regime": regime,
        "fade_allowed": fade_allowed,
        "require_extra_oi_absorption": extra_confirm,
        "flag": flag,
    }


def evaluate_vix_vrp_regime(india_vix, rv_20_pct=None, spot_first30m_pct=None, vix_first30m_pct=None):
    """Edge 5: India VIX & VRP (VIX - RV20) regime switch + first-30m Spot DN + VIX UP panic warning."""
    if india_vix is None or india_vix <= 0:
        return {
            "india_vix": None,
            "rv_20_pct": rv_20_pct,
            "vrp": None,
            "regime": "UNKNOWN",
            "stop_multiplier": 1.0,
            "uncapped_runner": False,
            "spot_dn_vix_up_warning": False,
            "flags": [],
        }

    vix = round(float(india_vix), 2)
    vrp = round(vix - float(rv_20_pct), 2) if rv_20_pct is not None else None
    flags = []

    if vix < 12.0:
        regime = "COMPRESSION"
        stop_mult = 0.85
        flags.append(f"VIX_COMPRESSION_REGIME (VIX {vix} < 12; tight ~0.72% range, avoid wide breakout targets)")
    elif vix <= 16.0:
        regime = "BALANCED_ORB"
        stop_mult = 1.0
    elif vix <= 18.0:
        regime = "ELEVATED_SWEEP"
        stop_mult = 1.25
        flags.append(f"VIX_ELEVATED_SWEEP_MODE (VIX {vix} > 16; use wider 1.25x stops & sweep entries)")
    else:
        regime = "HIGH_VOL_RUNNER"
        stop_mult = 1.35
        flags.append(f"VIX_HIGH_VOL_UNCAPPED_RUNNER (VIX {vix} > 18; 1.35x stops, sweep mode & uncapped runner)")

    uncapped_runner = bool(vix > 18.0 or (vrp is not None and vrp < 0.0))
    if vrp is not None and vrp < 0.0:
        flags.append(f"VRP_NEGATIVE_UNCAPPED_RUNNER (VIX {vix} < RV20 {rv_20_pct}, VRP {vrp:+.2f}; IV cheap -> wide-range expansion)")

    spot_dn_vix_up = False
    if spot_first30m_pct is not None and vix_first30m_pct is not None:
        if spot_first30m_pct < -0.10 and vix_first30m_pct > 0.5:
            spot_dn_vix_up = True
            flags.append(
                f"FIRST_30M_SPOT_DN_VIX_UP_WARNING (Spot {spot_first30m_pct:+.2f}%, VIX {vix_first30m_pct:+.2f}%; gamma selloff risk)"
            )

    return {
        "india_vix": vix,
        "rv_20_pct": rv_20_pct,
        "vrp": vrp,
        "regime": regime,
        "stop_multiplier": stop_mult,
        "uncapped_runner": uncapped_runner,
        "spot_first30m_pct": spot_first30m_pct,
        "vix_first30m_pct": vix_first30m_pct,
        "spot_dn_vix_up_warning": spot_dn_vix_up,
        "flags": flags,
    }


def evaluate_tuesday_gamma_blast(now, day_1m_bars, ltp, oc_summary, expiry_dates=None):
    """Edge 6: Tuesday weekly expiry afternoon gamma-blast mode (lifts 2:24 PM absorption exit on range break + wall OI unwinding)."""
    today_str = now.strftime("%Y-%m-%d")
    hhmm = now.strftime("%H:%M")
    cur_exp = ((oc_summary or {}).get("groww_options") or {}).get("expiry")
    is_tuesday = (now.weekday() == 1)
    is_weekly_expiry = bool(
        is_tuesday and (
            not expiry_dates or today_str in expiry_dates or cur_exp == today_str
        )
    )

    morning_hi = None
    morning_lo = None
    if day_1m_bars:
        m_bars = []
        for b in day_1m_bars:
            if len(b) < 5:
                continue
            t = datetime.datetime.fromtimestamp(b[0], IST).strftime("%H:%M")
            if "09:15" <= t <= "13:30":
                m_bars.append(b)
        if m_bars:
            morning_hi = round(max(float(b[2]) for b in m_bars), 1)
            morning_lo = round(min(float(b[3]) for b in m_bars), 1)

    gamma_blast_active = False
    direction = None
    lift_1424_exit = False
    wall_unwinding = False
    flag = None

    if is_weekly_expiry and hhmm >= "13:30" and morning_hi is not None and morning_lo is not None and ltp:
        cw_3m = int((oc_summary or {}).get("call_wall_3m") or 0)
        pw_3m = int((oc_summary or {}).get("put_wall_3m") or 0)
        gw = (oc_summary or {}).get("gamma_walls") or {}
        cgw_3m = int(gw.get("call_gamma_wall_3m") or 0)
        pgw_3m = int(gw.get("put_gamma_wall_3m") or 0)

        if ltp > morning_hi and (cw_3m < 0 or cgw_3m < 0):
            gamma_blast_active = True
            direction = "LONG"
            wall_unwinding = True
            lift_1424_exit = True
            flag = f"TUESDAY_GAMMA_BLAST_LONG (LTP {ltp} > 9:15-13:30 high {morning_hi} + call wall unwinding; LIFT 2:24 PM exit)"
        elif ltp < morning_lo and (pw_3m < 0 or pgw_3m < 0):
            gamma_blast_active = True
            direction = "SHORT"
            wall_unwinding = True
            lift_1424_exit = True
            flag = f"TUESDAY_GAMMA_BLAST_SHORT (LTP {ltp} < 9:15-13:30 low {morning_lo} + put wall unwinding; LIFT 2:24 PM exit)"

    return {
        "is_tuesday_expiry": is_weekly_expiry,
        "morning_high_0915_1330": morning_hi,
        "morning_low_0915_1330": morning_lo,
        "gamma_blast_active": gamma_blast_active,
        "direction": direction,
        "wall_oi_unwinding": wall_unwinding,
        "lift_1424_absorption_exit": lift_1424_exit,
        "flag": flag,
    }


def _trading_days_between(start_date, end_date):
    """Count weekday trading sessions from start_date (exclusive) to end_date (inclusive)."""
    if end_date <= start_date:
        return 0
    cnt = 0
    d = start_date + datetime.timedelta(days=1)
    while d <= end_date:
        if d.weekday() < 5:
            cnt += 1
        d += datetime.timedelta(days=1)
    return cnt


def evaluate_tod_and_calendar(now, rollover_info):
    """Edge 8: Time-of-day microstructure + monthly rollover T-3 short drift calendar."""
    hhmm = now.strftime("%H:%M")
    session_win = get_session_window(hhmm)
    trading_days_to_exp = None
    is_t_minus_3 = False
    flags = []

    exp_str = (rollover_info or {}).get("expiry_date")
    if exp_str:
        try:
            exp_date = datetime.date.fromisoformat(exp_str)
            trading_days_to_exp = _trading_days_between(now.date(), exp_date)
            if trading_days_to_exp == 3:
                is_t_minus_3 = True
                flags.append(f"MONTHLY_ROLLOVER_T3_SHORT_DRIFT (T-3 to {exp_str} monthly expiry; 10y avg intraday -0.25%)")
        except Exception:
            pass

    if session_win["strict_chop_filter"]:
        flags.append("MIDDAY_CHOP_STRICT_FILTER (11:15-14:15; require >=7/10 breadth + OI + absorption)")
    if session_win["no_naked_shorts"]:
        flags.append("NO_NAKED_SHORTS_PAST_1515 (15:15-15:30 closing ramp veto)")

    return {
        "session_window": session_win,
        "trading_days_to_monthly_expiry": trading_days_to_exp,
        "is_monthly_t_minus_3": is_t_minus_3,
        "flags": flags,
    }


def compute_amt_poor_extremes(bars):
    """Edge 9a: 30m TPO Poor High (>=2 TPOs within 10 pts of high) & Poor Low (>=2 TPOs within 10 pts of low) magnets."""
    if not bars or len(bars) < 6:
        return {"poor_high": False, "poor_low": False, "high": None, "low": None, "hi_tpo_touches": 0, "lo_tpo_touches": 0}
    tpos = {}
    for b in bars:
        hhmm = b.get("hhmm")
        if not hhmm or hhmm < "09:15" or hhmm > "15:30":
            continue
        h, m = map(int, hhmm.split(":"))
        p_idx = ((h * 60 + m) - (9 * 60 + 15)) // 30
        if p_idx < 0:
            continue
        if p_idx not in tpos:
            tpos[p_idx] = [float(b["low"]), float(b["high"])]
        else:
            tpos[p_idx][0] = min(tpos[p_idx][0], float(b["low"]))
            tpos[p_idx][1] = max(tpos[p_idx][1], float(b["high"]))
    if len(tpos) < 2:
        return {"poor_high": False, "poor_low": False, "high": None, "low": None, "hi_tpo_touches": 0, "lo_tpo_touches": 0}
    day_hi = round(max(v[1] for v in tpos.values()), 1)
    day_lo = round(min(v[0] for v in tpos.values()), 1)
    hi_touches = sum(1 for lo_v, hi_v in tpos.values() if hi_v >= day_hi - 10.0)
    lo_touches = sum(1 for lo_v, hi_v in tpos.values() if lo_v <= day_lo + 10.0)
    return {
        "poor_high": hi_touches >= 2,
        "poor_low": lo_touches >= 2,
        "high": day_hi,
        "low": day_lo,
        "hi_tpo_touches": hi_touches,
        "lo_tpo_touches": lo_touches,
    }


def detect_pinbar_absorption(bars_5m, wall_levels=None, proximity_pts=25.0):
    """Edge 9b: 1.8x rolling 10-bar median volume pin-bar absorption proxy at key walls."""
    if not bars_5m or len(bars_5m) < 11:
        return {"detected": False, "signals": []}
    wall_levels = [float(w) for w in (wall_levels or []) if w is not None and w > 0]
    signals = []
    # Check the last 3 completed 5m bars for recent actionable wall absorption
    start_idx = max(10, len(bars_5m) - 3)
    for i in range(start_idx, len(bars_5m)):
        b = bars_5m[i]
        win_v = sorted(float(x.get("volume") or 0.0) for x in bars_5m[i - 10: i])
        med_v = win_v[len(win_v) // 2]
        vol = float(b.get("volume") or 0.0)
        if med_v <= 0 or vol < 1.8 * med_v:
            continue
        rng = float(b["high"]) - float(b["low"])
        if rng < 15.0:
            continue
        body = abs(float(b["close"]) - float(b["open"]))
        upper_wick = float(b["high"]) - max(float(b["open"]), float(b["close"]))
        lower_wick = min(float(b["open"]), float(b["close"])) - float(b["low"])
        if body > 0.35 * rng:
            continue
        vol_mult = round(vol / med_v, 2)
        if lower_wick >= 0.50 * rng:
            near_wall = min((w for w in wall_levels if abs(float(b["low"]) - w) <= proximity_pts), key=lambda w: abs(float(b["low"]) - w), default=None)
            signals.append({
                "direction": "LONG",
                "bar_time": b["hhmm"],
                "bar_low": round(float(b["low"]), 1),
                "bar_close": round(float(b["close"]), 1),
                "vol_ratio": vol_mult,
                "at_wall": near_wall is not None,
                "wall_level": near_wall,
                "flag": (
                    f"WALL_ABSORPTION_PINBAR_LONG ({vol_mult}x vol at wall {near_wall}, bar {b['hhmm']})"
                    if near_wall is not None
                    else f"ABSORPTION_PINBAR_LONG ({vol_mult}x vol, bar {b['hhmm']})"
                ),
            })
        elif upper_wick >= 0.50 * rng:
            near_wall = min((w for w in wall_levels if abs(float(b["high"]) - w) <= proximity_pts), key=lambda w: abs(float(b["high"]) - w), default=None)
            signals.append({
                "direction": "SHORT",
                "bar_time": b["hhmm"],
                "bar_high": round(float(b["high"]), 1),
                "bar_close": round(float(b["close"]), 1),
                "vol_ratio": vol_mult,
                "at_wall": near_wall is not None,
                "wall_level": near_wall,
                "flag": (
                    f"WALL_ABSORPTION_PINBAR_SHORT ({vol_mult}x vol at wall {near_wall}, bar {b['hhmm']})"
                    if near_wall is not None
                    else f"ABSORPTION_PINBAR_SHORT ({vol_mult}x vol, bar {b['hhmm']})"
                ),
            })
    return {"detected": len(signals) > 0, "signals": signals}


def log_live_metrics(payload, log_file=METRICS_LOG_FILE):
    """Append 3-minute snapshot of (gamma_walls, wall_oi_delta, atm_straddle_px, 25d_skew, basis, vix) to JSONL."""
    try:
        oc = payload.get("options_walls") or {}
        gw = oc.get("gamma_walls") or {}
        sr = oc.get("straddle_range") or {}
        sk = oc.get("skew_25d") or {}
        br = payload.get("breadth") or {}
        vix_reg = payload.get("vix_vrp_regime") or {}
        ib_reg = payload.get("ib_regime") or {}
        gap_pb = payload.get("gap_playbook") or {}
        tue_gb = payload.get("tuesday_gamma_blast") or {}
        gc_fp = payload.get("gocharting_footprint") or {}
        htf15 = payload.get("htf_15m_structure") or {}

        record = {
            "ts_ist": payload.get("time_ist"),
            "date": datetime.datetime.now(IST).strftime("%Y-%m-%d"),
            "symbol": payload.get("symbol"),
            "engine_version": payload.get("engine_version"),
            "ltp": payload.get("ltp"),
            "spot": ((payload.get("markets") or {}).get("^NSEI") or {}).get("price"),
            "basis": br.get("basis"),
            "basis_3m": br.get("basis_3m"),
            "vix": vix_reg.get("india_vix"),
            "vrp": vix_reg.get("vrp"),
            "gamma_walls": {
                "call_gamma_wall": gw.get("call_gamma_wall"),
                "call_gamma_wall_gex": gw.get("call_gamma_wall_gex"),
                "put_gamma_wall": gw.get("put_gamma_wall"),
                "put_gamma_wall_gex": gw.get("put_gamma_wall_gex"),
            },
            "wall_oi_delta": {
                "call_wall": oc.get("call_wall"),
                "call_wall_3m": oc.get("call_wall_3m"),
                "put_wall": oc.get("put_wall"),
                "put_wall_3m": oc.get("put_wall_3m"),
                "call_gamma_wall_3m": gw.get("call_gamma_wall_3m"),
                "put_gamma_wall_3m": gw.get("put_gamma_wall_3m"),
            },
            "atm_straddle_px": sr.get("atm_straddle_px"),
            "straddle_05sd": [sr.get("minus_05sd"), sr.get("plus_05sd")] if sr else None,
            "straddle_1sd": [sr.get("minus_1sd"), sr.get("plus_1sd")] if sr else None,
            "25d_skew": sk.get("skew_25d_pts"),
            "ib_regime": ib_reg.get("regime"),
            "vix_regime": vix_reg.get("regime"),
            "gap_regime": gap_pb.get("regime"),
            "tuesday_gamma_blast": tue_gb.get("gamma_blast_active"),
            "gc_fp_status": gc_fp.get("status"),
            "gc_fp_delta_3m": gc_fp.get("delta_3m"),
            "gc_fp_imbalance_bias": gc_fp.get("active_imbalance_bias"),
            "htf_15m_source": htf15.get("source"),
            "htf_15m_structure": htf15.get("structure"),
            "htf_15m_bos": htf15.get("bos_signal"),
            "htf_15m_zone": (htf15.get("range") or {}).get("zone"),
            "htf_15m_auction": (htf15.get("amt") or {}).get("auction_state"),
        }
        os.makedirs(os.path.dirname(os.path.abspath(log_file)), exist_ok=True)
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")
        return True
    except Exception:
        return False


def classify_day_type(ltp, orb_hi, orb_lo, vwap, green_cnt, oi_15m):
    if orb_hi and orb_lo:
        if ltp > orb_hi + 25 and (vwap is None or ltp > vwap) and green_cnt >= 7:
            return "TREND_UP"
        if ltp < orb_lo - 25 and (vwap is None or ltp < vwap) and green_cnt <= 3:
            return "TREND_DOWN"
        if orb_lo <= ltp <= orb_hi:
            return "BALANCE_CHOP"
        if (ltp > orb_hi and green_cnt <= 4) or (ltp < orb_lo and green_cnt >= 6):
            return "REVERSAL_WATCH"
    if vwap and ltp > vwap and green_cnt >= 7:
        return "TREND_UP"
    if vwap and ltp < vwap and green_cnt <= 3:
        return "TREND_DOWN"
    return "BALANCE_CHOP"


# ---------------------------------------------------------------------------
# Persistent Trade State & Account Risk Guardrails
# ---------------------------------------------------------------------------

def default_trade_state():
    return {
        "status": "FLAT",
        "active_trade": None,
        "closed_trades": [],
        "trades_today": 0,
        "day_pnl_pts": 0.0,
        "unrealized_pnl_pts": 0.0,
        "daily_loss_locked": False,
        "lock_reason": None,
    }


def default_state(today_str):
    return {
        "date": today_str,
        "history": [],
        "orb_high": None,
        "orb_low": None,
        "position": "FLAT",
        "last_oc": {},
        "last_valid_oc": None,
        "last_valid_oc_time": None,
        "trade_state": default_trade_state(),
    }


def load_state(today_str, state_file=STATE_FILE):
    state = default_state(today_str)
    if os.path.exists(state_file):
        try:
            with open(state_file, encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict) and loaded.get("date") == today_str:
                state.update(loaded)
                if not isinstance(state.get("trade_state"), dict):
                    state["trade_state"] = default_trade_state()
                else:
                    ts = default_trade_state()
                    ts.update(state["trade_state"])
                    state["trade_state"] = ts
            elif isinstance(loaded, dict):
                # Preserve any unclosed overnight trade across midnight while resetting daily counters
                prev_ts = loaded.get("trade_state")
                if isinstance(prev_ts, dict) and prev_ts.get("active_trade"):
                    state["trade_state"]["active_trade"] = prev_ts["active_trade"]
                    state["trade_state"]["status"] = prev_ts.get("status") or "OPEN"
                    state["position"] = prev_ts["active_trade"].get("direction") or loaded.get("position", "FLAT")
        except Exception:
            pass
    return state


def save_state(state, state_file=STATE_FILE):
    os.makedirs(os.path.dirname(os.path.abspath(state_file)), exist_ok=True)
    with open(state_file, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def _refresh_risk_locks(trade_state, risk_cfg):
    max_loss = float(risk_cfg.get("max_daily_loss_pts", 60.0))
    max_trades = int(risk_cfg.get("max_trades_per_day", 4))
    day_pnl = float(trade_state.get("day_pnl_pts") or 0.0)
    trades_cnt = int(trade_state.get("trades_today") or 0)
    if day_pnl <= -abs(max_loss):
        trade_state["daily_loss_locked"] = True
        trade_state["lock_reason"] = f"DAILY_LOSS_CAP_HIT ({day_pnl:+.1f} <= -{abs(max_loss):.1f} pts)"
    elif trades_cnt >= max_trades and not trade_state.get("active_trade"):
        trade_state["daily_loss_locked"] = True
        trade_state["lock_reason"] = f"MAX_TRADES_PER_DAY_HIT ({trades_cnt}/{max_trades})"
    else:
        trade_state["daily_loss_locked"] = False
        trade_state["lock_reason"] = None


def evaluate_active_trade(trade_state, ltp, trail_15m, risk_cfg, active_symbol=None):
    """Evaluate active trade against live LTP and 15m swing trail; return trade flags."""
    flags = []
    t = trade_state.get("active_trade")
    _refresh_risk_locks(trade_state, risk_cfg)
    if trade_state["daily_loss_locked"]:
        flags.append(trade_state["lock_reason"])
    if not t:
        trade_state["status"] = "FLAT"
        trade_state["unrealized_pnl_pts"] = 0.0
        return flags

    t_sym = (t.get("symbol") or "").upper()
    if active_symbol and t_sym and t_sym != active_symbol.upper():
        flags.append(f"ACTIVE_TRADE_SYMBOL_MISMATCH ({t_sym} vs {active_symbol.upper()}; manage manually)")
        return flags

    side = t["direction"]
    entry = float(t["entry_price"])
    stop = float(t["stop_loss"])
    t1 = t.get("t1_target")
    t2 = t.get("t2_target")
    t1_hit = bool(t.get("t1_hit"))

    raw_pnl = (ltp - entry) if side == "LONG" else (entry - ltp)
    if t1_hit:
        t1_gain = (float(t["t1_exit_price"]) - entry) if side == "LONG" else (entry - float(t["t1_exit_price"]))
        unr = round(0.5 * t1_gain + 0.5 * raw_pnl, 1)
    else:
        unr = round(raw_pnl, 1)
    trade_state["unrealized_pnl_pts"] = unr
    t["unrealized_pts"] = unr

    # Update 15m runner trail stop monotonically once T1 is booked on trend runner mode
    if t1_hit and t.get("runner_mode") == "UNCAPPED_TRAIL_15M" and trail_15m:
        if side == "LONG":
            cand = max(entry, float(trail_15m["trail_15m_low"]))
            prev_tr = float(t.get("runner_trail_stop") or entry)
            t["runner_trail_stop"] = round(max(prev_tr, cand), 1)
            t["stop_loss"] = t["runner_trail_stop"]
            stop = t["stop_loss"]
        else:
            cand = min(entry, float(trail_15m["trail_15m_high"]))
            prev_tr = float(t.get("runner_trail_stop") or entry)
            t["runner_trail_stop"] = round(min(prev_tr, cand), 1)
            t["stop_loss"] = t["runner_trail_stop"]
            stop = t["stop_loss"]

    if side == "LONG":
        if ltp <= stop:
            flags.append(f"ACTIVE_TRADE_{'RUNNER_TRAIL_HIT' if t1_hit else 'STOP_HIT'} ({ltp} <= {stop})")
        if not t1_hit and t1 is not None and ltp >= float(t1):
            flags.append(f"ACTIVE_TRADE_T1_HIT_SCALE_50_MOVE_BE ({ltp} >= {t1})")
        if t1_hit and t.get("runner_mode") != "UNCAPPED_TRAIL_15M" and t2 is not None and ltp >= float(t2):
            flags.append(f"ACTIVE_TRADE_T2_HIT ({ltp} >= {t2})")
    else:
        if ltp >= stop:
            flags.append(f"ACTIVE_TRADE_{'RUNNER_TRAIL_HIT' if t1_hit else 'STOP_HIT'} ({ltp} >= {stop})")
        if not t1_hit and t1 is not None and ltp <= float(t1):
            flags.append(f"ACTIVE_TRADE_T1_HIT_SCALE_50_MOVE_BE ({ltp} <= {t1})")
        if t1_hit and t.get("runner_mode") != "UNCAPPED_TRAIL_15M" and t2 is not None and ltp <= float(t2):
            flags.append(f"ACTIVE_TRADE_T2_HIT ({ltp} <= {t2})")
    return flags


def open_trade(
    side,
    entry,
    stop,
    t1=None,
    t2=None,
    runner_mode="UNCAPPED_TRAIL_15M",
    setup_tag="",
    option_contract="",
    option_ltp=None,
    lots=1,
    symbol="NIFTY26DECFUT",
    state_file=STATE_FILE,
    risk_config_file=RISK_CONFIG_FILE,
    now=None,
):
    now = now or datetime.datetime.now(IST)
    today_str = now.strftime("%Y-%m-%d")
    state = load_state(today_str, state_file=state_file)
    risk_cfg = load_risk_config(risk_config_file)
    ts = state["trade_state"]
    _refresh_risk_locks(ts, risk_cfg)

    side = side.upper()
    if side not in ("LONG", "SHORT"):
        return {"ok": False, "error": "Direction must be LONG or SHORT"}
    # Edge 8: Hard veto on new naked shorts past 15:15 IST (closing ramp +6.78 bps, t=3.22)
    if side == "SHORT" and "15:15" <= now.strftime("%H:%M") <= "15:30":
        return {"ok": False, "error": "Blocked by Edge 8: NO_NAKED_SHORTS_PAST_1515 (15:15-15:30 closing ramp)"}
    if ts.get("active_trade"):
        return {"ok": False, "error": "An active trade is already open", "active_trade": ts["active_trade"]}
    if ts["daily_loss_locked"]:
        return {"ok": False, "error": f"Blocked by risk guardrail: {ts['lock_reason']}"}
    if ts["trades_today"] >= int(risk_cfg.get("max_trades_per_day", 4)):
        return {"ok": False, "error": f"Blocked: max trades/day ({risk_cfg['max_trades_per_day']}) reached"}

    entry = float(entry)
    stop = float(stop)
    risk_pts = round((entry - stop) if side == "LONG" else (stop - entry), 2)
    if risk_pts <= 0:
        return {"ok": False, "error": f"Invalid stop {stop} for {side} entry {entry}"}

    min_rr = float(risk_cfg.get("min_rr", 1.5))
    rr = None
    if t1 is not None:
        t1 = float(t1)
        reward_pts = (t1 - entry) if side == "LONG" else (entry - t1)
        rr = round(reward_pts / risk_pts, 2)
        if rr < min_rr:
            return {"ok": False, "error": f"Blocked: R:R {rr:.2f} below minimum {min_rr:.2f}"}

    trade_num = ts["trades_today"] + 1
    trade = {
        "trade_id": f"{today_str}-T{trade_num}",
        "date": today_str,
        "symbol": symbol,
        "direction": side,
        "entry_price": entry,
        "entry_time": now.strftime("%H:%M"),
        "opened_at_ts": round(now.timestamp(), 3),
        "stop_loss": stop,
        "initial_stop": stop,
        "t1_target": t1,
        "t2_target": float(t2) if t2 is not None else None,
        "runner_mode": runner_mode,
        "t1_hit": False,
        "t1_exit_price": None,
        "runner_trail_stop": None,
        "risk_pts": risk_pts,
        "rr_to_t1": rr,
        "setup_tag": setup_tag,
        "option_contract": option_contract,
        "option_entry_ltp": float(option_ltp) if option_ltp is not None else None,
        "lots": int(lots or 1),
        "lot_size": int(risk_cfg.get("lot_size", 65)),
        "unrealized_pts": 0.0,
    }
    ts["active_trade"] = trade
    ts["status"] = "OPEN"
    ts["trades_today"] = trade_num
    state["position"] = side
    save_state(state, state_file=state_file)
    sizing = calculate_position_size(
        stop_pts=risk_pts,
        capital_inr=risk_cfg.get("capital_inr"),
        risk_pct=risk_cfg.get("risk_per_trade_pct", 1.0),
        lot_size=risk_cfg.get("lot_size", 65),
        option_ltp=option_ltp,
    )
    return {"ok": True, "trade": trade, "position_sizing": sizing}


def scale_t1(price, state_file=STATE_FILE, now=None):
    now = now or datetime.datetime.now(IST)
    today_str = now.strftime("%Y-%m-%d")
    state = load_state(today_str, state_file=state_file)
    ts = state["trade_state"]
    t = ts.get("active_trade")
    if not t:
        return {"ok": False, "error": "No active trade to scale out"}
    if t.get("t1_hit"):
        return {"ok": False, "error": "T1 already scaled out"}
    t["t1_hit"] = True
    t["t1_exit_price"] = float(price)
    t["stop_loss"] = float(t["entry_price"])
    t["runner_trail_stop"] = float(t["entry_price"])
    ts["status"] = "T1_BOOKED"
    save_state(state, state_file=state_file)
    return {"ok": True, "trade": t}


def close_trade(
    price,
    reason="",
    mistake_tag="none",
    option_exit_ltp=None,
    state_file=STATE_FILE,
    risk_config_file=RISK_CONFIG_FILE,
    csv_path=journal.JOURNAL_CSV,
    html_path=journal.JOURNAL_HTML,
    now=None,
):
    now = now or datetime.datetime.now(IST)
    today_str = now.strftime("%Y-%m-%d")
    state = load_state(today_str, state_file=state_file)
    risk_cfg = load_risk_config(risk_config_file)
    ts = state["trade_state"]
    t = ts.get("active_trade")
    if not t:
        return {"ok": False, "error": "No active trade to close"}

    exit_p = float(price)
    entry = float(t["entry_price"])
    side = t["direction"]
    final_leg = (exit_p - entry) if side == "LONG" else (entry - exit_p)
    if t.get("t1_hit") and t.get("t1_exit_price") is not None:
        t1_leg = (float(t["t1_exit_price"]) - entry) if side == "LONG" else (entry - float(t["t1_exit_price"]))
        pnl_pts = round(0.5 * t1_leg + 0.5 * final_leg, 2)
    else:
        pnl_pts = round(final_leg, 2)

    risk_pts = float(t.get("risk_pts") or 0.0)
    r_mult = round(pnl_pts / risk_pts, 2) if risk_pts > 0 else ""

    entry_date = t.get("date", today_str)
    note_parts = [p for p in [reason, f"opened {entry_date}" if entry_date != today_str else ""] if p]
    closed = {
        "trade_id": t["trade_id"],
        "date": today_str,
        "entry_date": entry_date,
        "entry_time": t.get("entry_time", ""),
        "exit_time": now.strftime("%H:%M"),
        "symbol": t.get("symbol", "NIFTY26DECFUT"),
        "direction": side,
        "entry_price": entry,
        "exit_price": exit_p,
        "stop_loss": t.get("initial_stop", t.get("stop_loss")),
        "t1_price": t.get("t1_exit_price") if t.get("t1_hit") else (t.get("t1_target") or ""),
        "t1_hit": str(bool(t.get("t1_hit"))),
        "pnl_pts": pnl_pts,
        "r_multiple": r_mult,
        "lots": t.get("lots", 1),
        "lot_size": t.get("lot_size", risk_cfg.get("lot_size", 65)),
        "option_contract": t.get("option_contract", ""),
        "option_entry_ltp": t.get("option_entry_ltp", ""),
        "option_exit_ltp": float(option_exit_ltp) if option_exit_ltp is not None else "",
        "setup_tag": t.get("setup_tag", ""),
        "mistake_tag": mistake_tag or "none",
        "engine_version": ENGINE_VERSION,
        "notes": " | ".join(note_parts),
    }
    ts["closed_trades"].append(closed)
    ts["day_pnl_pts"] = round(float(ts.get("day_pnl_pts") or 0.0) + pnl_pts, 2)
    ts["active_trade"] = None
    ts["status"] = "FLAT"
    ts["unrealized_pnl_pts"] = 0.0
    state["position"] = "FLAT"
    _refresh_risk_locks(ts, risk_cfg)
    save_state(state, state_file=state_file)

    journal_row = journal.append_trade(closed, csv_path=csv_path, html_path=html_path)
    return {
        "ok": True,
        "closed_trade": journal_row,
        "day_pnl_pts": ts["day_pnl_pts"],
        "daily_loss_locked": ts["daily_loss_locked"],
        "lock_reason": ts["lock_reason"],
    }


# ---------------------------------------------------------------------------
# Main Live Engine Tick
# ---------------------------------------------------------------------------

def run(symbol="AUTO", state_file=STATE_FILE, risk_config_file=RISK_CONFIG_FILE, metrics_log_file=METRICS_LOG_FILE):
    now = datetime.datetime.now(IST)
    tick_fetch_ts = now.timestamp()
    today_str = now.strftime("%Y-%m-%d")
    hhmm = now.strftime("%H:%M")

    auto_mode = (str(symbol or "AUTO").upper() == "AUTO")
    base_symbol = current_month_futures_symbol(now) if auto_mode else symbol.upper()
    next_symbol = next_month_futures_symbol(base_symbol)

    state = load_state(today_str, state_file=state_file)
    risk_cfg = load_risk_config(risk_config_file)

    # Parallel fetch: futures quote, next-month quote, 1m bars, 5m weekly bars, Yahoo intraday + daily, Groww option chain
    yahoo_syms = ["^NSEI", "^NSEBANK", "^INDIAVIX", "NQ=F", "INR=X"] + [s for s, _, _ in TOP10]
    ydata = {}
    with ThreadPoolExecutor(max_workers=20) as ex:
        fq_fut = ex.submit(fetch_futures_quote, base_symbol)
        next_fq_fut = ex.submit(fetch_futures_quote, next_symbol) if next_symbol else None
        oc_raw_fut = ex.submit(fetch_option_chain_raw)
        c1m_fut = ex.submit(fetch_groww_candles, base_symbol, "daily", 1)
        c5m_fut = ex.submit(fetch_groww_candles, base_symbol, "weekly", 5)
        daily_fut = ex.submit(fetch_yahoo_daily_history, "^NSEI", "3mo")
        gc_fut = ex.submit(gocharting_feed.fetch_gocharting_snapshot, None, 2.0) if gocharting_feed else None
        yfuts = {ex.submit(fetch_yahoo, s): s for s in yahoo_syms}

        curr_fq = fq_fut.result()
        try:
            next_fq = next_fq_fut.result() if next_fq_fut else None
        except Exception:
            next_fq = None
        oc_raw = oc_raw_fut.result()
        candles_1m = c1m_fut.result()
        candles_5m_wk = c5m_fut.result()
        daily_bars = daily_fut.result()
        try:
            gc_snap = gc_fut.result() if gc_fut else None
        except Exception:
            gc_snap = None
        for f in yfuts:
            sym, val = f.result()
            if val is not None:
                ydata[sym] = val

    # Rollover auto-detection (uses Groww expiryDates if present)
    exp_dates = ((oc_raw or {}).get("optionChain") or {}).get("expiryDetailsDto", {}).get("expiryDates") or []
    rollover = detect_futures_rollover(
        base_symbol, curr_fq, now, next_fq=next_fq, expiry_dates=exp_dates, auto_mode=auto_mode
    )
    active_symbol = rollover["active_symbol"]
    fq = next_fq if (rollover["auto_rolled"] and next_fq) else curr_fq
    if rollover["auto_rolled"]:
        candles_1m = fetch_groww_candles(active_symbol, "daily", 1)
        candles_5m_wk = fetch_groww_candles(active_symbol, "weekly", 5)

    ltp = float(fq.get("ltp") or 0)
    hi = float(fq.get("high") or 0)
    lo = float(fq.get("low") or 0)
    oi = float(fq.get("openInterest") or 0)
    buy_q = float(fq.get("totalBuyQty") or 0)
    sell_q = float(fq.get("totalSellQty") or 0)
    vol = int(fq.get("volume") or 0)
    book_ratio = round(sell_q / buy_q, 2) if buy_q > 0 else 0.0

    prev_oi = state["history"][-1]["oi"] if state["history"] else oi
    prev_vol = state["history"][-1].get("vol", vol) if state["history"] else vol
    dvol = max(vol - prev_vol, 0) if vol >= prev_vol else 0
    oi_3m = round(oi - prev_oi, 1)
    oi_15m = round(oi - state["history"][-5]["oi"], 1) if len(state["history"]) >= 5 else oi_3m

    if "09:15" <= hhmm <= "09:30" and ltp > 0:
        state["orb_high"] = max(state["orb_high"] or ltp, hi)
        state["orb_low"] = min(state["orb_low"] or ltp, lo)

    spot = ydata.get("^NSEI", {}).get("price")
    india_vix = ydata.get("^INDIAVIX", {}).get("price")
    basis = round(ltp - spot, 1) if spot else None
    prev_basis = state["history"][-1].get("basis") if state["history"] else basis
    basis_3m = round(basis - prev_basis, 1) if (basis is not None and prev_basis is not None) else 0.0

    # Option chain parsed using Spot (^NSEI) with last-valid cache for blank Groww ticks
    oc_summary, new_oc_map, _ = parse_option_chain(
        oc_raw, spot, ltp, state.get("last_oc") or {}, now, india_vix=india_vix
    )
    if oc_summary is not None:
        state["last_oc"] = new_oc_map
        state["last_valid_oc"] = oc_summary
        state["last_valid_oc_time"] = hhmm
    elif state.get("last_valid_oc"):
        oc_summary = dict(state["last_valid_oc"])
        oc_summary["stale_cache"] = True
        oc_summary["cached_from"] = state.get("last_valid_oc_time")

    # Record snapshot
    snap = {
        "t": hhmm,
        "ltp": ltp,
        "vol": vol,
        "dvol": dvol,
        "oi": oi,
        "oi_3m": oi_3m,
        "oi_15m": oi_15m,
        "book_ratio": book_ratio,
        "basis": basis,
    }
    state["history"].append(snap)
    state["history"] = state["history"][-150:]

    # Real 1m session bar VWAP (no fake 250-lot fallback)
    vwap_prof, day_1m_bars = compute_vwap_from_1m_bars(candles_1m, target_date=today_str)
    if vwap_prof is None:
        vwap_prof = compute_vwap_from_snapshots(state["history"])
    vwap = vwap_prof["vwap"] if vwap_prof else None

    # Prior-day structure levels (PDH, PDL, PDC, prior POC/VAH/VAL, Wednesday weekly open)
    prior_struct = compute_prior_structure(candles_5m_wk, today_str)

    # v4 Daily metrics & HTF monthly levels (14d ATR, 20d RV, PMH/PML)
    htf_metrics = compute_daily_metrics_and_htf(daily_bars, today_str)

    # Resample intraday 1m -> 5m bars (today) and weekly 5m -> 60m bars (for HTF PMH/PML 60m wick snap-back)
    bars_5m_today = resample_bars(day_1m_bars, period_min=5, target_date=today_str)
    if not bars_5m_today:
        bars_5m_today = resample_bars(candles_5m_wk, period_min=5, target_date=today_str)
    bars_60m_today = resample_bars(day_1m_bars, period_min=60, target_date=today_str)
    if not bars_60m_today:
        bars_60m_today = resample_bars(candles_5m_wk, period_min=60, target_date=today_str)

    # Edges 1 & 2: Shallow PDH/PDL SFP + >40pt 5m veto + PMH/PML HTF SFP (60m >40pt wick allowed)
    sfp_analysis = evaluate_sfp_signals(bars_5m_today, bars_60m_today, prior_struct, htf_metrics)

    # Edge 3: Asymmetric Gap Playbook (using ^NSEI open vs prev_close)
    spot_info = ydata.get("^NSEI") or {}
    vix_info = ydata.get("^INDIAVIX") or {}
    gap_open = spot_info.get("open") or spot_info.get("price")
    gap_prev_close = spot_info.get("prev_close") or htf_metrics.get("prev_close")
    gap_playbook = evaluate_gap_playbook(gap_open, gap_prev_close, now.date(), india_vix=india_vix)

    # Edge 4: Initial Balance (09:15-10:15) width regime vs 14d ATR
    ib_regime = evaluate_ib_regime(day_1m_bars, htf_metrics.get("atr_14"), hhmm)

    # Edge 5: India VIX & VRP regime switch + first-30m Spot DN + VIX UP warning
    vix_vrp_regime = evaluate_vix_vrp_regime(
        india_vix,
        rv_20_pct=htf_metrics.get("rv_20_pct"),
        spot_first30m_pct=spot_info.get("first_30m_pct"),
        vix_first30m_pct=vix_info.get("first_30m_pct"),
    )

    # Edge 6: Tuesday weekly expiry afternoon gamma-blast mode
    tuesday_gamma_blast = evaluate_tuesday_gamma_blast(now, day_1m_bars, ltp, oc_summary, expiry_dates=exp_dates)

    # Edge 8: Time-of-day microstructure & monthly rollover T-3 calendar
    tod_calendar = evaluate_tod_and_calendar(now, rollover)
    session_win = tod_calendar["session_window"]

    # Edge 9: AMT Poor High/Low magnets (prior day & today) + 1.8x-vol pin-bar absorption at walls
    prior_date = (prior_struct or {}).get("prior_date")
    prior_5m_bars = resample_bars(candles_5m_wk, period_min=5, target_date=prior_date) if prior_date else []
    prior_amt = compute_amt_poor_extremes(prior_5m_bars)
    today_amt = compute_amt_poor_extremes(bars_5m_today)

    lw, dist_lw, uw, dist_uw = nearest_wall(ltp, 100)
    gw = (oc_summary or {}).get("gamma_walls") or {}
    wall_levels = [
        lw, uw,
        (oc_summary or {}).get("call_wall"),
        (oc_summary or {}).get("put_wall"),
        gw.get("call_gamma_wall"),
        gw.get("put_gamma_wall"),
        (prior_struct or {}).get("pdh"),
        (prior_struct or {}).get("pdl"),
        htf_metrics.get("pmh"),
        htf_metrics.get("pml"),
    ]
    pinbar_absorption = detect_pinbar_absorption(bars_5m_today, wall_levels=wall_levels, proximity_pts=25.0)
    amt_and_absorption = {
        "prior_day_poor_extremes": prior_amt,
        "today_poor_extremes": today_amt,
        "pinbar_absorption": pinbar_absorption,
    }

    # Top-10 heavyweight breadth
    top10_list = []
    green_cnt = 0
    w_sum = 0.0
    w_tot = 0.0
    for sym, label, wt in TOP10:
        if sym in ydata:
            pct = ydata[sym]["pct"]
            if pct > 0:
                green_cnt += 1
            w_sum += pct * wt
            w_tot += wt
            top10_list.append({"name": label, "price": ydata[sym]["price"], "pct": pct})
    w_avg = round(w_sum / w_tot, 2) if w_tot > 0 else 0.0

    day_type = classify_day_type(ltp, state.get("orb_high"), state.get("orb_low"), vwap, green_cnt, oi_15m)

    # 15m swing trail from real 1m bars when available, else last 5 snapshots
    if day_1m_bars and len(day_1m_bars) >= 5:
        recent_15 = day_1m_bars[-15:]
        swing_low = min(float(b[3]) for b in recent_15)
        swing_high = max(float(b[2]) for b in recent_15)
        trail_source = "groww_1m_bars"
    else:
        last5 = [float(h.get("ltp") or ltp) for h in state["history"][-5:]] or [ltp]
        swing_low = min(last5)
        swing_high = max(last5)
        trail_source = "snapshot_fallback"

    uncapped = (
        day_type in ("TREND_UP", "TREND_DOWN")
        or vix_vrp_regime["uncapped_runner"]
        or tuesday_gamma_blast["gamma_blast_active"]
    )
    trail_15m = {
        "trail_15m_low": round(swing_low - 5.0, 1),
        "trail_15m_high": round(swing_high + 5.0, 1),
        "runner_mode": "UNCAPPED_TRAIL_15M" if uncapped else "FIXED_T2",
        "lift_1424_absorption_exit": tuesday_gamma_blast["lift_1424_absorption_exit"],
        "source": trail_source,
    }

    # Reload latest trade_state before evaluating/saving so concurrent manual trades are never clobbered
    fresh_state = load_state(today_str, state_file=state_file)
    state["trade_state"] = fresh_state["trade_state"]
    state["position"] = fresh_state.get("position", state.get("position", "FLAT"))

    # Evaluate persistent trade state & account risk locks (skip pre-entry quotes for trades opened mid-tick)
    fresh_active = state["trade_state"].get("active_trade")
    opened_after_fetch = (
        isinstance(fresh_active, dict)
        and fresh_active.get("opened_at_ts") is not None
        and float(fresh_active["opened_at_ts"]) > tick_fetch_ts
    )
    if opened_after_fetch:
        trade_flags = []
    else:
        trade_flags = evaluate_active_trade(
            state["trade_state"], ltp, trail_15m, risk_cfg, active_symbol=active_symbol
        )
    save_state(state, state_file=state_file)

    # Pro flags (NOTE: Global Pulse Nasdaq/USDINR has ZERO veto weight)
    flags = list(trade_flags)
    if rollover.get("rollover_alert"):
        flags.append(rollover["rollover_alert"])
    if dist_lw <= 25:
        flags.append(f"NO_CHASE_SHORT_WALL_{lw} ({dist_lw}pts away)")
    if dist_uw <= 25:
        flags.append(f"NO_CHASE_LONG_WALL_{uw} ({dist_uw}pts away)")
    if oi_15m <= -100 and dist_lw <= 45 and ltp > lo + 15:
        flags.append(f"SHORT_COVERING_SQUEEZE_LONG_ALERT (15m OI {oi_15m:+.0f})")
    if oi_15m <= -100 and dist_uw <= 45 and ltp < hi - 15:
        flags.append(f"LONG_UNWINDING_SHORT_ALERT (15m OI {oi_15m:+.0f})")

    # Wire v4 edge flags
    for sig in sfp_analysis["signals"]:
        flags.append(sig["flag"])
    for vet in sfp_analysis["vetoes"]:
        flags.append(vet["flag"])
    if gap_playbook.get("flag"):
        flags.append(gap_playbook["flag"])
    if ib_regime.get("flag"):
        flags.append(ib_regime["flag"])
    flags.extend(vix_vrp_regime["flags"])
    if tuesday_gamma_blast.get("flag"):
        flags.append(tuesday_gamma_blast["flag"])
    flags.extend(tod_calendar["flags"])
    if prior_amt.get("poor_high") and prior_amt.get("high") and ltp < prior_amt["high"]:
        flags.append(f"PRIOR_POOR_HIGH_MAGNET ({prior_amt['high']}; 72.7% next-day exceed)")
    if prior_amt.get("poor_low") and prior_amt.get("low") and ltp > prior_amt["low"]:
        flags.append(f"PRIOR_POOR_LOW_MAGNET ({prior_amt['low']}; 61.1% next-day exceed)")
    for pbs in pinbar_absorption["signals"]:
        flags.append(pbs["flag"])

    if vwap_prof:
        if ltp > vwap_prof["plus_2sd"]:
            flags.append(f"EXTENDED_ABOVE_2SD (VWAP {vwap}, +2SD {vwap_prof['plus_2sd']})")
        elif ltp < vwap_prof["minus_2sd"]:
            flags.append(f"EXTENDED_BELOW_2SD (VWAP {vwap}, -2SD {vwap_prof['minus_2sd']})")
        elif ltp > vwap:
            flags.append(f"ABOVE_VWAP (+{round(ltp - vwap, 1)}pts)")
        else:
            flags.append(f"BELOW_VWAP ({round(ltp - vwap, 1)}pts)")

    if prior_struct:
        pdh = prior_struct["pdh"]
        pdl = prior_struct["pdl"]
        ppoc = prior_struct.get("prior_poc")
        wopen = prior_struct.get("wednesday_weekly_open")
        if hi > pdh and ltp < pdh:
            flags.append(f"PDH_LIQUIDITY_SWEEP (high {hi} > PDH {pdh}, back below)")
        elif abs(ltp - pdh) <= 15:
            flags.append(f"AT_PDH ({pdh})")
        if lo < pdl and ltp > pdl:
            flags.append(f"PDL_LIQUIDITY_SWEEP (low {lo} < PDL {pdl}, reclaimed)")
        elif abs(ltp - pdl) <= 15:
            flags.append(f"AT_PDL ({pdl})")
        if ppoc and abs(ltp - ppoc) <= 15:
            flags.append(f"AT_PRIOR_POC ({ppoc})")
        if wopen and abs(ltp - wopen) <= 15:
            flags.append(f"NEAR_WEDNESDAY_WEEKLY_OPEN ({wopen})")

    if oc_summary:
        if oc_summary.get("stale_cache"):
            flags.append(f"OPTIONS_CHAIN_STALE_CACHE (cached from {oc_summary.get('cached_from')})")
        if oc_summary["call_wall_3m"] <= -500:
            flags.append(f"CALL_WRITERS_COVERING_{oc_summary['call_wall']} ({oc_summary['call_wall_3m']:+d} 3m)")
        elif oc_summary["call_wall_3m"] >= 500:
            flags.append(f"CALL_WALL_DEFENDING_{oc_summary['call_wall']} ({oc_summary['call_wall_3m']:+d} 3m)")
        if oc_summary["put_wall_3m"] <= -500:
            flags.append(f"PUT_WRITERS_UNWINDING_{oc_summary['put_wall']} ({oc_summary['put_wall_3m']:+d} 3m)")
        elif oc_summary["put_wall_3m"] >= 500:
            flags.append(f"PUT_WALL_DEFENDING_{oc_summary['put_wall']} ({oc_summary['put_wall_3m']:+d} 3m)")
        for side_key in ("long_pick", "short_pick"):
            opt = (oc_summary.get("groww_options") or {}).get(side_key) or {}
            for w in opt.get("quality_warnings") or []:
                if "THETA_WARNING" in w:
                    flags.append(f"{side_key.upper()}_{w}")

    if "14:25" <= hhmm <= "14:50":
        flags.append("230PM_INSTITUTIONAL_COVERING_WINDOW")

    # GoCharting 1m Footprint & 15m HTF Swing/Range/AMT Structure
    gc_footprint = (gc_snap or {}).get("footprint") or {
        "available": False,
        "authenticated": False,
        "status": "MODULE_UNAVAILABLE" if gocharting_feed is None else "CDP_UNAVAILABLE",
        "source": "none",
        "bars": [],
        "last_bar_delta": None,
    }
    htf_15m_struct = (gc_snap or {}).get("htf_15m") or {"available": False, "source": "none"}
    if not htf_15m_struct.get("available") and gocharting_feed is not None:
        fallback_15m = gocharting_feed.groww_candles_to_15m_bars(candles_5m_wk or candles_1m or [])
        if fallback_15m:
            htf_15m_struct = gocharting_feed.analyze_htf_15m_structure(
                fallback_15m, source="groww_15m_resampled"
            )

    if gc_footprint.get("available"):
        for sig in gc_footprint.get("absorption_signals") or []:
            flags.append(f"GC_FOOTPRINT_{sig}")
        if gc_footprint.get("active_imbalance_bias") == "BUY_STACKED":
            flags.append(f"GC_STACKED_BUY_IMBALANCE (3m delta {gc_footprint.get('delta_3m'):+.0f})")
        elif gc_footprint.get("active_imbalance_bias") == "SELL_STACKED":
            flags.append(f"GC_STACKED_SELL_IMBALANCE (3m delta {gc_footprint.get('delta_3m'):+.0f})")
        if gc_footprint.get("trapped_side") in ("TRAPPED_SHORTS", "TRAPPED_LONGS"):
            flags.append(f"GC_FOOTPRINT_{gc_footprint['trapped_side']}")

    if htf_15m_struct.get("available"):
        if htf_15m_struct.get("bos_signal"):
            flags.append(f"HTF_15M_{htf_15m_struct['bos_signal']}")
        r_zone = (htf_15m_struct.get("range") or {}).get("zone")
        if r_zone == "LOWER_QUARTILE_DISCOUNT":
            flags.append(f"HTF_15M_RANGE_DISCOUNT ({(htf_15m_struct.get('range') or {}).get('price_pos_pct')}%)")
        elif r_zone == "UPPER_QUARTILE_PREMIUM":
            flags.append(f"HTF_15M_RANGE_PREMIUM ({(htf_15m_struct.get('range') or {}).get('price_pos_pct')}%)")
        amt15 = htf_15m_struct.get("amt") or {}
        if amt15.get("poor_high") and amt15.get("poor_high_level"):
            flags.append(f"HTF_15M_POOR_HIGH ({amt15['poor_high_level']})")
        if amt15.get("poor_low") and amt15.get("poor_low_level"):
            flags.append(f"HTF_15M_POOR_LOW ({amt15['poor_low_level']})")
        if amt15.get("auction_state") in ("FAILED_AUCTION_HIGH", "FAILED_AUCTION_LOW"):
            flags.append(f"HTF_15M_{amt15['auction_state']}")

    # Example lot sizing preview (for standard 30-pt stop)
    long_opt = ((oc_summary or {}).get("groww_options") or {}).get("long_pick") or {}
    sizing_preview = calculate_position_size(
        stop_pts=30.0,
        capital_inr=risk_cfg.get("capital_inr"),
        risk_pct=risk_cfg.get("risk_per_trade_pct", 1.0),
        lot_size=risk_cfg.get("lot_size", 65),
        option_ltp=long_opt.get("ltp"),
        option_delta=long_opt.get("delta") or 0.55,
    )

    payload = {
        "engine_version": ENGINE_VERSION,
        "time_ist": now.strftime("%I:%M %p IST"),
        "symbol": active_symbol,
        "futures_rollover": rollover,
        "ltp": ltp,
        "high": hi,
        "low": lo,
        "volume": vol,
        "dvol_3m": dvol,
        "oi": oi,
        "oi_3m": oi_3m,
        "oi_15m": oi_15m,
        "buy_qty": buy_q,
        "sell_qty": sell_q,
        "sell_buy_ratio": book_ratio,
        "orb_high": state.get("orb_high"),
        "orb_low": state.get("orb_low"),
        "nearest_walls": {"support": lw, "dist_sup": dist_lw, "resistance": uw, "dist_res": dist_uw},
        "vwap_profile": vwap_prof,
        "prior_structure": prior_struct,
        "options_walls": oc_summary,
        "breadth": {
            "green": green_cnt,
            "total": len(top10_list),
            "weighted_pct": w_avg,
            "basis": basis,
            "basis_3m": basis_3m,
            "leaders": sorted(top10_list, key=lambda x: x["pct"], reverse=True)[:3],
            "laggards": sorted(top10_list, key=lambda x: x["pct"])[:3],
        },
        "day_type": day_type,
        "trend_runner": trail_15m,
        "session_window": session_win,
        "sfp_signals": sfp_analysis,
        "htf_levels": htf_metrics,
        "gap_playbook": gap_playbook,
        "ib_regime": ib_regime,
        "vix_vrp_regime": vix_vrp_regime,
        "tuesday_gamma_blast": tuesday_gamma_blast,
        "tod_calendar": tod_calendar,
        "amt_and_absorption": amt_and_absorption,
        "gocharting_footprint": gc_footprint,
        "htf_15m_structure": htf_15m_struct,
        "trade_state": state["trade_state"],
        "risk_guardrails": {
            "config": risk_cfg,
            "remaining_trades_today": max(int(risk_cfg["max_trades_per_day"]) - int(state["trade_state"]["trades_today"]), 0),
            "remaining_loss_budget_pts": round(float(risk_cfg["max_daily_loss_pts"]) + float(state["trade_state"]["day_pnl_pts"]), 2),
            "daily_loss_locked": state["trade_state"]["daily_loss_locked"],
            "lock_reason": state["trade_state"]["lock_reason"],
            "sizing_preview_30pt_stop": sizing_preview,
        },
        "global_pulse": {
            "role": "DISPLAY_ONLY_NO_VETO",
            "veto_weight": 0.0,
            "note": "Display-only context; zero trade veto weight",
            "india_vix": ydata.get("^INDIAVIX"),
            "nasdaq_fut": ydata.get("NQ=F"),
            "usdinr": ydata.get("INR=X"),
        },
        "pro_flags": flags,
        "markets": {
            "^NSEI": ydata.get("^NSEI"),
            "^NSEBANK": ydata.get("^NSEBANK"),
            "HDFCBANK.NS": ydata.get("HDFCBANK.NS"),
            "RELIANCE.NS": ydata.get("RELIANCE.NS"),
        },
    }
    log_live_metrics(payload, log_file=metrics_log_file)
    return payload


def _cli():
    if len(sys.argv) <= 1 or sys.argv[1].upper().startswith("NIFTY") or sys.argv[1].upper() == "AUTO":
        sym = sys.argv[1] if len(sys.argv) > 1 else "AUTO"
        print(json.dumps(run(sym), indent=2))
        return

    parser = argparse.ArgumentParser(description="Nifty Futures Live Engine v4 CLI")
    sub = parser.add_subparsers(dest="cmd")

    p_tick = sub.add_parser("tick", help="Run a live engine tick")
    p_tick.add_argument("symbol", nargs="?", default="AUTO")

    p_trade = sub.add_parser("trade", help="Manage persistent trade state")
    tsub = p_trade.add_subparsers(dest="trade_cmd")

    p_open = tsub.add_parser("open")
    p_open.add_argument("--side", required=True, choices=["LONG", "SHORT", "long", "short"])
    p_open.add_argument("--entry", required=True, type=float)
    p_open.add_argument("--stop", required=True, type=float)
    p_open.add_argument("--t1", type=float, default=None)
    p_open.add_argument("--t2", type=float, default=None)
    p_open.add_argument("--runner-mode", default="UNCAPPED_TRAIL_15M")
    p_open.add_argument("--setup", default="")
    p_open.add_argument("--option-contract", default="")
    p_open.add_argument("--option-ltp", type=float, default=None)
    p_open.add_argument("--lots", type=int, default=1)
    p_open.add_argument("--symbol", default="NIFTY26DECFUT")

    p_t1 = tsub.add_parser("scale-t1")
    p_t1.add_argument("--price", required=True, type=float)

    p_close = tsub.add_parser("close")
    p_close.add_argument("--price", required=True, type=float)
    p_close.add_argument("--reason", default="")
    p_close.add_argument("--mistake", default="none")
    p_close.add_argument("--option-exit-ltp", type=float, default=None)

    tsub.add_parser("status")

    p_rc = sub.add_parser("risk-config", help="View or update account risk guardrails")
    p_rc.add_argument("--max-daily-loss", type=float, default=None)
    p_rc.add_argument("--max-trades", type=int, default=None)
    p_rc.add_argument("--capital-inr", type=float, default=None)
    p_rc.add_argument("--risk-pct", type=float, default=None)
    p_rc.add_argument("--lot-size", type=int, default=None)

    p_sz = sub.add_parser("size", help="Calculate Futures & Groww Option lot sizing")
    p_sz.add_argument("--stop-pts", required=True, type=float)
    p_sz.add_argument("--capital-inr", type=float, default=None)
    p_sz.add_argument("--risk-pct", type=float, default=None)
    p_sz.add_argument("--lot-size", type=int, default=None)
    p_sz.add_argument("--option-ltp", type=float, default=None)
    p_sz.add_argument("--option-delta", type=float, default=0.55)

    args = parser.parse_args()
    if args.cmd == "tick":
        print(json.dumps(run(args.symbol), indent=2))
    elif args.cmd == "trade":
        if args.trade_cmd == "open":
            res = open_trade(
                side=args.side,
                entry=args.entry,
                stop=args.stop,
                t1=args.t1,
                t2=args.t2,
                runner_mode=args.runner_mode,
                setup_tag=args.setup,
                option_contract=args.option_contract,
                option_ltp=args.option_ltp,
                lots=args.lots,
                symbol=args.symbol,
            )
            print(json.dumps(res, indent=2))
            if not res.get("ok"):
                sys.exit(1)
        elif args.trade_cmd == "scale-t1":
            res = scale_t1(args.price)
            print(json.dumps(res, indent=2))
            if not res.get("ok"):
                sys.exit(1)
        elif args.trade_cmd == "close":
            res = close_trade(
                args.price,
                reason=args.reason,
                mistake_tag=args.mistake,
                option_exit_ltp=args.option_exit_ltp,
            )
            print(json.dumps(res, indent=2))
            if not res.get("ok"):
                sys.exit(1)
        elif args.trade_cmd == "status":
            now = datetime.datetime.now(IST)
            st = load_state(now.strftime("%Y-%m-%d"))
            rc = load_risk_config()
            print(json.dumps({"trade_state": st["trade_state"], "risk_config": rc}, indent=2))
    elif args.cmd == "risk-config":
        cfg = load_risk_config()
        if args.max_daily_loss is not None:
            cfg["max_daily_loss_pts"] = args.max_daily_loss
        if args.max_trades is not None:
            cfg["max_trades_per_day"] = args.max_trades
        if args.capital_inr is not None:
            cfg["capital_inr"] = args.capital_inr
        if args.risk_pct is not None:
            cfg["risk_per_trade_pct"] = args.risk_pct
        if args.lot_size is not None:
            cfg["lot_size"] = args.lot_size
        saved = save_risk_config(cfg)
        print(json.dumps(saved, indent=2))
    elif args.cmd == "size":
        cfg = load_risk_config()
        res = calculate_position_size(
            stop_pts=args.stop_pts,
            capital_inr=args.capital_inr if args.capital_inr is not None else cfg.get("capital_inr"),
            risk_pct=args.risk_pct if args.risk_pct is not None else cfg.get("risk_per_trade_pct", 1.0),
            lot_size=args.lot_size if args.lot_size is not None else cfg.get("lot_size", 65),
            option_ltp=args.option_ltp,
            option_delta=args.option_delta,
        )
        print(json.dumps(res, indent=2))
    else:
        parser.print_help()


if __name__ == "__main__":
    _cli()
