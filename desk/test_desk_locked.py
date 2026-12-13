#!/usr/bin/env python3
"""Locked red-proof automated acceptance tests for the Local Multi-Bot AI Trading Desk.

Phase 2 ONLY: Written BEFORE any Phase 3 desk implementation code exists.
Traceability: Every test maps 1-to-1 to DSK-01 through DSK-16 in `desk/SPEC.md`.

How this suite runs during Phase 2 vs Phase 3:
- Default (`python3 -m unittest desk/test_desk_locked.py -v`):
  Every locked test EXECUTES under `@unittest.expectedFailure`, keeping CI green while
  proving genuine red proof (any test that passes prematurely fails as `unexpected success`).
- Strict red-proof run (`DESK_STRICT=1 python3 -m unittest desk/test_desk_locked.py -v`):
  Runs every locked test without `expectedFailure` so all 16 red-proof failures print directly.
- Phase 3 implementation PR:
  Remove the `expectedFailure` wrapper in `locked_red_proof` once Phase 3 is built so all 16
  locked tests run as active passing acceptance gates.
"""
from __future__ import annotations

import importlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

DESK_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(DESK_DIR)
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

_STRICT_MODE = os.environ.get("DESK_STRICT", "").strip().lower() in ("1", "true", "yes")


def locked_red_proof(fn):
    """Mark a locked Phase 2 test as expectedFailure unless DESK_STRICT=1."""
    return fn if _STRICT_MODE else unittest.expectedFailure(fn)


class _FakeCompletedProcess:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _sample_raw_tick(*, ts_ist="2026-12-13 10:15:00 IST", fut_ltp=25945.0, vwap=25928.0, feed_fresh=True):
    return {
        "ts_ist": ts_ist,
        "feed_fresh": feed_fresh,
        "symbol": "NIFTY26DECFUT",
        "fut_ltp": fut_ltp,
        "spot_ltp": 25921.8,
        "basis": round(fut_ltp - 25921.8, 2),
        "vwap": vwap,
        "sd_bands": {"plus_1sd": 25985.0, "minus_1sd": 25871.0},
        "dpoc": 25930.0,
        "prior_levels": {"pdh": 26040.0, "pdl": 25810.0, "pdc": 25895.0},
        "atm_pcr": 1.18,
        "call_wall": 26000,
        "put_wall": 25700,
        "ce": {
            "contract": "NIFTY 15 Dec 25900 CE",
            "ltp": 166.55,
            "lot_cost": 10826,
            "delta": 0.54,
            "iv": 18.9,
            "theta": -37.1,
        },
        "pe": {
            "contract": "NIFTY 15 Dec 25950 PE",
            "ltp": 138.10,
            "lot_cost": 8976,
            "delta": -0.52,
            "iv": 16.2,
            "theta": -27.4,
        },
        "top10_breadth": {"green": 8, "red": 2, "total": 10},
    }


def _sample_ai_long_output(*, setup_changed=True):
    card = (
        {
            "setup": "SETUP CHANGED: TREND_UP CONTINUATION",
            "action": "DO LONG",
            "groww_option": "NIFTY 15 Dec 25900 CE @ Rs 166.55 (Lot Rs 10,826)",
            "absorption": "25,900 PE writers defending dip",
            "exhaustion": "Shorts trapped above 25,935",
            "delta_flip": "Positive (+8/10 heavyweights)",
            "trapped_traders": "Breakout shorts trapped above VWAP",
            "flow": "26,000 CE wall unwinding (-93,480 OI)",
            "day_bias": "TREND_UP",
            "plan": "Book 50% at T1 (26,010), move runner to BE, trail 15m low",
            "context": "Reclaimed session VWAP 25,928 with 8/10 breadth",
            "direction": "LONG",
        }
        if setup_changed
        else None
    )
    return {
        "action_call": (
            "DO LONG — NIFTY26DECFUT @ 25,945 | SL 25,905 (-40 pts) | "
            "T1 26,010 (+65 pts, R:R 1.62) | Groww Pick: NIFTY 15 Dec 25900 CE @ Rs 166.55 (Lot Rs 10,826)"
        ),
        "tape_read": (
            "Price reclaimed session VWAP (25,928) with 8/10 heavyweights green. "
            "26,000 CE wall unwound -93,480 OI while 25,900 PE added +41,926 OI."
        ),
        "setup_signature": "DO LONG|TREND_UP|25900CE",
        "setup_changed": setup_changed,
        "tool_calls": ["mcp:groww_raw_tick", "mcp:option_chain_oi", "bot:banknifty_check"],
        "card": card,
    }


def _sample_ai_wait_output():
    return {
        "action_call": "DO WAIT — NIFTY26DECFUT @ 25,940 | No edge at mid-range | Groww Watch: 25900 CE / 25950 PE",
        "tape_read": "Flat 3m tape inside VWAP band; holding fire until clear wall defense or unwind.",
        "setup_signature": "DO WAIT|RANGE|NONE",
        "setup_changed": False,
        "tool_calls": ["mcp:groww_raw_tick"],
        "card": None,
    }


