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


class TestTradesTableAndRiskGuardrails(unittest.TestCase):
    """Survival Defect #1: SQLite trades table, -60 pt daily loss lock, max 4 trades/day, and logging API."""

    def test_sqlite_trades_table_created_and_loss_lock_fires_in_mcp_journal(self):
        import sqlite3
        from desk.mcp_servers import mcp_journal

        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "desk.db")
            db = DeskDB(db_path)

            with sqlite3.connect(db_path) as conn:
                cols = {row[1] for row in conn.execute("PRAGMA table_info(trades)").fetchall()}
            self.assertTrue({"id", "date", "dir", "pts", "mode", "contract", "note", "created_at"}.issubset(cols))

            today = datetime.datetime.now(IST).strftime("%Y-%m-%d")
            t1 = db.add_trade(direction="LONG", pts=-35.0, mode="paper", date=today, note="SL hit #1")
            self.assertEqual(t1["dir"], "LONG")
            self.assertEqual(t1["mode"], "paper")

            s1 = mcp_journal.get_journal_summary(db_path=db_path, date_ist=today)
            self.assertEqual(s1["today_net_pts"], -35.0)
            self.assertEqual(s1["today_trade_count"], 1)
            self.assertFalse(s1["daily_loss_lock_active"])
            self.assertFalse(s1["max_trades_lock_active"])

            db.add_trade(direction="SHORT", pts=-28.5, mode="live", date=today, note="SL hit #2")
            s2 = mcp_journal.get_journal_summary(db_path=db_path, date_ist=today)
            self.assertEqual(s2["today_net_pts"], -63.5)
            self.assertEqual(s2["today_trade_count"], 2)
            self.assertTrue(s2["daily_loss_lock_active"])
            self.assertTrue(s2["guardrails_active"])

            # Input validation rejects bad direction/mode/non-finite pts
            with self.assertRaises(ValueError):
                db.add_trade(direction="SIDEWAYS", pts=10.0)
            with self.assertRaises(ValueError):
                db.add_trade(direction="LONG", pts=10.0, mode="margin")
            with self.assertRaises(ValueError):
                db.add_trade(direction="LONG", pts=float("nan"))

    def test_trade_logging_endpoints_fire_loss_lock_and_max_4_trades_guardrail(self):
        import threading
        import urllib.error
        import urllib.request
        from desk.backend.main import create_desk_server

        with tempfile.TemporaryDirectory() as tmp:
            server, ctx = create_desk_server(
                host="127.0.0.1",
                port=0,
                db_path=os.path.join(tmp, "desk.db"),
                jsonl_path=os.path.join(tmp, "metrics.jsonl"),
                playbooks_dir=os.path.join(tmp, "pb"),
                demo=True,
            )
            th = threading.Thread(target=server.serve_forever, daemon=True)
            th.start()
            base = f"http://127.0.0.1:{ctx.port}"

            def req(method: str, path: str, body=None):
                data = json.dumps(body).encode("utf-8") if body is not None else None
                headers = {"Authorization": f"Bearer {ctx.boot_token}"}
                if data is not None:
                    headers["Content-Type"] = "application/json"
                r = urllib.request.Request(f"{base}{path}", data=data, headers=headers, method=method)
                try:
                    with urllib.request.urlopen(r, timeout=5) as resp:
                        return resp.status, json.loads(resp.read().decode("utf-8"))
                except urllib.error.HTTPError as exc:
                    return exc.code, json.loads(exc.read().decode("utf-8"))

            try:
                # Log 4 paper/live trades totaling -65.0 pts
                for i, pts in enumerate((-20.0, -15.0, -15.0, -15.0), start=1):
                    st, payload = req(
                        "POST",
                        "/api/trades",
                        {
                            "dir": "LONG" if i % 2 else "SHORT",
                            "pts": pts,
                            "mode": "paper",
                            "contract": "NIFTY 15 Dec 25900 CE",
                            "note": f"Test trade #{i}",
                        },
                    )
                    self.assertEqual(st, 201)
                    self.assertTrue(payload["ok"])

                # Both -60 pt daily loss lock AND max 4 trades/day lock must be active
                st_j, j_data = req("GET", "/api/drawer/journal")
                self.assertEqual(st_j, 200)
                self.assertEqual(j_data["summary"]["today_net_pts"], -65.0)
                self.assertEqual(j_data["summary"]["today_trade_count"], 4)
                self.assertTrue(j_data["summary"]["daily_loss_lock_active"])
                self.assertTrue(j_data["summary"]["max_trades_lock_active"])
                banner_codes = {b["code"] for b in j_data["safety_banners"]}
                self.assertTrue({"daily_loss_lock", "max_trades_lock"}.issubset(banner_codes))
                self.assertTrue(all(b["non_blocking"] is True for b in j_data["safety_banners"]))

                # /api/tick still executes AI unfiltered (Pure AI-First) while surfacing both banners
                st_t, t_data = req("POST", "/api/tick", {})
                self.assertEqual(st_t, 200)
                self.assertEqual(len(t_data["messages"]), 2)
                tick_codes = {b["code"] for b in t_data["safety_banners"]}
                self.assertTrue({"daily_loss_lock", "max_trades_lock"}.issubset(tick_codes))

                # DELETE /api/trades/<id> removes a logged trade and updates P&L/count
                st_list, list_data = req("GET", "/api/trades")
                self.assertEqual(st_list, 200)
                self.assertEqual(len(list_data["trades"]), 4)
                del_id = list_data["trades"][-1]["id"]
                st_del, del_data = req("DELETE", f"/api/trades/{del_id}")
                self.assertEqual(st_del, 200)
                self.assertEqual(del_data["trades_today"], 3)
                self.assertEqual(del_data["daily_pnl_pts"], -50.0)
            finally:
                server.shutdown()
                server.server_close()


