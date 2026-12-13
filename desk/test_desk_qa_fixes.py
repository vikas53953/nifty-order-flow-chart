#!/usr/bin/env python3
"""Unit tests covering all 4 Phase 3 QA replay fixes (live feed, JSON schema, full-day memory, v4 playbook)."""
from __future__ import annotations

import datetime
import json
import os
import sys
import tempfile
import time
import unittest

DESK_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(DESK_DIR)
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from desk.backend.cli_router import (
    CLIFailoverRouter,
    _build_handoff_prompt,
    _parse_codex_or_gemini_output,
    _try_parse_json_object,
    build_intraday_session_memory,
)
from desk.backend.db import DeskDB
from desk.backend.orchestrator import DEFAULT_BOT_SPECS, DeskOrchestrator
from desk.backend.scheduler import RawTickScheduler
from desk.mcp_servers import mcp_market_data
from engine import live_engine as _le

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


class _FakeProc:
    def __init__(self, stdout: str, returncode: int = 0, stderr: str = "") -> None:
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = stderr


def _sample_groww_option_chain() -> dict:
    chains = []
    for strike in (25700, 25800, 25850, 25900, 25950, 26000, 26100):
        ce_oi = 4_500_000 if strike == 26000 else 1_200_000
        pe_oi = 4_200_000 if strike == 25700 else 1_500_000
        chains.append(
            {
                "strikePrice": strike * 100,
                "callOption": {
                    "openInterest": ce_oi,
                    "prevOpenInterest": ce_oi + 50_000,
                    "ltp": max(20.0, 25925.0 - strike + 120.0),
                    "dayChangePerc": 4.2,
                    "longDisplayName": f"NIFTY 15 Dec {strike} CE",
                    "growwContractId": f"NIFTY26D15{strike}CE",
                },
                "putOption": {
                    "openInterest": pe_oi,
                    "prevOpenInterest": pe_oi - 40_000,
                    "ltp": max(20.0, strike - 25925.0 + 115.0),
                    "dayChangePerc": -3.1,
                    "longDisplayName": f"NIFTY 15 Dec {strike} PE",
                    "growwContractId": f"NIFTY26D15{strike}PE",
                },
            }
        )
    return {
        "optionChain": {
            "expiryDetailsDto": {
                "currentExpiry": "2026-12-15",
                "expiryLotSize": 65,
                "expiryDates": ["2026-12-15", "2026-12-22", "2026-12-29"],
            },
            "optionChains": chains,
        }
    }


def _sample_1m_candles(day_dt: datetime.datetime) -> list[list]:
    base_ts = int(day_dt.replace(hour=9, minute=15, second=0, microsecond=0).timestamp())
    return [
        [base_ts + 0, 25910.0, 25930.0, 25900.0, 25920.0, 1000],
        [base_ts + 60, 25920.0, 25940.0, 25915.0, 25935.0, 1500],
        [base_ts + 120, 25935.0, 25955.0, 25930.0, 25945.0, 2000],
    ]


def _sample_weekly_5m_candles(day_dt: datetime.datetime) -> list[list]:
    prior_day = day_dt - datetime.timedelta(days=1)
    p_ts = int(prior_day.replace(hour=9, minute=15, second=0, microsecond=0).timestamp())
    return [
        [p_ts + 0, 25850.0, 26040.0, 25810.0, 25895.0, 5000],
        [p_ts + 300, 25895.0, 25920.0, 25880.0, 25905.0, 4000],
    ]