class _DeskTestCase(unittest.TestCase):
    """Base harness with module/file assertions and isolated temp directory."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "desk.db")
        self.jsonl_path = os.path.join(self.tmpdir.name, "live_metrics_log.jsonl")
        self.playbooks_dir = os.path.join(self.tmpdir.name, "playbooks")
        os.makedirs(os.path.join(self.playbooks_dir, "bots"), exist_ok=True)
        self.nifty_md_path = os.path.join(self.playbooks_dir, "nifty.md")
        with open(self.nifty_md_path, "w", encoding="utf-8") as f:
            f.write("- Read NIFTY futures chart (never spot).\n- Min 1:1.5 R:R; book 50% at T1.\n")
        self.server = None
        self.base_url = ""
        self.boot_token = ""

    def tearDown(self):
        self._stop_server()
        self.tmpdir.cleanup()

    def _require_module(self, dotted_name: str):
        try:
            return importlib.import_module(dotted_name)
        except Exception as exc:
            self.fail(f"Phase 3 module not implemented yet: {dotted_name} ({exc})")

    def _require_file(self, rel_path: str) -> str:
        full_path = os.path.join(REPO_ROOT, rel_path)
        if not os.path.isfile(full_path):
            self.fail(f"Phase 3 file not implemented yet: {rel_path}")
        return full_path

    def _start_server(self, *, tick_fetcher=None, cli_runner=None, clock_fn=None, daily_pnl_pts=0.0):
        main_mod = self._require_module("desk.backend.main")
        self.assertTrue(
            hasattr(main_mod, "create_desk_server"),
            "desk.backend.main.create_desk_server must exist in Phase 3",
        )
        self.server, self.ctx = main_mod.create_desk_server(
            host="127.0.0.1",
            port=0,
            db_path=self.db_path,
            jsonl_path=self.jsonl_path,
            playbooks_dir=self.playbooks_dir,
            tick_fetcher=tick_fetcher or (lambda: _sample_raw_tick()),
            cli_runner=cli_runner,
            clock_fn=clock_fn,
            daily_pnl_pts=daily_pnl_pts,
        )
        self.port = self.server.server_port
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.boot_token = self.ctx.boot_token
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def _stop_server(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None

    def _req(self, method, path, body=None, *, token=None, omit_auth=False, extra_headers=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {}
        if data is not None:
            headers["Content-Type"] = "application/json"
        if not omit_auth:
            tok = self.boot_token if token is None else token
            if tok:
                headers["Authorization"] = f"Bearer {tok}"
        if extra_headers:
            headers.update(extra_headers)
        req = urllib.request.Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, dict(resp.headers), resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read().decode("utf-8")


class TestPureAIFirstScheduler(_DeskTestCase):
    """DSK-01: Raw 3m sensor fetch with ZERO if-else trade or wake rules."""

    @locked_red_proof
    def test_dsk01_raw_3m_fetch_has_zero_trade_or_wake_rules_and_logs_every_tick(self):
        sched = self._require_module("desk.backend.scheduler")
        db_mod = self._require_module("desk.backend.db")
        db = db_mod.DeskDB(self.db_path, jsonl_path=self.jsonl_path)

        ai_ticks_seen = []
        raw_ticks = [
            _sample_raw_tick(ts_ist="2026-12-13 09:18:00 IST", fut_ltp=25940.0),
            _sample_raw_tick(ts_ist="2026-12-13 09:21:00 IST", fut_ltp=25940.5),
            _sample_raw_tick(ts_ist="2026-12-13 09:24:00 IST", fut_ltp=25940.5),
        ]
        idx = {"n": 0}

        def fake_fetch():
            snap = raw_ticks[idx["n"]]
            idx["n"] += 1
            return snap

        def fake_ai_handler(raw_snapshot):
            ai_ticks_seen.append(raw_snapshot)
            return _sample_ai_wait_output()

        loop = sched.RawTickScheduler(
            db=db,
            fetch_raw_fn=fake_fetch,
            on_tick_ai_fn=fake_ai_handler,
            interval_sec=180,
        )
        for _ in range(3):
            res = loop.run_once()
            # Raw snapshot must carry sensor fields and zero Python-decided trade/wake flags
            snap = res["raw_snapshot"]
            for key in ("ts_ist", "symbol", "fut_ltp", "spot_ltp", "vwap", "call_wall", "put_wall", "ce", "pe", "top10_breadth"):
                self.assertIn(key, snap)
            for forbidden in ("python_trade_signal", "wake_gate_passed", "skip_ai"):
                self.assertNotIn(forbidden, snap)

        # Every single 3m tick (even flat/quiet) must reach AI — zero wake-gate suppression
        self.assertEqual(len(ai_ticks_seen), 3)

        # Every tick persisted to both SQLite tick_snapshots and live_metrics_log.jsonl
        with sqlite3.connect(self.db_path) as conn:
            count = conn.execute("SELECT COUNT(*) FROM tick_snapshots").fetchone()[0]
        self.assertEqual(count, 3)
        with open(self.jsonl_path, encoding="utf-8") as f:
            lines = [ln for ln in f.read().splitlines() if ln.strip()]
        self.assertEqual(len(lines), 3)


class TestCLIFailoverRouter(_DeskTestCase):
    """DSK-02, DSK-03: Automatic local CLI failover (claude -> codex -> gemini) & resetsAt recovery."""

    @locked_red_proof
    def test_dsk02_claude_to_codex_to_gemini_failover_with_context_handoff(self):
        router_mod = self._require_module("desk.backend.cli_router")
        db_mod = self._require_module("desk.backend.db")
        db = db_mod.DeskDB(self.db_path, jsonl_path=self.jsonl_path)

        invoked = []
        mode = {"step": "claude_ok"}

        def fake_subprocess(cmd, **kwargs):
            invoked.append((cmd, kwargs.get("input", "")))
            exe = cmd[0]
            if exe == "claude":
                if mode["step"] == "claude_ok":
                    stream = (
                        json.dumps({"type": "system", "session_id": "sess-claude-01"}) + "\n"
                        + json.dumps({"type": "rate_limit_event", "status": "allowed"}) + "\n"
                        + json.dumps({"type": "result", "result": json.dumps(_sample_ai_long_output())})
                    )
                    return _FakeCompletedProcess(0, stdout=stream)
                stream = json.dumps({
                    "type": "rate_limit_event",
                    "status": "rejected",
                    "resetsAt": "2026-12-13T11:30:00+05:30",
                })
                return _FakeCompletedProcess(1, stdout=stream, stderr="HTTP 429 rate limit exceeded")
            if exe == "codex":
                if mode["step"] == "claude_429":
                    return _FakeCompletedProcess(0, stdout=json.dumps(_sample_ai_long_output(setup_changed=False)))
                return _FakeCompletedProcess(1, stderr="429 Too Many Requests")
            if exe == "gemini":
                return _FakeCompletedProcess(0, stdout=json.dumps(_sample_ai_wait_output()))
            raise FileNotFoundError(exe)

        router = router_mod.CLIFailoverRouter(db=db, runner=fake_subprocess, timeout_sec=45)
        recent_turns = [{"role": "assistant", "content_md": f"Turn {i}"} for i in range(6)]

        # 1. Normal Claude Primary
        r1 = router.run_turn(
            bot_id="nifty",
            playbook_md=open(self.nifty_md_path, encoding="utf-8").read(),
            recent_turns=recent_turns,
            user_prompt=json.dumps(_sample_raw_tick()),
        )
        self.assertEqual(r1["provider_used"], "claude")
        self.assertEqual(r1["state"], "CLAUDE_PRIMARY")
        self.assertEqual(invoked[-1][0][0], "claude")
        self.assertIn("--output-format", invoked[-1][0])

        # 2. Claude 429 -> automatic Codex fallback with nifty.md + last 6 turns + raw tick JSON
        mode["step"] = "claude_429"
        r2 = router.run_turn(
            bot_id="nifty",
            playbook_md=open(self.nifty_md_path, encoding="utf-8").read(),
            recent_turns=recent_turns,
            user_prompt=json.dumps(_sample_raw_tick()),
        )
        self.assertEqual(r2["provider_used"], "codex")
        self.assertEqual(r2["state"], "CODEX_FALLBACK")
        self.assertTrue(r2["failover_notice"])
        codex_cmd, codex_stdin = invoked[-1]
        self.assertEqual(codex_cmd[0], "codex")
        handoff_blob = codex_stdin or " ".join(codex_cmd)
        self.assertIn("Min 1:1.5 R:R", handoff_blob)
        self.assertIn("Turn 5", handoff_blob)
        self.assertIn("NIFTY26DECFUT", handoff_blob)

        # 3. Claude + Codex 429 -> automatic Gemini overflow
        mode["step"] = "both_429"
        r3 = router.run_turn(
            bot_id="nifty",
            playbook_md=open(self.nifty_md_path, encoding="utf-8").read(),
            recent_turns=recent_turns,
            user_prompt=json.dumps(_sample_raw_tick()),
        )
        self.assertEqual(r3["provider_used"], "gemini")
        self.assertEqual(r3["state"], "GEMINI_OVERFLOW")
        self.assertEqual(invoked[-1][0][0], "gemini")

        # Quota events recorded in SQLite
        with sqlite3.connect(self.db_path) as conn:
            events = conn.execute("SELECT provider, status FROM provider_quota_events").fetchall()
        self.assertTrue(any(p == "claude" and s == "rejected_429" for p, s in events))

    @locked_red_proof
    def test_dsk03_auto_recovery_to_claude_primary_after_resets_at(self):
        router_mod = self._require_module("desk.backend.cli_router")
        db_mod = self._require_module("desk.backend.db")
        db = db_mod.DeskDB(self.db_path, jsonl_path=self.jsonl_path)

        now_ts = {"epoch": 1_800_000_000.0}
        reset_iso = "2027-01-15T12:00:00+00:00"
        claude_calls = []

        def fake_subprocess(cmd, **kwargs):
            if cmd[0] == "claude":
                claude_calls.append(now_ts["epoch"])
                if len(claude_calls) == 1:
                    evt = json.dumps({"type": "rate_limit_event", "status": "rejected", "resetsAt": reset_iso})
                    return _FakeCompletedProcess(1, stdout=evt, stderr="429")
                ok_stream = (
                    json.dumps({"type": "system", "session_id": "sess-claude-recovered"}) + "\n"
                    + json.dumps({"type": "result", "result": json.dumps(_sample_ai_wait_output())})
                )
                return _FakeCompletedProcess(0, stdout=ok_stream)
            return _FakeCompletedProcess(0, stdout=json.dumps(_sample_ai_wait_output()))

        router = router_mod.CLIFailoverRouter(
            db=db,
            runner=fake_subprocess,
            clock_fn=lambda: now_ts["epoch"],
        )
        # First turn hits Claude 429 -> moves to Codex
        r1 = router.run_turn(bot_id="nifty", playbook_md="rules", recent_turns=[], user_prompt="tick1")
        self.assertEqual(r1["provider_used"], "codex")
        self.assertEqual(len(claude_calls), 1)

        # Before resetsAt: stays on Codex without hammering Claude
        now_ts["epoch"] = 1_800_000_180.0
        r2 = router.run_turn(bot_id="nifty", playbook_md="rules", recent_turns=[], user_prompt="tick2")
        self.assertEqual(r2["provider_used"], "codex")
        self.assertEqual(len(claude_calls), 1)

        # After resetsAt: automatically probes Claude Primary and recovers
        now_ts["epoch"] = 1_800_015_000.0
        r3 = router.run_turn(bot_id="nifty", playbook_md="rules", recent_turns=[], user_prompt="tick3")
        self.assertEqual(r3["provider_used"], "claude")
        self.assertEqual(r3["state"], "CLAUDE_PRIMARY")
        self.assertEqual(len(claude_calls), 2)


class TestPlaybookAndMemory(_DeskTestCase):
    """DSK-04: Editable nifty.md playbook + rolling session memory across restarts."""

    @locked_red_proof
    def test_dsk04_editable_nifty_playbook_and_rolling_memory_persistence(self):
        seen_prompts = []

        def fake_cli(cmd, **kwargs):
            seen_prompts.append(kwargs.get("input", "") or " ".join(cmd))
            stream = (
                json.dumps({"type": "system", "session_id": "sess-nifty-99"}) + "\n"
                + json.dumps({"type": "result", "result": json.dumps(_sample_ai_wait_output())})
            )
            return _FakeCompletedProcess(0, stdout=stream)

        self._start_server(cli_runner=fake_cli)

        # Update nifty.md via API
        new_rule = "- CUSTOM RULE: Require >= 8/10 heavyweights on trend days.\n"
        st, _, raw = self._req("PUT", "/api/playbook/nifty", {"content": new_rule})
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(raw)["ok"])

        # Next tick immediately feeds updated nifty.md into AI prompt
        st_t, _, _ = self._req("POST", "/api/tick", {})
        self.assertEqual(st_t, 200)
        self.assertTrue(any("Require >= 8/10 heavyweights" in p for p in seen_prompts))

        # Restart server and verify playbook, messages, and cli_session_id survive
        self._stop_server()
        self._start_server(cli_runner=fake_cli)

        st_pb, _, pb_raw = self._req("GET", "/api/playbook/nifty")
        self.assertEqual(st_pb, 200)
        self.assertIn("Require >= 8/10 heavyweights", json.loads(pb_raw)["content"])

        st_m, _, m_raw = self._req("GET", "/api/bots/nifty/messages")
        self.assertEqual(st_m, 200)
        self.assertGreaterEqual(len(json.loads(m_raw)["messages"]), 2)

        with sqlite3.connect(self.db_path) as conn:
            sid = conn.execute("SELECT cli_session_id FROM bots WHERE id='nifty'").fetchone()[0]
        self.assertEqual(sid, "sess-nifty-99")


class TestMultiBotRegistryAndOrchestrator(_DeskTestCase):
    """DSK-05, DSK-06: Chief of Staff, default specialists, and + New Bot CRUD."""

    @locked_red_proof
    def test_dsk05_chief_of_staff_and_default_specialists_delegate_with_tool_pills(self):
        def fake_cli(cmd, **kwargs):
            reply = {
                "text": "Desk brief: Nifty Bot is LONG from 25,945; Macro Bot confirmed zero RBI shocks.",
                "tool_calls": ["bot:nifty_bot", "bot:macro_bot", "mcp:web_news_search"],
            }
            return _FakeCompletedProcess(0, stdout=json.dumps(reply))

        self._start_server(cli_runner=fake_cli)

        st, _, raw = self._req("GET", "/api/bots")
        self.assertEqual(st, 200)
        bots = json.loads(raw)["bots"]
        bot_ids = {b["id"] for b in bots}
        self.assertTrue({"cos", "nifty", "bnf", "macro", "coach"}.issubset(bot_ids))

        nifty_bot = next(b for b in bots if b["id"] == "nifty")
        self.assertEqual(nifty_bot["active_loop_sec"], 180)

        st_q, _, q_raw = self._req("POST", "/api/bots/cos/chat", {"message": "Give me a full desk brief"})
        self.assertEqual(st_q, 200)
        q_data = json.loads(q_raw)
        self.assertIn("bot:nifty_bot", q_data["bot_message"]["tool_calls"])
        self.assertIn("bot:macro_bot", q_data["bot_message"]["tool_calls"])

    @locked_red_proof
    def test_dsk06_new_bot_crud_persists_markdown_and_validates_inputs(self):
        def fake_cli(cmd, **kwargs):
            return _FakeCompletedProcess(0, stdout=json.dumps({"text": "Midcap momentum steady.", "tool_calls": ["mcp:groww_raw_tick"]}))

        self._start_server(cli_runner=fake_cli)

        # Invalid payloads return 400
        st_bad_name, _, _ = self._req("POST", "/api/bots", {"name": "   ", "role": "Test", "preferred_cli": "claude"})
        self.assertEqual(st_bad_name, 400)
        st_bad_cli, _, _ = self._req("POST", "/api/bots", {"name": "Midcap Bot", "role": "Test", "preferred_cli": "invalid_cli"})
        self.assertEqual(st_bad_cli, 400)
        st_bad_slug, _, _ = self._req("POST", "/api/bots", {"id": "../../etc/passwd", "name": "Bad", "preferred_cli": "claude"})
        self.assertEqual(st_bad_slug, 400)

        # Valid + New Bot creation
        st_ok, _, ok_raw = self._req(
            "POST",
            "/api/bots",
            {
                "name": "Midcap Nifty Bot",
                "role": "Track midcap momentum & news shocks",
                "preferred_cli": "codex",
                "mcp_servers": ["mcp_market_data", "mcp_news_web"],
            },
        )
        self.assertIn(st_ok, (200, 201))
        created = json.loads(ok_raw)["bot"]
        bot_id = created["id"]
        self.assertTrue(os.path.isfile(created["persona_md_path"]))

        # Can chat immediately with custom bot
        st_chat, _, chat_raw = self._req("POST", f"/api/bots/{bot_id}/chat", {"message": "Status?"})
        self.assertEqual(st_chat, 200)
        self.assertIn("Midcap", json.loads(chat_raw)["bot_message"]["content_md"])

        # Persists across restart
        self._stop_server()
        self._start_server(cli_runner=fake_cli)
        bots_after = json.loads(self._req("GET", "/api/bots")[2])["bots"]
        self.assertTrue(any(b["id"] == bot_id for b in bots_after))


class TestLiveStreamAndOrderFlowCard(_DeskTestCase):
    """DSK-07, DSK-08: 2-message live stream, Groww 1-strike ITM option, and setup-change visual card."""

    @locked_red_proof
    def test_dsk07_tick_emits_two_messages_with_groww_option_and_never_silent(self):
        outputs = [_sample_ai_long_output(setup_changed=True), _sample_ai_wait_output()]
        idx = {"n": 0}

        def fake_cli(cmd, **kwargs):
            out = outputs[min(idx["n"], len(outputs) - 1)]
            idx["n"] += 1
            return _FakeCompletedProcess(0, stdout=json.dumps(out))

        self._start_server(cli_runner=fake_cli)

        # Tick 1: DO LONG -> 2 separate messages
        st1, _, _ = self._req("POST", "/api/tick", {})
        self.assertEqual(st1, 200)
        msgs1 = json.loads(self._req("GET", "/api/bots/nifty/messages")[2])["messages"]
        self.assertEqual(len(msgs1), 2)
        self.assertEqual(msgs1[0]["msg_kind"], "action_call")
        self.assertIn("DO LONG", msgs1[0]["content_md"])
        self.assertIn("NIFTY 15 Dec 25900 CE", msgs1[0]["content_md"])
        self.assertEqual(msgs1[1]["msg_kind"], "tape_card")
        self.assertIn("VWAP", msgs1[1]["content_md"])

        # Tick 2: Quiet DO WAIT -> still posts 2 visible messages (never silent)
        st2, _, _ = self._req("POST", "/api/tick", {})
        self.assertEqual(st2, 200)
        msgs2 = json.loads(self._req("GET", "/api/bots/nifty/messages")[2])["messages"]
        self.assertEqual(len(msgs2), 4)
        self.assertEqual(msgs2[2]["msg_kind"], "action_call")
        self.assertIn("DO WAIT", msgs2[2]["content_md"])
        self.assertEqual(msgs2[3]["msg_kind"], "tape_card")

    @locked_red_proof
    def test_dsk08_setup_change_attaches_order_flow_card_and_unchanged_omits_it(self):
        outputs = [
            _sample_ai_long_output(setup_changed=True),
            _sample_ai_long_output(setup_changed=False),
        ]
        idx = {"n": 0}

        def fake_cli(cmd, **kwargs):
            out = outputs[min(idx["n"], len(outputs) - 1)]
            idx["n"] += 1
            return _FakeCompletedProcess(0, stdout=json.dumps(out))

        self._start_server(cli_runner=fake_cli)

        # Tick 1 (setup change): Message 2 attaches full Order-Flow Card
        self._req("POST", "/api/tick", {})
        msgs1 = json.loads(self._req("GET", "/api/bots/nifty/messages")[2])["messages"]
        card = msgs1[1]["card_json"]
        self.assertIsInstance(card, dict)
        required_fields = {
            "setup",
            "action",
            "groww_option",
            "absorption",
            "exhaustion",
            "delta_flip",
            "trapped_traders",
            "flow",
            "day_bias",
            "plan",
            "context",
            "direction",
        }
        self.assertTrue(required_fields.issubset(card.keys()))

        # Tick 2 (unchanged setup): 2 text messages posted, NO duplicate card spam
        self._req("POST", "/api/tick", {})
        msgs2 = json.loads(self._req("GET", "/api/bots/nifty/messages")[2])["messages"]
        self.assertEqual(len(msgs2), 4)
        self.assertIsNone(msgs2[3]["card_json"])


class TestInteractiveQAAndMCPTools(_DeskTestCase):
    """DSK-09, DSK-10: Interactive Q&A with live tool pills + on-demand MCP servers."""

    @locked_red_proof
    def test_dsk09_interactive_qa_returns_live_tool_pills_and_validates_requests(self):
        def fake_cli(cmd, **kwargs):
            return _FakeCompletedProcess(
                0,
                stdout=json.dumps({
                    "text": "26,000 CE OI dropped -93,480 today, so fading the wall is a trap.",
                    "tool_calls": ["mcp:option_chain_oi", "playbook:nifty.md"],
                }),
            )

        self._start_server(cli_runner=fake_cli)

        st_empty, _, _ = self._req("POST", "/api/bots/nifty/chat", {"message": "   "})
        self.assertEqual(st_empty, 400)

        st_unknown, _, _ = self._req("POST", "/api/bots/does-not-exist/chat", {"message": "Hi"})
        self.assertEqual(st_unknown, 404)

        st_ok, _, raw = self._req("POST", "/api/bots/nifty/chat", {"message": "Why didn't you fade the 26,000 call wall?"})
        self.assertEqual(st_ok, 200)
        res = json.loads(raw)
        self.assertEqual(res["user_message"]["role"], "user")
        self.assertEqual(res["bot_message"]["role"], "assistant")
        self.assertEqual(res["bot_message"]["provider_used"], "claude")
        self.assertIn("mcp:option_chain_oi", res["bot_message"]["tool_calls"])
        self.assertIn("playbook:nifty.md", res["bot_message"]["tool_calls"])

    @locked_red_proof
    def test_dsk10_mcp_servers_expose_read_only_market_news_and_journal_tools(self):
        mkt = self._require_module("desk.mcp_servers.mcp_market_data")
        news = self._require_module("desk.mcp_servers.mcp_news_web")
        jrn = self._require_module("desk.mcp_servers.mcp_journal")

        # Market data MCP exposes raw tick / option chain tools (read-only)
        mkt_tools = set(mkt.list_tools())
        self.assertTrue({"get_raw_tick", "get_option_chain_oi"}.issubset(mkt_tools))

        # News/Global Pulse MCP marks Global Pulse strictly display-only (veto_weight == 0)
        news_tools = set(news.list_tools())
        self.assertTrue({"get_global_pulse", "search_market_news"}.issubset(news_tools))
        pulse = news.get_global_pulse(demo=True)
        self.assertEqual(pulse["veto_weight"], 0)
        self.assertTrue(pulse["display_only"])

        # Journal MCP returns Dec 9-11 benchmark (+211.4 pts across 8 trades)
        jrn_tools = set(jrn.list_tools())
        self.assertTrue({"get_journal_summary", "list_trades"}.issubset(jrn_tools))
        summary = jrn.get_journal_summary(db_path=self.db_path, include_benchmark=True)
        self.assertAlmostEqual(summary["benchmark_net_pts"], 211.4, places=1)
        self.assertEqual(summary["benchmark_trade_count"], 8)


class TestPersistenceAndSSE(_DeskTestCase):
    """DSK-11, DSK-12: SQLite WAL schema + JSONL append + SSE real-time stream."""

    @locked_red_proof
    def test_dsk11_sqlite_wal_schema_and_jsonl_append(self):
        db_mod = self._require_module("desk.backend.db")
        db = db_mod.DeskDB(self.db_path, jsonl_path=self.jsonl_path)

        with sqlite3.connect(self.db_path) as conn:
            mode = conn.execute("PRAGMA journal_mode;").fetchone()[0].lower()
            self.assertEqual(mode, "wal")

            expected_columns = {
                "bots": {"id", "name", "persona_md_path", "preferred_cli", "mcp_servers_json", "cli_session_id", "active_loop_sec"},
                "messages": {"id", "bot_id", "role", "msg_kind", "provider_used", "tool_calls_json", "content_md", "card_json", "created_at"},
                "tick_snapshots": {"id", "ts_ist", "fut_ltp", "spot_ltp", "vwap", "call_wall", "put_wall", "ce_contract", "ce_ltp", "pe_contract", "pe_ltp", "raw_json"},
                "provider_quota_events": {"id", "provider", "status", "resets_at", "recorded_at"},
            }
            for table, cols in expected_columns.items():
                actual = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
                self.assertTrue(cols.issubset(actual), f"Table {table} missing columns: {cols - actual}")

        db.record_tick_snapshot(_sample_raw_tick())
        with open(self.jsonl_path, encoding="utf-8") as f:
            rows = [json.loads(ln) for ln in f.read().splitlines() if ln.strip()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["symbol"], "NIFTY26DECFUT")

    @locked_red_proof
    def test_dsk12_sse_stream_pushes_real_time_events(self):
        def fake_cli(cmd, **kwargs):
            return _FakeCompletedProcess(0, stdout=json.dumps(_sample_ai_long_output(setup_changed=True)))

        self._start_server(cli_runner=fake_cli)

        received_events = []
        ready = threading.Event()

        def reader():
            url = f"{self.base_url}/api/stream?token={self.boot_token}"
            req = urllib.request.Request(url, method="GET")
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn("text/event-stream", resp.headers.get("Content-Type", ""))
                ready.set()
                cur_event = None
                for raw_line in resp:
                    line = raw_line.decode("utf-8").strip()
                    if line.startswith("event:"):
                        cur_event = line.split(":", 1)[1].strip()
                    elif line.startswith("data:"):
                        payload = json.loads(line.split(":", 1)[1].strip())
                        received_events.append((cur_event, payload))
                        if len(received_events) >= 2:
                            break

        t = threading.Thread(target=reader, daemon=True)
        t.start()
        self.assertTrue(ready.wait(timeout=3), "SSE stream did not open in time")

        self._req("POST", "/api/tick", {})
        t.join(timeout=3)
        event_names = {name for name, _ in received_events}
        self.assertTrue(
            {"tick_snapshot", "message_created"}.issubset(event_names),
            f"Expected SSE tick_snapshot & message_created events, got: {event_names}",
        )


class TestSecurityAndReadOnlyGuardrail(_DeskTestCase):
    """DSK-13, DSK-14: Loopback-only binding, per-boot bearer token, zero broker execution, non-blocking banners."""

    @locked_red_proof
    def test_dsk13_loopback_bind_bearer_token_and_origin_host_guards(self):
        sec = self._require_module("desk.backend.security")

        # Loopback bind guard rejects 0.0.0.0 or public hosts
        with self.assertRaises(ValueError):
            sec.validate_loopback_host("0.0.0.0")
        with self.assertRaises(ValueError):
            sec.validate_loopback_host("192.168.1.10")
        self.assertEqual(sec.validate_loopback_host("127.0.0.1"), "127.0.0.1")

        # Per-boot bearer token is random >= 32 hex chars
        tok1 = sec.generate_boot_token()
        tok2 = sec.generate_boot_token()
        self.assertGreaterEqual(len(tok1), 32)
        self.assertNotEqual(tok1, tok2)

        self._start_server()

        # Missing / invalid bearer token blocked
        st_no_tok, _, _ = self._req("GET", "/api/bots", omit_auth=True)
        self.assertIn(st_no_tok, (401, 403))
        st_bad_tok, _, _ = self._req("GET", "/api/bots", token="wrong-token")
        self.assertIn(st_bad_tok, (401, 403))

        # Untrusted Host / cross-origin Origin / Sec-Fetch-Site blocked with 403
        st_host, _, _ = self._req("GET", "/api/bots", extra_headers={"Host": "evil.example.com"})
        self.assertEqual(st_host, 403)
        st_origin, _, _ = self._req("GET", "/api/bots", extra_headers={"Origin": "https://evil.example.com"})
        self.assertEqual(st_origin, 403)
        st_fetch, _, _ = self._req("GET", "/api/bots", extra_headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(st_fetch, 403)

        # Authorized loopback request succeeds
        st_ok, _, _ = self._req("GET", "/api/bots")
        self.assertEqual(st_ok, 200)

    @locked_red_proof
    def test_dsk14_read_only_zero_broker_execution_and_non_blocking_banners(self):
        sec = self._require_module("desk.backend.security")

        # 1. Static audit: zero broker order-execution code anywhere under desk/
        forbidden_re = re.compile(r"\b(place_order|modify_order|cancel_order|kiteconnect|dhanhq|upstox_client)\b")
        for root, _dirs, files in os.walk(DESK_DIR):
            for fname in files:
                if not fname.endswith((".py", ".ts", ".js", ".html", ".bat")):
                    continue
                if fname == os.path.basename(__file__):
                    continue
                fpath = os.path.join(root, fname)
                text = open(fpath, encoding="utf-8", errors="ignore").read()
                self.assertIsNone(
                    forbidden_re.search(text),
                    f"Forbidden broker execution reference found in {fpath}",
                )

        # 2. -60 pt daily P&L and stale feed trigger non-blocking hard banners without suppressing AI
        banners = sec.evaluate_safety_banners(daily_pnl_pts=-60.5, feed_fresh=False)
        codes = {b["code"] for b in banners}
        self.assertIn("daily_loss_lock", codes)
        self.assertIn("stale_feed", codes)
        self.assertTrue(all(b["non_blocking"] is True for b in banners))

        # AI tick still completes even when safety banners are active
        def fake_cli(cmd, **kwargs):
            return _FakeCompletedProcess(0, stdout=json.dumps(_sample_ai_wait_output()))

        self._start_server(
            tick_fetcher=lambda: _sample_raw_tick(feed_fresh=False),
            cli_runner=fake_cli,
            daily_pnl_pts=-65.0,
        )
        st, _, raw = self._req("POST", "/api/tick", {})
        self.assertEqual(st, 200)
        res = json.loads(raw)
        banner_codes = {b["code"] for b in res["safety_banners"]}
        self.assertTrue({"daily_loss_lock", "stale_feed"}.issubset(banner_codes))
        self.assertEqual(len(res["messages"]), 2)


class TestUIShellAndWindowsLauncher(_DeskTestCase):
    """DSK-15, DSK-16: 3-column Multi-Bot Desk UI + Collapsible Drawer + Windows --app launchers."""

    @locked_red_proof
    def test_dsk15_ui_shell_has_sidebar_stream_drawer_tabs_and_new_bot_modal(self):
        self._start_server()
        st, _, html = self._req("GET", "/", omit_auth=True)
        self.assertEqual(st, 200)

        required_markers = [
            "Vikas AI Trading Desk",
            "READ-ONLY",
            'id="bot-sidebar"',
            'id="new-bot-btn"',
            'id="new-bot-modal"',
            'id="chat-stream"',
            'id="chat-input"',
            'id="chat-send"',
            'id="drawer-toggle"',
            'id="right-drawer"',
            "Live Tape",
            "Groww CE/PE",
            "Playbook",
            "Journal",
            "Failover",
            "/api/stream",
        ]
        for marker in required_markers:
            self.assertIn(marker, html, f"Desk UI shell missing required marker: {marker}")

    @locked_red_proof
    def test_dsk16_windows_bat_launchers_app_mode_and_toast_notifier(self):
        start_bat = self._require_file("desk/windows/Start-TradingDesk.bat")
        stop_bat = self._require_file("desk/windows/Stop-TradingDesk.bat")
        toast_mod = self._require_module("desk.windows.toast_notifier")
        main_mod = self._require_module("desk.backend.main")

        start_text = open(start_bat, encoding="utf-8").read()
        self.assertIn("127.0.0.1", start_text)
        self.assertIn("8787", start_text)
        self.assertIn("--app=", start_text)

        stop_text = open(stop_bat, encoding="utf-8").read()
        self.assertTrue(any(k in stop_text.lower() for k in ("taskkill", "stop-process", "pid")))

        # launch_desktop_app prefers Edge --app, then Chrome --app, then browser fallback
        launched = []

        def fake_popen(cmd, **kwargs):
            launched.append(cmd)
            return object()

        r_edge = main_mod.launch_desktop_app(
            "http://127.0.0.1:8787/?token=abc",
            which_fn=lambda name: "C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe" if name == "msedge" else None,
            popen_fn=fake_popen,
        )
        self.assertTrue(r_edge["ok"])
        self.assertEqual(r_edge["mode"], "desktop_app")
        self.assertTrue(any("--app=http://127.0.0.1:8787/?token=abc" in part for part in launched[-1]))

        opened = []
        r_fb = main_mod.launch_desktop_app(
            "http://127.0.0.1:8787/?token=abc",
            which_fn=lambda _n: None,
            popen_fn=fake_popen,
            browser_open_fn=lambda u: opened.append(u) or True,
        )
        self.assertTrue(r_fb["ok"])
        self.assertEqual(r_fb["mode"], "browser_fallback")
        self.assertEqual(opened, ["http://127.0.0.1:8787/?token=abc"])

        # Toast notifier is safe on Linux (never raises)
        toast_res = toast_mod.send_toast(title="Nifty Bot", message="DO LONG 25,945")
        self.assertIsInstance(toast_res, dict)
        self.assertIn("sent", toast_res)


if __name__ == "__main__":
    unittest.main()