class TestSnapshotProxyHonestLabeling(unittest.TestCase):
    """Survival Defect #2: Honest snapshot_proxy labeling (never L2 tick-level CVD/footprint)."""

    def test_market_data_demo_and_live_label_snapshot_proxy(self):
        demo_snap = mcp_market_data.get_raw_tick(demo=True)
        self.assertEqual(demo_snap["order_flow_data_type"], "snapshot_proxy")
        self.assertFalse(demo_snap["l2_tick_depth_available"])
        proxy = demo_snap["order_flow_proxy"]
        self.assertEqual(proxy["data_type"], "snapshot_proxy")
        self.assertFalse(proxy["l2_tick_depth_available"])
        self.assertFalse(proxy["tick_cvd_available"])
        self.assertIn("snapshot_proxy", proxy["warning"])

        now_ist = datetime.datetime(2026, 12, 14, 10, 15, tzinfo=IST)
        live_snap = mcp_market_data.get_raw_tick(
            demo=False,
            now=now_ist,
            fetchers={
                "fetch_futures_quote": lambda sym: {
                    "ltp": 25945.0,
                    "openInterest": 14_000_000,
                    "volume": 80_000,
                    "totalBuyQty": 200_000,
                    "totalSellQty": 150_000,
                },
                "fetch_groww_candles": lambda *a, **k: [],
                "fetch_option_chain_raw": lambda: None,
                "fetch_yahoo": lambda sym: (sym, {"price": 25920.0, "pct": 0.2} if sym == "^NSEI" else None),
            },
        )
        self.assertEqual(live_snap["order_flow_data_type"], "snapshot_proxy")
        self.assertFalse(live_snap["l2_tick_depth_available"])
        self.assertEqual(live_snap["order_flow_proxy"]["total_buy_qty_snapshot"], 200000.0)
        self.assertEqual(live_snap["order_flow_proxy"]["total_sell_qty_snapshot"], 150000.0)
        self.assertEqual(live_snap["order_flow_proxy"]["book_sell_buy_ratio_proxy"], 0.75)

    def test_playbook_prompt_card_and_ui_label_snapshot_proxy(self):
        pb_path = os.path.join(DESK_DIR, "playbooks", "nifty.md")
        with open(pb_path, encoding="utf-8") as fh:
            pb_text = fh.read()
        self.assertIn("snapshot_proxy", pb_text)
        self.assertIn("NOT", pb_text)

        prompt = _build_handoff_prompt(
            playbook_md=pb_text,
            recent_turns=[],
            user_prompt="{}",
            response_schema="nifty_tick",
        )
        self.assertIn("snapshot_proxy", prompt)

        ui_path = os.path.join(DESK_DIR, "frontend", "index.html")
        with open(ui_path, encoding="utf-8") as fh:
            ui_html = fh.read()
        self.assertIn("snapshot_proxy", ui_html)
        self.assertIn("SNAPSHOT PROXY (NO L2 TICK/CVD)", ui_html)
        self.assertIn("Absorption (Snapshot Proxy)", ui_html)
        self.assertIn("trade-log-form", ui_html)