class TestGap1LiveMarketFeedAndScheduler(unittest.TestCase):
    """Gap 1: Real Groww + Yahoo raw sensor fetch wired into mcp_market_data & scheduler."""

    def setUp(self):
        with mcp_market_data._CACHE_LOCK:
            mcp_market_data._PREV_OC_MAP = {}
            mcp_market_data._LAST_VALID_OC = None
            mcp_market_data._LAST_VALID_OC_DATE = None
            mcp_market_data._LAST_VALID_OC_EXPIRY = None
            mcp_market_data._LAST_FUT_OI = None
            mcp_market_data._LAST_FUT_OI_KEY = None

    def test_live_raw_tick_fetches_groww_and_yahoo_without_trade_rules(self):
        now_ist = datetime.datetime(2026, 12, 14, 10, 15, tzinfo=IST)

        def fake_fq(sym):
            return {
                "ltp": 25945.0,
                "high": 25960.0,
                "low": 25895.0,
                "openInterest": 14_500_000,
                "volume": 95_000,
                "totalBuyQty": 250_000,
                "totalSellQty": 180_000,
            }

        def fake_candles(sym, range_kind="daily", interval_min=1):
            if range_kind == "daily":
                return _sample_1m_candles(now_ist)
            return _sample_weekly_5m_candles(now_ist)

        def fake_yahoo(sym):
            if sym == "^NSEI":
                return sym, {"price": 25922.5, "pct": 0.45, "open": 25880.0, "prev_close": 25806.0, "first_30m_pct": 0.2}
            if sym == "^NSEBANK":
                return sym, {"price": 54110.0, "pct": 0.62, "open": 53800.0, "prev_close": 53776.0, "first_30m_pct": 0.3}
            if sym == "^INDIAVIX":
                return sym, {"price": 13.85, "pct": -1.4, "open": 14.0, "prev_close": 14.05, "first_30m_pct": -0.5}
            # 8 green, 2 red across TOP10
            red_syms = {"INFY.NS", "TCS.NS"}
            pct = -0.55 if sym in red_syms else 0.85
            return sym, {"price": 1500.0, "pct": pct, "open": 1490.0, "prev_close": 1488.0, "first_30m_pct": 0.1}

        snap = mcp_market_data.get_raw_tick(
            demo=False,
            now=now_ist,
            fetchers={
                "fetch_futures_quote": fake_fq,
                "fetch_groww_candles": fake_candles,
                "fetch_option_chain_raw": _sample_groww_option_chain,
                "fetch_yahoo": fake_yahoo,
            },
        )

        self.assertTrue(snap["feed_fresh"])
        self.assertEqual(snap["symbol"], "NIFTY26DECFUT")
        self.assertEqual(snap["fut_ltp"], 25945.0)
        self.assertEqual(snap["spot_ltp"], 25922.5)
        self.assertEqual(snap["basis"], 22.5)
        self.assertIsNotNone(snap["vwap"])
        self.assertIsNotNone(snap["sd_bands"]["plus_1sd"])
        self.assertIsNotNone(snap["sd_bands"]["plus_2sd"])
        self.assertEqual(snap["prior_levels"]["pdh"], 26040.0)
        self.assertEqual(snap["prior_levels"]["pdl"], 25810.0)
        self.assertEqual(snap["call_wall"], 26000)
        self.assertEqual(snap["put_wall"], 25700)
        self.assertEqual(snap["ce"]["strike"], 25900)
        self.assertEqual(snap["pe"]["strike"], 25950)
        self.assertEqual(snap["bank_nifty"]["price"], 54110.0)
        self.assertEqual(snap["india_vix"]["price"], 13.85)
        self.assertEqual(snap["top10_breadth"]["green"], 8)
        self.assertEqual(snap["top10_breadth"]["red"], 2)
        self.assertEqual(snap["fetch_errors"], [])
        # Pure AI-First: zero Python trade or wake-gate fields
        for forbidden in ("python_trade_signal", "wake_gate_passed", "skip_ai"):
            self.assertNotIn(forbidden, snap)

    def test_live_raw_tick_handles_endpoint_timeout_cleanly(self):
        now_ist = datetime.datetime(2026, 12, 14, 10, 18, tzinfo=IST)

        def slow_fq(sym):
            time.sleep(0.5)
            return {"ltp": 25900.0}

        def failing_oc():
            raise RuntimeError("Groww OC 503")

        def ok_yahoo(sym):
            if sym == "^NSEI":
                return sym, {"price": 25910.0, "pct": 0.2, "open": 25890.0, "prev_close": 25860.0, "first_30m_pct": 0.1}
            return sym, None

        snap = mcp_market_data.get_raw_tick(
            demo=False,
            now=now_ist,
            timeout_sec=0.08,
            fetchers={
                "fetch_futures_quote": slow_fq,
                "fetch_groww_candles": lambda *a, **k: [],
                "fetch_option_chain_raw": failing_oc,
                "fetch_yahoo": ok_yahoo,
            },
        )
        self.assertFalse(snap["feed_fresh"])
        self.assertIsNone(snap["fut_ltp"])
        self.assertEqual(snap["spot_ltp"], 25910.0)
        self.assertTrue(any("futures_quote: timeout" in e for e in snap["fetch_errors"]))
        self.assertTrue(any("option_chain" in e for e in snap["fetch_errors"]))

    def test_scheduler_degrades_gracefully_if_fetch_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = DeskDB(os.path.join(tmp, "desk.db"), jsonl_path=os.path.join(tmp, "metrics.jsonl"))
            seen = []

            def boom():
                raise TimeoutError("upstream timeout")

            sched = RawTickScheduler(
                db=db,
                fetch_raw_fn=boom,
                on_tick_ai_fn=lambda s: seen.append(s) or {"ok": True},
                interval_sec=180,
            )
            res = sched.run_once()
            self.assertFalse(res["raw_snapshot"]["feed_fresh"])
            self.assertEqual(len(seen), 1)
            self.assertTrue(res["raw_snapshot"]["fetch_errors"])


