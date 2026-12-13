#!/usr/bin/env python3
"""Local Python v4 3-minute watcher CLI for Nifty Futures Order-Flow Engine.

Stdlib-first, zero-friction on Windows:
- Pulls live Groww futures, options, and Yahoo breadth every 3 minutes via live_engine.py
- Prints a clear 1-line action call + Groww 1-strike ITM CE/PE strike + order-flow read
- Invokes the local Claude subscription bridge ONLY when a setup triggers or changes
- Dispatches Windows desktop toast popups + optional phone pings on setup changes
- Optional `--gui` mode starts the local browser dashboard at http://127.0.0.1:8765
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import shutil
import subprocess
import sys
import time
import webbrowser

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
if ENGINE_DIR not in sys.path:
    sys.path.insert(0, ENGINE_DIR)

import alerts  # noqa: E402
import claude_bridge  # noqa: E402
import live_engine as eng  # noqa: E402


def _fmt_price(val) -> str:
    if val is None or val == "":
        return "-"
    try:
        return f"{float(val):,.1f}"
    except (TypeError, ValueError):
        return str(val)


def _pick_groww_option(payload: dict, side: str | None) -> dict | None:
    oc = payload.get("options_walls") or {}
    groww = (oc.get("groww_options") or {}) if isinstance(oc, dict) else {}
    if side == "LONG":
        return groww.get("long_pick")
    if side == "SHORT":
        return groww.get("short_pick")
    # Default to showing whichever matches day_type bias, else long_pick
    day_type = payload.get("day_type") or ""
    if "DOWN" in day_type:
        return groww.get("short_pick") or groww.get("long_pick")
    return groww.get("long_pick") or groww.get("short_pick")


def format_groww_option(opt: dict | None) -> str:
    if not opt:
        return "Groww option: unavailable"
    name = opt.get("display") or opt.get("contract_id") or f"{opt.get('strike', '-')} {opt.get('side', '')}"
    ltp = opt.get("ltp")
    lot_cost = opt.get("lot_cost")
    grade = opt.get("quality_grade") or ""
    cost_str = f" (Lot Rs {int(float(lot_cost) + 0.5):,})" if lot_cost else ""
    ltp_str = f" @ {float(ltp):.1f}" if ltp is not None else ""
    grade_str = f" [{grade}]" if grade else ""
    return f"{name}{ltp_str}{cost_str}{grade_str}"


def summarize_nine_edges(payload: dict) -> list[dict]:
    """Return a structured 9-item list summarizing every v4 edge for CLI and Web UI."""
    sfp = payload.get("sfp_signals") or {}
    htf = payload.get("htf_levels") or {}
    gap = payload.get("gap_playbook") or {}
    ib = payload.get("ib_regime") or {}
    vix = payload.get("vix_vrp_regime") or {}
    tue = payload.get("tuesday_gamma_blast") or {}
    oc = payload.get("options_walls") or {}
    tod = payload.get("tod_calendar") or {}
    amt = payload.get("amt_and_absorption") or {}

    sigs_5m = [s for s in (sfp.get("signals") or []) if s.get("timeframe") == "5m"]
    sigs_60m = [s for s in (sfp.get("signals") or []) if s.get("timeframe") == "60m"]
    vetoes = sfp.get("vetoes") or []

    # Edge 1: Shallow PDH/PDL SFP + 5m >40-pt fade veto
    if vetoes:
        e1_status, e1_head = "VETO", vetoes[0].get("flag", "5m deep break veto")
    elif sigs_5m:
        e1_status, e1_head = "ACTIVE", sigs_5m[0].get("flag", "Shallow SFP active")
    else:
        e1_status, e1_head = "NEUTRAL", "No 5m PDH/PDL sweep"
    prior = payload.get("prior_structure") or {}
    e1_detail = f"PDH {_fmt_price(prior.get('pdh'))} | PDL {_fmt_price(prior.get('pdl'))}"

    # Edge 2: PMH/PML 60m HTF SFP
    if sigs_60m:
        e2_status, e2_head = "ACTIVE", sigs_60m[0].get("flag", "60m PMH/PML snap-back")
    else:
        e2_status, e2_head = "NEUTRAL", "Watching PMH/PML levels"
    e2_detail = f"PMH {_fmt_price(htf.get('pmh'))} | PML {_fmt_price(htf.get('pml'))} ({htf.get('prior_month') or '-'})"

    # Edge 3: Asymmetric Gap Playbook
    gap_reg = gap.get("regime") or "FLAT"
    if gap.get("actionable"):
        e3_status = "ACTIVE"
    elif gap.get("is_turn_of_month_sip"):
        e3_status = "CAUTION"
    else:
        e3_status = "NEUTRAL"
    gap_pct = gap.get("gap_pct")
    e3_detail = f"Gap {gap_pct:+.2f}% | Bias: {gap.get('bias') or 'NONE'}" if gap_pct is not None else "No gap data"

    # Edge 4: IB Width Regime
    ib_reg = ib.get("regime") or "FORMING"
    if ib_reg == "WIDE":
        e4_status = "VETO"
    elif ib_reg == "NARROW":
        e4_status = "CAUTION"
    elif ib_reg == "NORMAL":
        e4_status = "ACTIVE"
    else:
        e4_status = "NEUTRAL"
    e4_detail = f"IB {_fmt_price(ib.get('ib_low'))}-{_fmt_price(ib.get('ib_high'))} | Ratio: {ib.get('ib_atr_ratio') or '-'}x ATR"

    # Edge 5: India VIX & VRP Regime
    vix_reg = vix.get("regime") or "UNKNOWN"
    if vix.get("spot_dn_vix_up_warning"):
        e5_status = "CAUTION"
    elif vix.get("uncapped_runner"):
        e5_status = "ACTIVE"
    else:
        e5_status = "NEUTRAL"
    e5_detail = (
        f"VIX {vix.get('india_vix') or '-'} | VRP {vix.get('vrp') if vix.get('vrp') is not None else '-'} | "
        f"Stop x{vix.get('stop_multiplier', 1.0)}"
    )

    # Edge 6: Tuesday Expiry Gamma Blast
    if tue.get("gamma_blast_active"):
        e6_status, e6_head = "ACTIVE", tue.get("flag") or f"GAMMA BLAST {tue.get('direction')}"
    elif tue.get("is_tuesday_expiry"):
        e6_status, e6_head = "CAUTION", "Tuesday expiry watch (13:30+)"
    else:
        e6_status, e6_head = "NEUTRAL", "Non-expiry session"
    e6_detail = f"Lift 14:24 exit: {'YES' if tue.get('lift_1424_absorption_exit') else 'NO'}"

    # Edge 7: Gamma Walls + Straddle Range + 25D Skew
    gw = (oc.get("gamma_walls") or {}) if isinstance(oc, dict) else {}
    sr = (oc.get("straddle_range") or {}) if isinstance(oc, dict) else {}
    sk = (oc.get("skew_25d") or {}) if isinstance(oc, dict) else {}
    if gw.get("call_gamma_wall") or gw.get("put_gamma_wall"):
        e7_status = "ACTIVE"
        e7_head = f"CE {gw.get('call_gamma_wall', '-')} / PE {gw.get('put_gamma_wall', '-')}"
    else:
        e7_status, e7_head = "NEUTRAL", "Option chain pending"
    e7_detail = (
        f"Straddle +/-1SD: {_fmt_price(sr.get('minus_1sd'))} to {_fmt_price(sr.get('plus_1sd'))} | "
        f"25D Skew: {sk.get('skew_25d_pts') if sk.get('skew_25d_pts') is not None else '-'}"
    )

    # Edge 8: Time-of-Day Microstructure + Monthly T-3
    win = tod.get("session_window") or payload.get("session_window") or {}
    if win.get("no_naked_shorts"):
        e8_status = "VETO"
    elif win.get("strict_chop_filter") or tod.get("is_monthly_t_minus_3"):
        e8_status = "CAUTION"
    elif win.get("priority") == "HIGH":
        e8_status = "ACTIVE"
    else:
        e8_status = "NEUTRAL"
    e8_head = win.get("name") or "SESSION"
    e8_detail = (
        f"Priority: {win.get('priority', '-')} | "
        f"Rollover T-{tod.get('trading_days_to_monthly_expiry') if tod.get('trading_days_to_monthly_expiry') is not None else '?'}"
    )

    # Edge 9: AMT Poor Extremes + Pin-bar Wall Absorption
    prior_amt = amt.get("prior_day_poor_extremes") or {}
    pin_abs = amt.get("pinbar_absorption") or {}
    pin_sigs = pin_abs.get("signals") or []
    if pin_sigs:
        e9_status, e9_head = "ACTIVE", pin_sigs[0].get("flag", "Wall absorption pin-bar")
    elif prior_amt.get("poor_high") or prior_amt.get("poor_low"):
        e9_status = "CAUTION"
        mags = []
        if prior_amt.get("poor_high"):
            mags.append(f"Poor High {_fmt_price(prior_amt.get('high'))}")
        if prior_amt.get("poor_low"):
            mags.append(f"Poor Low {_fmt_price(prior_amt.get('low'))}")
        e9_head = " / ".join(mags)
    else:
        e9_status, e9_head = "NEUTRAL", "No poor extreme or wall pin-bar"
    e9_detail = f"Pin-bars detected: {len(pin_sigs)}"

    return [
        {"id": 1, "name": "PDH/PDL SFP & 5m Veto", "status": e1_status, "headline": e1_head, "detail": e1_detail},
        {"id": 2, "name": "PMH/PML 60m HTF SFP", "status": e2_status, "headline": e2_head, "detail": e2_detail},
        {"id": 3, "name": "Asymmetric Gap Playbook", "status": e3_status, "headline": gap_reg, "detail": e3_detail},
        {"id": 4, "name": "IB Width Regime", "status": e4_status, "headline": ib_reg, "detail": e4_detail},
        {"id": 5, "name": "VIX & VRP Regime", "status": e5_status, "headline": vix_reg, "detail": e5_detail},
        {"id": 6, "name": "Tuesday Gamma Blast", "status": e6_status, "headline": e6_head, "detail": e6_detail},
        {"id": 7, "name": "Gamma Walls & 25D Skew", "status": e7_status, "headline": e7_head, "detail": e7_detail},
        {"id": 8, "name": "Time-of-Day & T-3 Drift", "status": e8_status, "headline": e8_head, "detail": e8_detail},
        {"id": 9, "name": "AMT & Wall Absorption", "status": e9_status, "headline": e9_head, "detail": e9_detail},
    ]


def evaluate_action_call(payload: dict) -> dict:
    """Compute the deterministic v4 action call, levels, Groww strike, and setup signature."""
    ltp = float(payload.get("ltp") or 0.0)
    symbol = payload.get("symbol") or "NIFTYFUT"
    time_ist = payload.get("time_ist") or ""
    flags = payload.get("pro_flags") or []
    trade_state = payload.get("trade_state") or {}
    active_trade = trade_state.get("active_trade")
    guardrails = payload.get("risk_guardrails") or {}
    day_type = payload.get("day_type") or "RANGE"
    vwap_prof = payload.get("vwap_profile") or {}
    vwap = vwap_prof.get("vwap")
    breadth = payload.get("breadth") or {}
    green = int(breadth.get("green") or 0)
    total_b = int(breadth.get("total") or 10)
    walls = payload.get("nearest_walls") or {}
    vix_vrp = payload.get("vix_vrp_regime") or {}
    stop_mult = float(vix_vrp.get("stop_multiplier") or 1.0)
    runner_mode = (payload.get("trend_runner") or {}).get("runner_mode") or "FIXED_T2"
    session_win = payload.get("session_window") or {}

    action = "DO WAIT"
    side = None
    entry = None
    stop = None
    t1 = None
    reason = "No high-conviction v4 trigger."
    setup_tag = "wait"

    # 1) Active trade management always takes priority.
    if active_trade:
        side = active_trade.get("direction") or active_trade.get("side")
        entry = active_trade.get("entry_price") if active_trade.get("entry_price") is not None else active_trade.get("entry")
        stop = active_trade.get("stop_loss")
        t1 = active_trade.get("t1_target") if active_trade.get("t1_target") is not None else active_trade.get("t1")
        unrl = active_trade.get("unrealized_pts")
        mismatch_flag = next((f for f in flags if "ACTIVE_TRADE_SYMBOL_MISMATCH" in f), None)
        if mismatch_flag:
            action = "DO CHECK"
            reason = f"Rollover mismatch ({mismatch_flag}); manage {side} trade manually."
            setup_tag = "active_symbol_mismatch"
        elif any(
            k in f
            for f in flags
            for k in ("ACTIVE_TRADE_STOP_HIT", "ACTIVE_TRADE_RUNNER_TRAIL_HIT", "ACTIVE_TRADE_T2_HIT", "STOP_HIT_EXIT_NOW")
        ):
            action = "DO EXIT"
            if any("ACTIVE_TRADE_T2_HIT" in f for f in flags):
                reason = f"T2 target hit on {side} trade (LTP {ltp:.1f}); exit runner."
                setup_tag = "active_t2_hit"
            elif any("ACTIVE_TRADE_RUNNER_TRAIL_HIT" in f for f in flags):
                reason = f"15m runner trail stop {stop} hit on {side} trade (LTP {ltp:.1f})."
                setup_tag = "active_runner_hit"
            else:
                reason = f"Stop {stop} breached on {side} trade (LTP {ltp:.1f})."
                setup_tag = "active_stop_hit"
        elif any("T1_HIT_SCALE_50_MOVE_BE" in f for f in flags):
            action = "SCALE OUT"
            reason = f"T1 {t1} hit: book 50% and move stop to breakeven ({entry})."
            setup_tag = "active_t1_hit"
        elif any("TRAIL_STOP_RATCHETED" in f for f in flags):
            action = "MOVE STOP TO BE"
            reason = f"15m trail ratcheted stop to {stop} ({runner_mode})."
            setup_tag = "active_trail_move"
        else:
            action = "DO HOLD"
            unrl_txt = f"{float(unrl):+.1f} pts" if unrl is not None else "open"
            reason = f"Holding {side} ({unrl_txt}), SL {stop}, T1 {t1}, runner {runner_mode}."
            setup_tag = "active_hold"

    # 2) Risk lock check.
    elif guardrails.get("daily_loss_locked"):
        action = "DO WAIT"
        reason = f"Daily loss cap hit ({guardrails.get('lock_reason') or 'locked'}). No new trades."
        setup_tag = "daily_loss_locked"
    elif guardrails.get("remaining_trades_today") == 0:
        action = "DO WAIT"
        reason = "Max trades per day reached. Done for today."
        setup_tag = "max_trades_reached"

    # 3) Evaluate fresh v4 entry triggers.
    else:
        candidates = []
        tue = payload.get("tuesday_gamma_blast") or {}
        if tue.get("gamma_blast_active") and tue.get("direction") in ("LONG", "SHORT"):
            candidates.append((tue["direction"], "tuesday_gamma_blast", tue.get("flag") or "Tuesday gamma blast"))

        sfp = payload.get("sfp_signals") or {}
        ib_fade_ok = (payload.get("ib_regime") or {}).get("fade_allowed", True)
        for sig in sfp.get("signals") or []:
            is_5m = sig.get("timeframe") == "5m"
            if is_5m and (sfp.get("fade_vetoed_5m") or not ib_fade_ok):
                continue
            if sig.get("direction") in ("LONG", "SHORT"):
                candidates.append((sig["direction"], "v4_sfp", sig.get("flag") or "SFP signal"))

        pin_sigs = ((payload.get("amt_and_absorption") or {}).get("pinbar_absorption") or {}).get("signals") or []
        for ps in pin_sigs:
            if ps.get("direction") in ("LONG", "SHORT"):
                candidates.append((ps["direction"], "wall_pinbar_absorption", ps.get("flag") or "Wall pinbar absorption"))

        if any("SHORT_COVERING_SQUEEZE_LONG_ALERT" in f for f in flags):
            candidates.append(("LONG", "short_covering_squeeze", "Short-covering squeeze off support wall"))
        if any("LONG_UNWINDING_SHORT_ALERT" in f for f in flags):
            candidates.append(("SHORT", "long_unwinding", "Long-unwinding drop off resistance wall"))

        gap = payload.get("gap_playbook") or {}
        if gap.get("actionable") and gap.get("bias") in ("LONG", "SHORT"):
            candidates.append((gap["bias"], "gap_playbook", gap.get("flag") or gap.get("regime", "Gap playbook")))

        # Filter candidates against v4 hard vetoes & guardrails.
        veto_notes = []
        for cand_side, cand_tag, cand_reason in candidates:
            if cand_side == "SHORT" and session_win.get("no_naked_shorts"):
                veto_notes.append("Blocked SHORT past 15:15 IST")
                continue
            if cand_side == "LONG" and walls.get("dist_res") is not None and float(walls["dist_res"]) <= 25:
                veto_notes.append(f"No chase LONG within 25 pts of {walls.get('resistance')} wall")
                continue
            if cand_side == "SHORT" and walls.get("dist_sup") is not None and float(walls["dist_sup"]) <= 25:
                veto_notes.append(f"No chase SHORT within 25 pts of {walls.get('support')} wall")
                continue
            if vwap is not None:
                if cand_side == "SHORT" and ltp > float(vwap) and green >= 7:
                    veto_notes.append(f"Blocked counter-trend SHORT above VWAP with {green}/{total_b} green")
                    continue
                if cand_side == "LONG" and ltp < float(vwap) and green <= 3:
                    veto_notes.append(f"Blocked counter-trend LONG below VWAP with {green}/{total_b} green")
                    continue

            stop_pts = round(30.0 * stop_mult, 1)
            t1_pts = round(max(stop_pts * 1.6, 45.0), 1)
            side = cand_side
            action = "DO LONG" if cand_side == "LONG" else "DO SHORT"
            entry = round(ltp, 1)
            stop = round(ltp - stop_pts, 1) if cand_side == "LONG" else round(ltp + stop_pts, 1)
            t1 = round(ltp + t1_pts, 1) if cand_side == "LONG" else round(ltp - t1_pts, 1)
            setup_tag = cand_tag
            reason = cand_reason
            break

        if action == "DO WAIT" and veto_notes:
            reason = f"Filtered out: {veto_notes[0]}."

    held_opt_contract = (active_trade.get("option_contract") or "").strip() if active_trade else ""
    if held_opt_contract:
        snap_opt = _pick_groww_option(payload, side)
        if snap_opt and snap_opt.get("contract_id") == held_opt_contract:
            groww_opt = snap_opt
            opt_str = format_groww_option(groww_opt)
        else:
            entry_opt_ltp = active_trade.get("option_entry_ltp")
            groww_opt = {"contract_id": held_opt_contract, "display": held_opt_contract, "ltp": entry_opt_ltp}
            opt_str = f"{held_opt_contract} (held @ {float(entry_opt_ltp):.1f})" if entry_opt_ltp not in (None, "") else f"{held_opt_contract} (held)"
    else:
        groww_opt = _pick_groww_option(payload, side)
        opt_str = format_groww_option(groww_opt)

    if entry is not None and stop is not None and t1 is not None:
        levels_str = f"Entry {_fmt_price(entry)} | SL {_fmt_price(stop)} | T1 {_fmt_price(t1)}"
    else:
        levels_str = f"LTP {_fmt_price(ltp)} | VWAP {_fmt_price(vwap)}"

    one_liner = f"[{time_ist}] {action} | {symbol} {levels_str} | {opt_str}"
    oi_3m = float(payload.get("oi_3m") or 0.0)
    oi_15m = float(payload.get("oi_15m") or 0.0)
    order_flow_read = (
        f"Day: {day_type} | Breadth: {green}/{total_b} | Basis: {breadth.get('basis') if breadth.get('basis') is not None else '-'} | "
        f"OI 3m/15m: {oi_3m:+.0f}/{oi_15m:+.0f} | {reason}"
    )
    signature = f"{action}|{side or 'NONE'}|{setup_tag}"

    return {
        "action": action,
        "side": side,
        "entry": entry,
        "stop": stop,
        "t1": t1,
        "runner_mode": runner_mode,
        "setup_tag": setup_tag,
        "reason": reason,
        "groww_option": groww_opt,
        "groww_option_text": opt_str,
        "one_liner": one_liner,
        "order_flow_read": order_flow_read,
        "signature": signature,
        "is_actionable": action != "DO WAIT",
    }


def make_demo_payload(now: datetime.datetime | None = None) -> dict:
    """Create a realistic offline v4 snapshot so users can test CLI/GUI outside market hours."""
    now = now or datetime.datetime.now(eng.IST)
    return {
        "engine_version": eng.ENGINE_VERSION,
        "time_ist": now.strftime("%I:%M %p IST"),
        "symbol": "NIFTY26DECFUT",
        "futures_rollover": {
            "active_symbol": "NIFTY26DECFUT",
            "expiry_date": "2026-12-29",
            "rollover_recommended": False,
        },
        "ltp": 26018.5,
        "high": 26045.0,
        "low": 25920.0,
        "volume": 148200,
        "dvol_3m": 4250,
        "oi": 182450,
        "oi_3m": 620,
        "oi_15m": 1840,
        "buy_qty": 91200,
        "sell_qty": 64800,
        "sell_buy_ratio": 0.71,
        "orb_high": 25990.0,
        "orb_low": 25925.0,
        "nearest_walls": {"support": 25900, "dist_sup": 118.5, "resistance": 26100, "dist_res": 81.5},
        "vwap_profile": {
            "source": "groww_1m_bars",
            "vwap": 25972.4,
            "plus_1sd": 26012.0,
            "minus_1sd": 25932.8,
            "plus_2sd": 26051.6,
            "minus_2sd": 25893.2,
            "dpoc": 25970,
            "dvah": 26005,
            "dval": 25935,
            "bars_used": 62,
            "total_volume": 148200,
        },
        "prior_structure": {
            "prior_date": "2026-12-11",
            "pdh": 26057.4,
            "pdl": 25670.0,
            "pdc": 26014.0,
            "prior_poc": 25890.0,
            "prior_vah": 25985.0,
            "prior_val": 25795.0,
            "wednesday_weekly_open": 25960.0,
        },
        "options_walls": {
            "pricing_ref": "SPOT",
            "atm": 25950,
            "pcr": 1.18,
            "call_wall": 26100,
            "call_wall_3m": -820,
            "put_wall": 25900,
            "put_wall_3m": 1140,
            "gamma_walls": {
                "call_gamma_wall": 26100,
                "call_gamma_wall_gex": 485.2,
                "call_gamma_wall_3m": -820,
                "put_gamma_wall": 25900,
                "put_gamma_wall_gex": 592.7,
                "put_gamma_wall_3m": 1140,
            },
            "straddle_range": {
                "atm_straddle_px": 228.0,
                "minus_05sd": 25824.0,
                "plus_05sd": 26052.0,
                "minus_1sd": 25710.0,
                "plus_1sd": 26166.0,
            },
            "skew_25d": {"skew_25d_pts": 1.4, "skew_regime": "BALANCED"},
            "groww_options": {
                "expiry": "2026-12-15",
                "lot_size": 65,
                "long_pick": {
                    "contract_id": "NIFTY26D1525900CE",
                    "display": "NIFTY 15 Dec 25900 Call",
                    "strike": 25900,
                    "side": "CE",
                    "ltp": 148.5,
                    "lot_cost": 9652.5,
                    "moneyness": "ITM",
                    "iv_pct": 13.4,
                    "delta": 0.61,
                    "theta_per_day": -18.4,
                    "quality_grade": "GOOD",
                    "quality_warnings": [],
                },
                "short_pick": {
                    "contract_id": "NIFTY26D1526000PE",
                    "display": "NIFTY 15 Dec 26000 Put",
                    "strike": 26000,
                    "side": "PE",
                    "ltp": 132.0,
                    "lot_cost": 8580.0,
                    "moneyness": "ITM",
                    "iv_pct": 14.1,
                    "delta": -0.57,
                    "theta_per_day": -17.2,
                    "quality_grade": "GOOD",
                    "quality_warnings": [],
                },
            },
        },
        "breadth": {
            "green": 8,
            "total": 10,
            "weighted_pct": 0.64,
            "basis": 80.5,
            "basis_3m": 2.4,
            "leaders": [
                {"name": "HDFCBANK", "price": 1792.0, "pct": 1.15},
                {"name": "ICICIBANK", "price": 1345.0, "pct": 0.92},
                {"name": "RELIANCE", "price": 1298.0, "pct": 0.74},
            ],
            "laggards": [{"name": "ITC", "price": 468.0, "pct": -0.22}],
        },
        "day_type": "TREND_UP",
        "trend_runner": {
            "trail_15m_low": 25982.0,
            "trail_15m_high": 26048.0,
            "runner_mode": "UNCAPPED_TRAIL_15M",
            "lift_1424_absorption_exit": False,
            "source": "demo_offline",
        },
        "session_window": {
            "name": "OPENING_DRIVE",
            "priority": "HIGH",
            "strict_chop_filter": False,
            "no_naked_shorts": False,
        },
        "sfp_signals": {
            "signals": [
                {
                    "timeframe": "5m",
                    "level_name": "PDL",
                    "direction": "LONG",
                    "depth_pts": 16.0,
                    "flag": "PDL_SHALLOW_SFP_LONG (16.0pts reclaimed in 2 bars)",
                }
            ],
            "vetoes": [],
            "fade_vetoed_5m": False,
        },
        "htf_levels": {"prior_month": "2026-11", "pmh": 26250.0, "pml": 25100.0, "atr_14": 185.0, "rv_20_pct": 12.1},
        "gap_playbook": {"regime": "FLAT_OPEN", "gap_pct": 0.08, "bias": None, "actionable": False, "is_turn_of_month_sip": False},
        "ib_regime": {"regime": "NORMAL", "ib_high": 26020.0, "ib_low": 25920.0, "ib_atr_ratio": 0.54, "fade_allowed": True},
        "vix_vrp_regime": {"regime": "BALANCED_ORB", "india_vix": 13.6, "vrp": 1.5, "stop_multiplier": 1.0, "uncapped_runner": False, "spot_dn_vix_up_warning": False, "flags": []},
        "tuesday_gamma_blast": {"is_tuesday_expiry": False, "gamma_blast_active": False, "lift_1424_absorption_exit": False, "direction": None},
        "tod_calendar": {
            "session_window": {"name": "OPENING_DRIVE", "priority": "HIGH", "strict_chop_filter": False, "no_naked_shorts": False},
            "trading_days_to_monthly_expiry": 11,
            "is_monthly_t_minus_3": False,
            "flags": [],
        },
        "amt_and_absorption": {
            "prior_day_poor_extremes": {"poor_high": True, "poor_low": False, "high": 26057.4, "low": 25670.0},
            "today_poor_extremes": {"poor_high": False, "poor_low": False},
            "pinbar_absorption": {"detected": False, "signals": []},
        },
        "trade_state": eng.load_state(now.strftime("%Y-%m-%d")).get("trade_state"),
        "risk_guardrails": {
            "config": eng.load_risk_config(),
            "remaining_trades_today": 4,
            "remaining_loss_budget_pts": 60.0,
            "daily_loss_locked": False,
            "lock_reason": None,
        },
        "global_pulse": {
            "role": "DISPLAY_ONLY_NO_VETO",
            "veto_weight": 0.0,
            "india_vix": {"price": 13.6, "pct": -1.4},
            "nasdaq_fut": {"price": 21840.0, "pct": 0.42},
            "usdinr": {"price": 84.82, "pct": 0.05},
        },
        "pro_flags": [
            "PDL_SHALLOW_SFP_LONG (16.0pts reclaimed in 2 bars)",
            "ABOVE_VWAP (+46.1pts)",
            "CALL_WRITERS_COVERING_26100 (-820 3m)",
            "PUT_WALL_DEFENDING_25900 (+1140 3m)",
            "PRIOR_POOR_HIGH_MAGNET (26057.4; 72.7% next-day exceed)",
        ],
        "markets": {"^NSEI": {"price": 25938.0, "pct": 0.58}},
    }


def run_cycle(
    symbol: str = "AUTO",
    prev_signature: str | None = None,
    bridge_cfg: claude_bridge.BridgeConfig | None = None,
    alert_cfg: alerts.AlertConfig | None = None,
    demo: bool = False,
    enable_alerts: bool = True,
    tick_fn=None,
    bridge_runner=None,
    alert_runner=None,
    alert_opener=None,
) -> dict:
    """Execute one complete 3-minute watcher cycle: fetch -> evaluate -> Claude bridge -> alerts."""
    if demo:
        payload = make_demo_payload()
    else:
        fn = tick_fn or eng.run
        payload = fn(symbol)

    det_call = evaluate_action_call(payload)
    edges = summarize_nine_edges(payload)
    curr_sig = det_call["signature"]
    setup_changed = prev_signature != curr_sig

    ai_result = claude_bridge.enhance_setup_call(
        payload=payload,
        deterministic_call=det_call,
        prev_signature=prev_signature,
        current_signature=curr_sig,
        config=bridge_cfg,
        runner=bridge_runner,
    )

    alert_result = {"ok": True, "channels": [], "skipped": True}
    if enable_alerts and setup_changed and det_call["is_actionable"]:
        title = f"Nifty v4: {det_call['action']} ({payload.get('symbol')})"
        msg = det_call["one_liner"]
        urgency = "high" if det_call["action"] in ("DO LONG", "DO SHORT", "DO EXIT", "SCALE OUT") else "normal"
        alert_result = alerts.dispatch_alert(
            title=title,
            message=msg,
            urgency=urgency,
            config=alert_cfg,
            runner=alert_runner,
            opener=alert_opener,
        )

    return {
        "payload": payload,
        "action_call": det_call,
        "edges": edges,
        "ai_bridge": ai_result,
        "alerts": alert_result,
        "setup_changed": setup_changed,
        "signature": curr_sig,
    }


def format_terminal_output(cycle: dict) -> str:
    """Format the visible 3-minute terminal update (always 1-line action call + short read)."""
    call = cycle["action_call"]
    ai = cycle["ai_bridge"]
    lines = [call["one_liner"]]
    lines.append(f"  Read: {call['order_flow_read']}")
    active_edges = [f"E{e['id']}:{e['headline']}" for e in cycle["edges"] if e["status"] in ("ACTIVE", "VETO")]
    if active_edges:
        lines.append(f"  Edges: {' | '.join(active_edges[:5])}")
    if ai.get("used_ai"):
        ai_lines = [ln.strip() for ln in (ai.get("text") or "").splitlines() if ln.strip()]
        if ai_lines:
            lines.append(f"  [{ai.get('provider', 'claude').upper()}] {' // '.join(ai_lines[:2])}")
    elif ai.get("fallback_reason") and not ai.get("skipped"):
        lines.append(f"  [AI fallback: {ai['fallback_reason']} -> deterministic v4]")
    return "\n".join(lines)


def launch_desktop_app(
    url: str,
    which_fn=None,
    popen_fn=None,
    browser_open_fn=None,
) -> dict:
    """Launch NiftyBot in a standalone Edge/Chrome --app window, falling back to browser."""
    find_bin = which_fn or shutil.which
    spawn = popen_fn or subprocess.Popen
    open_browser = browser_open_fn or webbrowser.open

    candidates = ("msedge", "chrome", "google-chrome", "chromium", "chromium-browser")
    binary = None
    for name in candidates:
        found = find_bin(name)
        if found:
            binary = found
            break

    if binary is None and which_fn is None and os.name == "nt":
        win_paths = (
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        )
        for path in win_paths:
            if os.path.exists(path):
                binary = path
                break

    if binary:
        try:
            spawn([binary, f"--app={url}"])
            return {"ok": True, "mode": "desktop_app", "binary": binary, "url": url}
        except Exception:
            pass

    try:
        opened = bool(open_browser(url))
    except Exception:
        opened = False
    return {"ok": opened, "mode": "browser_fallback", "binary": None, "url": url}


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="NiftyBot v4 Local 3-Minute Watcher CLI, Web & Desktop App")
    p.add_argument("--symbol", default="AUTO", help="Futures symbol or AUTO (default: AUTO)")
    p.add_argument("--interval", type=int, default=180, help="Refresh interval in seconds (default: 180)")
    p.add_argument("--once", action="store_true", help="Run a single tick and exit")
    p.add_argument("--demo", action="store_true", help="Use offline demo snapshot (no live network needed)")
    p.add_argument("--json", action="store_true", help="Print full cycle result as JSON")
    p.add_argument("--no-alerts", action="store_true", help="Disable desktop and phone alerts")
    p.add_argument(
        "--provider",
        default=None,
        choices=list(claude_bridge.SUPPORTED_PROVIDERS),
        help="AI bridge provider (default: claude CLI subscription bridge)",
    )
    p.add_argument("--gui", action="store_true", help="Start local NiftyBot web app on http://127.0.0.1:8765")
    p.add_argument("--app", action="store_true", help="Start NiftyBot in standalone Edge/Chrome --app desktop window")
    p.add_argument("--port", type=int, default=8765, help="Web GUI port (default: 8765)")
    p.add_argument("--no-browser", action="store_true", help="Do not auto-open browser/window in --gui or --app mode")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    bridge_cfg = claude_bridge.BridgeConfig.from_env(provider=args.provider)
    alert_cfg = alerts.AlertConfig.from_env()

    if args.gui or args.app:
        import web_ui

        url = f"http://127.0.0.1:{args.port}"
        mode_lbl = "Desktop App" if args.app else "Web App"
        print(f"NiftyBot v4 {mode_lbl} running at {url} (interval {args.interval}s, AI provider: {bridge_cfg.provider})", flush=True)
        if not args.no_browser:
            if args.app:
                launch_desktop_app(url)
            else:
                try:
                    webbrowser.open(url)
                except Exception:
                    pass
        web_ui.serve_dashboard(
            host="127.0.0.1",
            port=args.port,
            symbol=args.symbol,
            interval_sec=args.interval,
            bridge_cfg=bridge_cfg,
            alert_cfg=alert_cfg,
            demo=args.demo,
            enable_alerts=not args.no_alerts,
        )
        return 0

    prev_sig = None
    while True:
        try:
            cycle = run_cycle(
                symbol=args.symbol,
                prev_signature=prev_sig,
                bridge_cfg=bridge_cfg,
                alert_cfg=alert_cfg,
                demo=args.demo,
                enable_alerts=not args.no_alerts,
            )
            prev_sig = cycle["signature"]
            if args.json:
                print(json.dumps(cycle, indent=2), flush=True)
            else:
                print(format_terminal_output(cycle), flush=True)
        except KeyboardInterrupt:
            print("\nStopped Nifty v4 watcher.", flush=True)
            return 0
        except Exception as exc:
            print(f"[ERROR] Watcher tick failed: {exc}", file=sys.stderr, flush=True)

        if args.once:
            return 0
        try:
            time.sleep(max(args.interval, 5))
        except KeyboardInterrupt:
            print("\nStopped Nifty v4 watcher.", flush=True)
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