class TestMCPConfigWiringAndStdio(unittest.TestCase):
    """Survival Defect #3: mcp_config_path auto-wired into CLIFailoverRouter + working stdio MCP servers."""

    def test_cli_router_auto_generates_and_passes_mcp_config_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = DeskDB(os.path.join(tmp, "desk.db"))
            seen_cmds = []

            def fake_cli(cmd, **kwargs):
                seen_cmds.append(cmd)
                return _FakeProc(json.dumps({"text": "ok", "tools_used": ["mcp:journal_sql"]}))

            router = CLIFailoverRouter(db=db, runner=fake_cli)
            self.assertIsNotNone(router.mcp_config_path)
            self.assertTrue(os.path.isfile(router.mcp_config_path))

            with open(router.mcp_config_path, encoding="utf-8") as fh:
                cfg = json.load(fh)
            servers = cfg.get("mcpServers") or {}
            self.assertTrue({"mcp_market_data", "mcp_journal", "mcp_news_web"}.issubset(servers.keys()))

            router.run_turn(
                bot_id="nifty",
                playbook_md="# Nifty",
                recent_turns=[],
                user_prompt="check",
                preferred_cli="claude",
            )
            self.assertIn("--strict-mcp-config", seen_cmds[0])
            self.assertIn("--mcp-config", seen_cmds[0])
            idx = seen_cmds[0].index("--mcp-config")
            self.assertEqual(seen_cmds[0][idx + 1], router.mcp_config_path)

    def test_stdio_mcp_servers_respond_to_jsonrpc_initialize_list_and_call(self):
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "desk.db")
            db = DeskDB(db_path)
            db.add_trade(direction="SHORT", pts=-62.0, mode="paper", note="Loss lock test")

            reqs = (
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}) + "\n"
                + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n"
                + json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "tools/call",
                        "params": {"name": "get_journal_summary", "arguments": {}},
                    }
                )
                + "\n"
            )
            proc = subprocess.run(
                [sys.executable, "-m", "desk.mcp_servers.mcp_journal", "--db-path", db_path],
                input=reqs,
                text=True,
                capture_output=True,
                cwd=REPO_ROOT,
                timeout=10,
                check=True,
            )
            lines = [json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip()]
            self.assertEqual(len(lines), 3)
            self.assertEqual(lines[0]["result"]["serverInfo"]["name"], "mcp_journal")
            tool_names = {t["name"] for t in lines[1]["result"]["tools"]}
            self.assertTrue({"get_journal_summary", "list_trades"}.issubset(tool_names))
            summary_payload = json.loads(lines[2]["result"]["content"][0]["text"])
            self.assertEqual(summary_payload["today_net_pts"], -62.0)
            self.assertTrue(summary_payload["daily_loss_lock_active"])