class TestGap2JsonSchemaAndGeminiStdin(unittest.TestCase):
    """Gap 2: Structured JSON output schema in playbook/prompt/orchestrator + Gemini stdin safety."""

    def test_handoff_prompt_includes_required_json_schema_keys(self):
        prompt = _build_handoff_prompt(
            playbook_md="# Nifty",
            recent_turns=[],
            user_prompt='{"fut_ltp": 25945.0}',
            response_schema="nifty_tick",
        )
        for key in ("action_call", "order_flow_read", "setup_changed", "card", "tools_used", "active_trade"):
            self.assertIn(f'"{key}"', prompt)

    def test_try_parse_json_handles_prose_wrapped_json(self):
        raw = 'Sure, here is the tick output:\n{"action_call": "DO WAIT", "order_flow_read": "Quiet tape", "setup_changed": false, "card": null, "tools_used": ["mcp:groww_raw_tick"]}\nDone.'
        parsed = _try_parse_json_object(raw)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["action_call"], "DO WAIT")
        self.assertEqual(parsed["order_flow_read"], "Quiet tape")

    def test_orchestrator_parses_order_flow_read_and_tools_used(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = DeskDB(os.path.join(tmp, "desk.db"))
            seen_cmds = []

            def fake_cli(cmd, **kwargs):
                seen_cmds.append((cmd, kwargs.get("input", "")))
                payload = {
                    "action_call": "DO LONG — NIFTY26DECFUT @ 25,945 | SL 25,905 | T1 26,010 | Groww: 25900 CE @ Rs 166.55",
                    "order_flow_read": "VWAP reclaim with 8/10 heavyweights green and 26,000 CE unwind.",
                    "setup_changed": True,
                    "setup_signature": "DO LONG|TREND_UP|25900CE",
                    "tools_used": ["mcp:groww_raw_tick", "mcp:option_chain_oi"],
                    "active_trade": {"side": "LONG", "entry": 25945.0, "sl": 25905.0, "t1": 26010.0, "t1_hit": False},
                    "card": {
                        "setup": "TREND_UP",
                        "action": "DO LONG",
                        "groww_option": "NIFTY 15 Dec 25900 CE @ Rs 166.55",
                        "absorption": "25,900 PE defense",
                        "exhaustion": "Shorts trapped",
                        "delta_flip": "+8/10 breadth",
                        "trapped_traders": "VWAP shorts",
                        "flow": "26,000 CE unwind",
                        "day_bias": "TREND_UP",
                        "plan": "50% at T1, trail 15m low",
                        "context": "Above VWAP 25,928",
                        "direction": "LONG",
                    },
                }
                return _FakeProc(json.dumps(payload))

            router = CLIFailoverRouter(db=db, runner=fake_cli)
            orch = DeskOrchestrator(db=db, router=router, playbooks_dir=os.path.join(tmp, "pb"))
            res = orch.handle_nifty_tick(mcp_market_data.get_raw_tick(demo=True))
            msg1, msg2 = res["messages"]
            self.assertIn("DO LONG", msg1["content_md"])
            self.assertIn("VWAP reclaim", msg2["content_md"])
            self.assertNotEqual(msg1["content_md"], msg2["content_md"])
            self.assertEqual(msg2["tool_calls"], ["mcp:groww_raw_tick", "mcp:option_chain_oi"])
            self.assertIsNotNone(msg2["card_json"])
            self.assertEqual(msg2["card_json"]["direction"], "LONG")

            # Gemini command uses empty -p and passes large prompt via stdin (no Windows 8,191-char overflow)
            big_prompt = "X" * 15000
            gem_cmd = router._build_command("gemini", session_id=None, prompt=big_prompt)
            self.assertEqual(gem_cmd, ["gemini", "-p", ""])
            self.assertLess(len(" ".join(gem_cmd)), 100)


class TestGap3FullDayIntradayMemory(unittest.TestCase):
    """Gap 3: Full-day rolling session memory (ORB, session H/L, active trade, day P&L, compact ticks)."""

    def test_build_intraday_session_memory_computes_orb_session_range_and_trade(self):
        ticks = [
            {"ts_ist": "2026-12-14 09:18:00 IST", "fut_ltp": 25850.0, "fut_high": 25870.0, "fut_low": 25830.0, "vwap": 25848.0, "atm_pcr": 0.95, "call_wall": 26000, "put_wall": 25700, "top10_breadth": {"green": 6, "total": 10}},
            {"ts_ist": "2026-12-14 09:27:00 IST", "fut_ltp": 25885.0, "fut_high": 25895.0, "fut_low": 25840.0, "vwap": 25862.0, "atm_pcr": 1.05, "call_wall": 26000, "put_wall": 25700, "top10_breadth": {"green": 7, "total": 10}},
            {"ts_ist": "2026-12-14 11:30:00 IST", "fut_ltp": 25990.0, "fut_high": 26015.0, "fut_low": 25970.0, "vwap": 25930.0, "atm_pcr": 1.22, "call_wall": 26100, "put_wall": 25800, "top10_breadth": {"green": 9, "total": 10}},
        ]
        mem = build_intraday_session_memory(
            tick_snapshots=ticks,
            messages=[],
            daily_pnl_pts=34.5,
            active_trade={"side": "LONG", "entry": 25900.0, "sl": 25860.0, "t1": 25965.0, "t1_hit": True},
        )
        self.assertEqual(mem["ticks_today"], 3)
        self.assertEqual(mem["orb_915_930"], {"high": 25895.0, "low": 25830.0})
        self.assertEqual(mem["session_range"], {"high": 26015.0, "low": 25830.0})
        self.assertEqual(mem["daily_pnl_pts"], 34.5)
        self.assertEqual(mem["active_trade"]["entry"], 25900.0)
        self.assertEqual(len(mem["compact_tick_history"]), 3)

    def test_active_trade_and_orb_survive_past_9_minutes_and_codex_failover(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = DeskDB(os.path.join(tmp, "desk.db"))
            prompts_seen = []
            mode = {"fail_claude": False}

            def fake_cli(cmd, **kwargs):
                prompts_seen.append((cmd[0], kwargs.get("input", "")))
                if cmd[0] == "claude" and mode["fail_claude"]:
                    return _FakeProc("", returncode=1, stderr="429 Too Many Requests")
                if len(prompts_seen) == 1:
                    out = {
                        "action_call": "DO LONG — NIFTY26DECFUT @ 25,900 | SL 25,860 | T1 25,965",
                        "order_flow_read": "ORB breakout above 25,895.",
                        "setup_changed": True,
                        "tools_used": ["mcp:groww_raw_tick"],
                        "active_trade": {"side": "LONG", "entry": 25900.0, "sl": 25860.0, "t1": 25965.0, "t1_hit": False},
                        "card": {"setup": "ORB LONG", "action": "DO LONG"},
                    }
                else:
                    out = {
                        "action_call": "DO HOLD — NIFTY26DECFUT @ 25,940 | Runner open",
                        "order_flow_read": "Holding above VWAP.",
                        "setup_changed": False,
                        "tools_used": ["mcp:groww_raw_tick"],
                        "active_trade": {"side": "LONG", "entry": 25900.0, "sl": 25860.0, "t1": 25965.0, "t1_hit": False},
                        "card": None,
                    }
                return _FakeProc(json.dumps(out))

            router = CLIFailoverRouter(db=db, runner=fake_cli)
            orch = DeskOrchestrator(db=db, router=router, playbooks_dir=os.path.join(tmp, "pb"), daily_pnl_pts=18.5)

            # Emit 8 ticks (24 minutes — far past the old 9-minute 6-turn limit)
            times = ["09:18", "09:24", "09:30", "09:36", "09:42", "09:48", "09:54", "10:00"]
            for i, hhmm in enumerate(times):
                snap = mcp_market_data.get_raw_tick(demo=True)
                snap["ts_ist"] = f"2026-12-14 {hhmm}:00 IST"
                snap["fut_ltp"] = 25880.0 + i * 10.0
                snap["fut_high"] = 25890.0 + i * 10.0
                snap["fut_low"] = 25860.0 + i * 5.0
                db.record_tick_snapshot(snap)
                if i == len(times) - 1:
                    mode["fail_claude"] = True
                orch.handle_nifty_tick(snap)

            # Final turn failed over to Codex and STILL received ORB H/L, active trade entry, day P&L, and full tick history
            last_provider, last_prompt = prompts_seen[-1]
            self.assertEqual(last_provider, "codex")
            self.assertIn("FULL-DAY INTRADAY SESSION MEMORY", last_prompt)
            self.assertIn("ORB (09:15-09:30 IST): High=25910.0 / Low=25860.0", last_prompt)
            self.assertIn("Day P&L (pts): 18.5", last_prompt)
            self.assertIn("25900.0", last_prompt)
            self.assertIn("09:18 | LTP=25880.0", last_prompt)
            self.assertIn("10:00 | LTP=25950.0", last_prompt)


class TestGap4V4PlaybookEdgesAndTraps(unittest.TestCase):
    """Gap 4: Playbook contains all 9 confirmed v4 edges, 5 debunked retail traps, risk rules, and JSON schema."""

    def test_nifty_playbook_contains_v4_edges_traps_risk_rules_and_schema(self):
        pb_path = os.path.join(DESK_DIR, "playbooks", "nifty.md")
        with open(pb_path, encoding="utf-8") as fh:
            text = fh.read()

        # Core risk & exit guidance
        for marker in ("-60 pt", "4 trades/day", "14:24 IST", "15–20 min", "+/-2SD", "1:1.5 R:R"):
            self.assertIn(marker, text, f"Missing core rule marker: {marker}")

        # All 9 confirmed v4 edges
        for edge_num in range(1, 10):
            self.assertIn(f"Edge {edge_num}", text, f"Missing Edge {edge_num} in nifty.md")

        # All 5 debunked retail traps
        for trap_marker in (
            "Nasdaq/S&P rally",
            "FII extreme short",
            "FII big futures buy",
            "India VIX spike",
            "20-day high breakout sweeps",
        ):
            self.assertIn(trap_marker, text, f"Missing debunked trap: {trap_marker}")

        # Required JSON schema keys
        for key in ('"action_call"', '"order_flow_read"', '"setup_changed"', '"card"', '"tools_used"'):
            self.assertIn(key, text, f"Missing JSON schema key: {key}")

        # DEFAULT_BOT_SPECS['nifty'] stays in sync with desk/playbooks/nifty.md
        nifty_spec = next(s for s in DEFAULT_BOT_SPECS if s["id"] == "nifty")
        self.assertIn("Edge 9", nifty_spec["default_md"])
        self.assertIn("order_flow_read", nifty_spec["default_md"])


class TestReviewRegressionFixes(unittest.TestCase):
    """Regression tests for Codex NDJSON parsing, OC cache expiry, rollover OI/VWAP, and trade persistence."""

    def setUp(self):
        with mcp_market_data._CACHE_LOCK:
            mcp_market_data._PREV_OC_MAP = {}
            mcp_market_data._LAST_VALID_OC = None
            mcp_market_data._LAST_VALID_OC_DATE = None
            mcp_market_data._LAST_VALID_OC_EXPIRY = None
            mcp_market_data._LAST_FUT_OI = None
            mcp_market_data._LAST_FUT_OI_KEY = None

    def test_codex_ndjson_fallback_extracts_agent_message_not_thread_started(self):
        reply_json = json.dumps(
            {
                "action_call": "DO LONG — NIFTY26DECFUT @ 25,945",
                "order_flow_read": "Clean VWAP reclaim.",
                "setup_changed": True,
                "tools_used": ["mcp:groww_raw_tick"],
            }
        )
        ndjson = "\n".join(
            [
                json.dumps({"type": "thread.started", "thread_id": "thr_123"}),
                json.dumps({"type": "turn.started"}),
                json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": reply_json}}),
                json.dumps({"type": "turn.completed"}),
            ]
        )
        extracted = _parse_codex_or_gemini_output(ndjson)
        parsed = _try_parse_json_object(extracted)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["action_call"], "DO LONG — NIFTY26DECFUT @ 25,945")

    def test_expired_option_chain_cache_not_reused_next_day_and_stale_flag_exposed(self):
        day1 = datetime.datetime(2026, 12, 15, 15, 20, tzinfo=IST)
        day2 = datetime.datetime(2026, 12, 16, 9, 18, tzinfo=IST)

        def ok_fq(sym):
            return {"ltp": 25945.0, "high": 25960.0, "low": 25900.0, "openInterest": 10_000_000}

        def ok_yahoo(sym):
            if sym == "^NSEI":
                return sym, {"price": 25922.0, "pct": 0.2}
            return sym, None

        snap1 = mcp_market_data.get_raw_tick(
            demo=False,
            now=day1,
            fetchers={
                "fetch_futures_quote": ok_fq,
                "fetch_groww_candles": lambda *a, **k: [],
                "fetch_option_chain_raw": _sample_groww_option_chain,
                "fetch_yahoo": ok_yahoo,
            },
        )
        self.assertFalse(snap1["option_chain_stale"])
        self.assertEqual(snap1["call_wall"], 26000)

        # Next day (past 2026-12-15 expiry) with blank option chain: must NOT reuse expired cache
        snap2 = mcp_market_data.get_raw_tick(
            demo=False,
            now=day2,
            fetchers={
                "fetch_futures_quote": ok_fq,
                "fetch_groww_candles": lambda *a, **k: [],
                "fetch_option_chain_raw": lambda: None,
                "fetch_yahoo": ok_yahoo,
            },
        )
        self.assertTrue(snap2["option_chain_stale"])
        self.assertIsNone(snap2["call_wall"])
        self.assertIsNone(snap2["ce"]["contract"])
        # Opening tick of a new day must NOT subtract yesterday's OI
        self.assertIsNone(snap2["fut_oi_3m"])

    def test_rollover_clears_outgoing_candles_and_resets_oi_baseline(self):
        # Rollover day: next-month futures has higher volume than current-month futures
        now_ist = datetime.datetime(2026, 12, 29, 10, 15, tzinfo=IST)

        def fake_fq(sym):
            if "DEC" in sym:
                return {"ltp": 25900.0, "openInterest": 5_000_000, "volume": 10_000}
            return {"ltp": 26050.0, "openInterest": 18_000_000, "volume": 250_000}

        def fake_candles(sym, range_kind="daily", interval_min=1):
            if "DEC" in sym:
                return _sample_1m_candles(now_ist) if range_kind == "daily" else _sample_weekly_5m_candles(now_ist)
            return []  # New rolled contract returns no candles yet

        # Seed prior OI on outgoing contract first
        with mcp_market_data._CACHE_LOCK:
            mcp_market_data._LAST_FUT_OI = 5_000_000.0
            mcp_market_data._LAST_FUT_OI_KEY = ("NIFTY26DECFUT", "2026-12-29")

        snap = mcp_market_data.get_raw_tick(
            demo=False,
            now=now_ist,
            fetchers={
                "fetch_futures_quote": fake_fq,
                "fetch_groww_candles": fake_candles,
                "fetch_option_chain_raw": lambda: None,
                "fetch_yahoo": lambda sym: (sym, {"price": 25920.0, "pct": 0.1} if sym == "^NSEI" else None),
            },
        )
        self.assertEqual(snap["symbol"], "NIFTY27JANFUT")
        # Must NOT compute 18M - 5M = +13M false jump across contract rollover
        self.assertIsNone(snap["fut_oi_3m"])
        # Must NOT keep outgoing contract's VWAP or prior levels
        self.assertIsNone(snap["vwap"])
        self.assertIsNone(snap["prior_levels"]["pdh"])

    def test_structured_active_trade_persists_across_orchestrator_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "desk.db")
            pb_dir = os.path.join(tmp, "pb")

            def open_cli(cmd, **kwargs):
                return _FakeProc(
                    json.dumps(
                        {
                            "action_call": "DO LONG — NIFTY26DECFUT @ 25,945 | SL 25,905 | T1 26,010",
                            "order_flow_read": "Breakout confirmed.",
                            "setup_changed": True,
                            "tools_used": ["mcp:groww_raw_tick"],
                            "active_trade": {
                                "side": "LONG",
                                "entry": 25945.0,
                                "sl": 25905.0,
                                "t1": 26010.0,
                                "contract": "NIFTY 15 Dec 25900 CE",
                                "t1_hit": False,
                            },
                            "card": {"setup": "ORB LONG", "action": "DO LONG"},
                        }
                    )
                )

            db1 = DeskDB(db_path)
            orch1 = DeskOrchestrator(db=db1, router=CLIFailoverRouter(db=db1, runner=open_cli), playbooks_dir=pb_dir)
            orch1.handle_nifty_tick(mcp_market_data.get_raw_tick(demo=True))

            # Simulate full process restart with a fresh DeskDB + DeskOrchestrator
            db2 = DeskDB(db_path)
            orch2 = DeskOrchestrator(db=db2, router=CLIFailoverRouter(db=db2, runner=open_cli), playbooks_dir=pb_dir)
            self.assertEqual(orch2._active_trade["entry"], 25945.0)
            self.assertEqual(orch2._active_trade["sl"], 25905.0)
            self.assertEqual(orch2._active_trade["t1"], 26010.0)
            self.assertEqual(orch2._active_trade["contract"], "NIFTY 15 Dec 25900 CE")


if __name__ == "__main__":
    unittest.main()