class TestWindowsCLIDiscoveryCodexAndGlobalPulse(unittest.TestCase):
    """Live Windows fixes: .cmd/.exe CLI discovery, codex stdin + stderr, live global_pulse, and review fixes."""

    def test_windows_cli_discovery_checks_cmd_exe_and_common_user_dirs(self):
        from desk.backend.cli_router import resolve_cli_binary

        fake_env = {
            "PATH": r"C:\Windows\System32",
            "APPDATA": r"C:\Users\vikas\AppData\Roaming",
            "USERPROFILE": r"C:\Users\vikas",
            "LOCALAPPDATA": r"C:\Users\vikas\AppData\Local",
        }
        seen_paths = []

        def fake_which(cand, path=None):
            seen_paths.append((cand, path))
            if cand == "claude.cmd":
                return r"C:\Users\vikas\AppData\Roaming\npm\claude.cmd"
            return None

        resolved = resolve_cli_binary(
            "claude",
            is_windows=True,
            env=fake_env,
            which_fn=fake_which,
            isfile_fn=lambda p: False,
        )
        self.assertEqual(resolved, r"C:\Users\vikas\AppData\Roaming\npm\claude.cmd")
        joined_path = seen_paths[0][1]
        self.assertIn("npm", joined_path)
        self.assertIn(".local", joined_path)
        self.assertIn("Programs", joined_path)
        self.assertIn(".claude", joined_path)

        # Fallback to direct isfile check in %USERPROFILE%\.local\bin when shutil.which returns None
        expected_exe = os.path.join(fake_env["USERPROFILE"], ".local", "bin", "gemini.exe")
        resolved_exe = resolve_cli_binary(
            "gemini",
            is_windows=True,
            env=fake_env,
            which_fn=lambda *a, **k: None,
            isfile_fn=lambda p: p == expected_exe,
        )
        self.assertEqual(resolved_exe, expected_exe)

        # Verify _build_command wraps .cmd via cmd.exe /c on Windows and passes codex stdin flags
        with tempfile.TemporaryDirectory() as tmp:
            db = DeskDB(os.path.join(tmp, "desk.db"))
            router = CLIFailoverRouter(
                db=db,
                runner=lambda *a, **k: _FakeProc("{}"),
                resolve_binaries=False,
                is_windows=True,
            )
            codex_cmd = router._build_command("codex", session_id=None, prompt="hello")
            self.assertEqual(codex_cmd, ["codex", "exec", "--skip-git-repo-check", "--json", "-"])

            # Patch resolve_cli_binary to return a spaced .cmd wrapper on Windows
            import unittest.mock as mock
            router_win = CLIFailoverRouter(
                db=db,
                runner=lambda *a, **k: _FakeProc("{}"),
                resolve_binaries=True,
                is_windows=True,
            )
            spaced_cmd = r"C:\Users\Vikas Mittal\AppData\Roaming\npm\codex.cmd"
            with mock.patch(
                "desk.backend.cli_router.resolve_cli_binary",
                return_value=spaced_cmd,
            ):
                wrapped = router_win._build_command("codex", session_id=None, prompt="hello")
            self.assertEqual(wrapped[0:5], ["cmd.exe", "/d", "/c", "call", spaced_cmd])
            self.assertIn("--skip-git-repo-check", wrapped)
            self.assertEqual(wrapped[-1], "-")

    def test_codex_failure_surfaces_stderr_snippet_and_nifty_chat_includes_locks(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = DeskDB(os.path.join(tmp, "desk.db"))
            db.add_trade(direction="SHORT", pts=-65.0, mode="paper", note="Breached -60 pt")
            seen_prompts = []

            def failing_cli(cmd, **kwargs):
                seen_prompts.append(kwargs.get("input", ""))
                if cmd[0] == "codex":
                    return _FakeProc("", returncode=1, stderr="Not inside a trusted directory; pass --skip-git-repo-check")
                raise FileNotFoundError(cmd[0])

            router = CLIFailoverRouter(db=db, runner=failing_cli)
            with self.assertRaises(RuntimeError) as ctx_err:
                router.run_turn(
                    bot_id="nifty",
                    playbook_md="# Nifty",
                    recent_turns=[],
                    user_prompt="hi",
                    preferred_cli="claude",
                )
            msg = str(ctx_err.exception)
            self.assertIn("codex exited 1", msg)
            self.assertIn("Not inside a trusted directory", msg)
            # Nifty chat fallback memory must reflect the -60 pt SQLite breach (not false OFF)
            self.assertTrue(any("Loss Lock: ACTIVE (-60 pt breach)" in p for p in seen_prompts))

    def test_live_global_pulse_and_cross_process_oi_baseline(self):
        from desk.mcp_servers import mcp_news_web

        now_ist = datetime.datetime(2026, 12, 14, 10, 20, tzinfo=IST)
        fake_quotes = {
            "^NSEI": {"price": 25955.0, "pct": -0.25},
            "^INDIAVIX": {"price": 14.2, "pct": 1.8},
            "NQ=F": {"price": 21520.0, "pct": 0.45},
            "INR=X": {"price": 84.88, "pct": 0.05},
        }
        fake_yahoo = lambda sym: (sym, fake_quotes.get(sym))

        pulse = mcp_news_web.get_global_pulse(demo=False, fetch_yahoo_fn=fake_yahoo)
        self.assertEqual(pulse["mode"], "live")
        self.assertEqual(pulse["veto_weight"], 0)
        self.assertEqual(pulse["nasdaq_fut"]["change_pct"], 0.45)
        self.assertEqual(pulse["india_vix"]["value"], 14.2)
        self.assertEqual(pulse["usdinr"]["value"], 84.88)

        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "desk.db")
            db = DeskDB(db_path)
            db.record_tick_snapshot(
                {
                    "ts_ist": "2026-12-14 10:17:00 IST",
                    "symbol": "NIFTY26DECFUT",
                    "fut_ltp": 26040.0,
                    "fut_oi": 14_000_000.0,
                }
            )
            with mcp_market_data._CACHE_LOCK:
                mcp_market_data._LAST_FUT_OI = None
                mcp_market_data._LAST_FUT_OI_KEY = None

            snap = mcp_market_data.get_raw_tick(
                demo=False,
                now=now_ist,
                db_path=db_path,
                fetchers={
                    "fetch_futures_quote": lambda sym: {"ltp": 26050.0, "openInterest": 14_050_000.0, "volume": 90_000},
                    "fetch_groww_candles": lambda *a, **k: [],
                    "fetch_option_chain_raw": lambda: None,
                    "fetch_yahoo": fake_yahoo,
                },
            )
            self.assertEqual(snap["fut_oi_3m"], 50000.0)
            self.assertEqual(snap["global_pulse"]["mode"], "live")
            self.assertEqual(snap["global_pulse"]["nasdaq_fut"]["change_pct"], 0.45)
            self.assertEqual(snap["global_pulse"]["india_vix"]["value"], 14.2)
            self.assertEqual(snap["global_pulse"]["usdinr"]["value"], 84.88)


if __name__ == "__main__":
    unittest.main()
