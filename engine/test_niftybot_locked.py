#!/usr/bin/env python3
"""Locked automated acceptance tests for NiftyBot (Step 1: Red Proof before Step 2 build).

Traceability: every test maps directly to AC-01 through AC-11 in `engine/NIFTYBOT_DOD.md`.

How this suite runs during Step 1 vs Step 2:
- Default (`python3 -m unittest discover -s engine -v`):
  Every locked test EXECUTES against the current codebase under `@unittest.expectedFailure`.
  This keeps CI and `unittest discover` green while proving genuine red proof (any test
  that passes prematurely fails the run as an `unexpected success`).
- Strict red-proof run (`NIFTYBOT_STRICT=1 python3 -m unittest engine/test_niftybot_locked.py -v`):
  Runs every locked test without `expectedFailure` so all 11 red-proof failures print directly.
- Step 2 implementation PR:
  Remove the `locked_red_proof` decorator once the NiftyBot implementation is complete.
"""
from __future__ import annotations

import copy
import inspect
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(ENGINE_DIR)
if ENGINE_DIR not in sys.path:
    sys.path.insert(0, ENGINE_DIR)

import alerts  # noqa: E402
import claude_bridge  # noqa: E402
import journal  # noqa: E402
import nifty_watch  # noqa: E402
import web_ui  # noqa: E402

_STRICT_MODE = os.environ.get("NIFTYBOT_STRICT", "").strip().lower() in ("1", "true", "yes")


def locked_red_proof(fn):
    """Mark a locked Step 1 test as expectedFailure unless NIFTYBOT_STRICT=1."""
    return fn if _STRICT_MODE else unittest.expectedFailure(fn)


class _FakeCompletedProcess:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class _NiftyBotHTTPTestCase(unittest.TestCase):
    """Base HTTP test harness for NiftyBot server endpoints with isolated temp files."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.state_file = os.path.join(self.tmpdir.name, "live_state.json")
        self.risk_file = os.path.join(self.tmpdir.name, "risk_config.json")
        self.csv_file = os.path.join(self.tmpdir.name, "trade_journal.csv")
        self.html_file = os.path.join(self.tmpdir.name, "trade_journal_report.html")
        self.chat_file = os.path.join(self.tmpdir.name, "chat_history.jsonl")
        journal.ensure_backfilled(csv_path=self.csv_file, html_path=self.html_file)
        self.server = None
        self.base_url = ""

    def _start_server(self, *, provider="none", bridge_runner=None, tick_fn=None, demo=True):
        kwargs = dict(
            symbol="AUTO",
            interval_sec=180,
            bridge_cfg=claude_bridge.BridgeConfig(provider=provider),
            alert_cfg=alerts.AlertConfig(desktop_enabled=False),
            demo=demo,
            enable_alerts=False,
            state_file=self.state_file,
            risk_config_file=self.risk_file,
            csv_path=self.csv_file,
            html_path=self.html_file,
            tick_fn=tick_fn,
            bridge_runner=bridge_runner,
            alert_runner=lambda cmd, **kw: _FakeCompletedProcess(0),
        )
        sig = inspect.signature(web_ui.DashboardContext.__init__)
        if "chat_history_file" in sig.parameters:
            kwargs["chat_history_file"] = self.chat_file
        self.ctx = web_ui.DashboardContext(**kwargs)
        self.server = web_ui.create_server(host="127.0.0.1", port=0, ctx=self.ctx)
        self.port = self.server.server_port
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def _stop_server(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None

    def tearDown(self):
        self._stop_server()
        self.tmpdir.cleanup()

    def _req(self, method, path, body=None, extra_headers=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        if extra_headers:
            headers.update(extra_headers)
        req = urllib.request.Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8")


class TestChatFeedAPIContract(_NiftyBotHTTPTestCase):
    """AC-01, AC-02, AC-03: /api/chat GET + POST contract and security guardrails."""

    @locked_red_proof
    def test_get_chat_returns_chronological_feed_and_supports_since_id(self):
        self._start_server(provider="none", demo=True)
        st, raw = self._req("GET", "/api/chat")
        self.assertEqual(st, 200)
        data = json.loads(raw)
        self.assertTrue(data["ok"])
        self.assertIsInstance(data["messages"], list)
        self.assertIn("total", data)

        # Emit 2 tick messages and check since_id + limit filtering
        st_t, _ = self._req("POST", "/api/tick", {"demo": True})
        self.assertEqual(st_t, 200)

        st2, raw2 = self._req("GET", "/api/chat?limit=10")
        self.assertEqual(st2, 200)
        msgs = json.loads(raw2)["messages"]
        self.assertGreaterEqual(len(msgs), 2)
        first_id = msgs[0]["id"]

        st3, raw3 = self._req("GET", f"/api/chat?since_id={first_id}")
        self.assertEqual(st3, 200)
        newer = json.loads(raw3)["messages"]
        self.assertEqual(len(newer), len(msgs) - 1)
        self.assertTrue(all(m["id"] != first_id for m in newer))

    @locked_red_proof
    def test_post_chat_user_message_appends_user_and_bot_reply(self):
        cli_calls = []

        def fake_runner(cmd, **kwargs):
            cli_calls.append((cmd, kwargs.get("input")))
            return _FakeCompletedProcess(
                returncode=0,
                stdout="Nearest put wall is 25,900 with +1,140 3m defense; call writers are covering 26,100.",
            )

        self._start_server(provider="claude", bridge_runner=fake_runner, demo=True)
        self._req("POST", "/api/tick", {"demo": True})

        st, raw = self._req("POST", "/api/chat", {"message": "Where is the nearest put wall?"})
        self.assertEqual(st, 200)
        res = json.loads(raw)
        self.assertTrue(res["ok"])
        self.assertEqual(res["user_message"]["role"], "user")
        self.assertEqual(res["user_message"]["kind"], "user_question")
        self.assertEqual(res["user_message"]["text"], "Where is the nearest put wall?")
        self.assertEqual(res["bot_message"]["role"], "assistant")
        self.assertEqual(res["bot_message"]["kind"], "bot_reply")
        self.assertIn("25,900", res["bot_message"]["text"])
        self.assertTrue(res["bot_message"]["meta"]["used_ai"])
        self.assertEqual(res["bot_message"]["meta"]["provider"], "claude")

        # Both messages appear in chronological order on GET /api/chat
        _, feed_raw = self._req("GET", "/api/chat")
        feed_ids = [m["id"] for m in json.loads(feed_raw)["messages"]]
        self.assertIn(res["user_message"]["id"], feed_ids)
        self.assertIn(res["bot_message"]["id"], feed_ids)
        self.assertLess(feed_ids.index(res["user_message"]["id"]), feed_ids.index(res["bot_message"]["id"]))

    @locked_red_proof
    def test_post_chat_rejects_empty_message_and_blocks_cross_origin(self):
        self._start_server(provider="none", demo=True)

        st_empty, raw_empty = self._req("POST", "/api/chat", {"message": "   "})
        self.assertEqual(st_empty, 400)
        self.assertFalse(json.loads(raw_empty)["ok"])

        st_origin, raw_origin = self._req(
            "POST",
            "/api/chat",
            {"message": "Status?"},
            extra_headers={"Origin": "https://evil.example.com"},
        )
        self.assertEqual(st_origin, 403)
        self.assertIn("untrusted_origin", raw_origin)

        st_host, raw_host = self._req("GET", "/api/chat", extra_headers={"Host": "evil.example.com"})
        self.assertEqual(st_host, 403)
        self.assertIn("untrusted_host", raw_host)


class TestThreeMinuteBotEmission(_NiftyBotHTTPTestCase):
    """AC-04, AC-05, AC-06: 2-message tick format and setup-change visual order-flow card."""

    @locked_red_proof
    def test_tick_emits_two_separate_bot_messages_action_then_read(self):
        self._start_server(provider="none", demo=True)
        st, _ = self._req("POST", "/api/tick", {"demo": True})
        self.assertEqual(st, 200)

        st_c, raw_c = self._req("GET", "/api/chat")
        self.assertEqual(st_c, 200)
        msgs = json.loads(raw_c)["messages"]
        self.assertEqual(len(msgs), 2)

        msg1, msg2 = msgs[0], msgs[1]
        self.assertEqual(msg1["role"], "assistant")
        self.assertEqual(msg1["kind"], "action_call")
        self.assertIn("DO LONG", msg1["text"])
        self.assertIn("NIFTY 15 Dec 25900 Call", msg1["text"])

        self.assertEqual(msg2["role"], "assistant")
        self.assertEqual(msg2["kind"], "order_flow_read")
        self.assertIn("TREND_UP", msg2["text"])

    @locked_red_proof
    def test_setup_change_attaches_visual_order_flow_card_and_unchanged_tick_omits_card(self):
        self._start_server(provider="none", demo=True)

        # Tick 1: setup changes (None -> DO LONG) => visual card attached on Message 2
        self._req("POST", "/api/tick", {"demo": True})
        st1, raw1 = self._req("GET", "/api/chat")
        self.assertEqual(st1, 200)
        msgs_after_1 = json.loads(raw1)["messages"]
        self.assertEqual(len(msgs_after_1), 2)
        self.assertTrue(msgs_after_1[1]["setup_changed"])
        card = msgs_after_1[1]["card"]
        self.assertIsInstance(card, dict)
        required_card_fields = {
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
        self.assertTrue(required_card_fields.issubset(card.keys()))

        # Tick 2: identical signature (no setup change) => still emits 2 text messages, NO card spam
        self._req("POST", "/api/tick", {"demo": True})
        msgs_after_2 = json.loads(self._req("GET", "/api/chat")[1])["messages"]
        self.assertEqual(len(msgs_after_2), 4)
        self.assertEqual(msgs_after_2[2]["kind"], "action_call")
        self.assertEqual(msgs_after_2[3]["kind"], "order_flow_read")
        self.assertFalse(msgs_after_2[3]["setup_changed"])
        self.assertIsNone(msgs_after_2[3]["card"])

    @locked_red_proof
    def test_quiet_do_wait_tick_still_posts_two_visible_chat_messages_without_card(self):
        cli_calls = []

        def tracking_runner(cmd, **kwargs):
            cli_calls.append(cmd)
            return _FakeCompletedProcess(returncode=0, stdout="Should not be called on quiet DO WAIT")

        def quiet_wait_tick(_symbol):
            p = copy.deepcopy(nifty_watch.make_demo_payload())
            p["sfp_signals"] = {"signals": [], "vetoes": [], "fade_vetoed_5m": False}
            p["pro_flags"] = ["QUIET_CONSOLIDATION"]
            p["nearest_walls"]["dist_res"] = 12.0  # blocks LONG chase
            return p

        self._start_server(provider="claude", bridge_runner=tracking_runner, tick_fn=quiet_wait_tick, demo=False)

        # Two consecutive quiet DO WAIT ticks
        self._req("POST", "/api/tick", {"demo": False})
        self._req("POST", "/api/tick", {"demo": False})

        st_q, raw_q = self._req("GET", "/api/chat")
        self.assertEqual(st_q, 200)
        msgs = json.loads(raw_q)["messages"]
        self.assertEqual(len(msgs), 4)
        self.assertIn("DO WAIT", msgs[0]["text"])
        self.assertIn("DO WAIT", msgs[2]["text"])
        self.assertIsNone(msgs[3]["card"])
        # Zero AI CLI invocations on quiet DO WAIT ticks
        self.assertEqual(len(cli_calls), 0)


class TestCLIProviderQARouting(unittest.TestCase):
    """AC-07, AC-08: Interactive Q&A routing via claude/codex/gemini CLI + deterministic fallback."""

    def setUp(self):
        self.payload = nifty_watch.make_demo_payload()
        self.det_call = nifty_watch.evaluate_action_call(self.payload)

    @locked_red_proof
    def test_answer_user_question_routes_claude_codex_gemini_with_live_v4_context(self):
        self.assertTrue(
            hasattr(claude_bridge, "answer_user_question"),
            "claude_bridge.answer_user_question must be implemented in Step 2",
        )
        seen = []

        def ok_runner(cmd, **kwargs):
            seen.append((cmd, kwargs.get("input")))
            return _FakeCompletedProcess(returncode=0, stdout="Breadth is 8/10 green with VWAP support at 25,972.")

        for provider, expected_bin in (("claude", "claude"), ("codex", "codex"), ("gemini", "gemini")):
            res = claude_bridge.answer_user_question(
                question="Is breadth supporting this long?",
                payload=self.payload,
                deterministic_call=self.det_call,
                recent_messages=[{"role": "assistant", "text": self.det_call["one_liner"]}],
                config=claude_bridge.BridgeConfig(provider=provider, timeout_sec=10),
                runner=ok_runner,
            )
            self.assertTrue(res["used_ai"])
            self.assertEqual(res["provider"], provider)
            self.assertIsNone(res["fallback_reason"])
            self.assertIn("8/10", res["text"])
            last_cmd, last_stdin = seen[-1]
            self.assertEqual(last_cmd[0], expected_bin)
            prompt_blob = last_stdin if last_stdin is not None else " ".join(last_cmd)
            self.assertIn("Is breadth supporting this long?", prompt_blob)
            self.assertIn("NIFTY26DECFUT", prompt_blob)
            self.assertIn("DO LONG", prompt_blob)

    @locked_red_proof
    def test_answer_user_question_falls_back_deterministically_on_cli_failure_or_none(self):
        self.assertTrue(hasattr(claude_bridge, "answer_user_question"))

        def missing_runner(cmd, **kwargs):
            raise FileNotFoundError("claude not installed")

        r_miss = claude_bridge.answer_user_question(
            question="What is the current call?",
            payload=self.payload,
            deterministic_call=self.det_call,
            config=claude_bridge.BridgeConfig(provider="claude", timeout_sec=5),
            runner=missing_runner,
        )
        self.assertFalse(r_miss["used_ai"])
        self.assertEqual(r_miss["fallback_reason"], "claude_cli_not_found")
        self.assertIn("DO LONG", r_miss["text"])
        self.assertIn("NIFTY26DECFUT", r_miss["text"])

        def timeout_runner(cmd, **kwargs):
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=5)

        r_to = claude_bridge.answer_user_question(
            question="What is the stop loss?",
            payload=self.payload,
            deterministic_call=self.det_call,
            config=claude_bridge.BridgeConfig(provider="codex", timeout_sec=5),
            runner=timeout_runner,
        )
        self.assertFalse(r_to["used_ai"])
        self.assertEqual(r_to["fallback_reason"], "codex_cli_timeout")
        self.assertTrue(len(r_to["text"].strip()) > 10)

        r_none = claude_bridge.answer_user_question(
            question="Give me the summary",
            payload=self.payload,
            deterministic_call=self.det_call,
            config=claude_bridge.BridgeConfig(provider="none"),
        )
        self.assertFalse(r_none["used_ai"])
        self.assertEqual(r_none["fallback_reason"], "provider_disabled")
        self.assertIn("DO LONG", r_none["text"])


class TestChatHistoryPersistence(_NiftyBotHTTPTestCase):
    """AC-09: Chat history persists to disk and survives server restarts."""

    @locked_red_proof
    def test_chat_history_persists_to_disk_and_reloads_across_restart(self):
        self._start_server(provider="none", demo=True)
        self._req("POST", "/api/tick", {"demo": True})
        st_q, _ = self._req("POST", "/api/chat", {"message": "Keep this across restart"})
        self.assertEqual(st_q, 200)

        self.assertTrue(os.path.exists(self.chat_file), "chat_history_file must be written to disk")
        before_msgs = json.loads(self._req("GET", "/api/chat")[1])["messages"]
        self.assertEqual(len(before_msgs), 4)  # 2 tick msgs + 1 user + 1 bot reply

        # Simulate full server restart pointing to the same chat_history_file
        self._stop_server()
        self._start_server(provider="none", demo=True)

        after_msgs = json.loads(self._req("GET", "/api/chat")[1])["messages"]
        self.assertEqual(len(after_msgs), 4)
        self.assertEqual([m["text"] for m in after_msgs], [m["text"] for m in before_msgs])
        self.assertEqual(after_msgs[2]["text"], "Keep this across restart")


class TestDesktopAppLauncher(unittest.TestCase):
    """AC-10: Dual Web + standalone Windows Desktop App window launch via Edge/Chrome --app mode."""

    @locked_red_proof
    def test_desktop_app_launcher_uses_edge_or_chrome_app_mode_and_falls_back(self):
        # 1. CLI parser must accept --app flag
        parser = nifty_watch.build_arg_parser()
        opt_strings = {opt for action in parser._actions for opt in action.option_strings}
        self.assertIn("--app", opt_strings, "nifty_watch CLI must support --app flag in Step 2")
        args = parser.parse_args(["--app", "--demo", "--no-browser"])
        self.assertTrue(args.app)

        # 2. launch_desktop_app helper must launch Edge/Chrome with --app=<url>
        self.assertTrue(
            hasattr(nifty_watch, "launch_desktop_app"),
            "nifty_watch.launch_desktop_app must be implemented in Step 2",
        )
        launched = []

        def fake_popen(cmd, **kwargs):
            launched.append(cmd)
            return object()

        res_edge = nifty_watch.launch_desktop_app(
            "http://127.0.0.1:8765",
            which_fn=lambda name: "C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe" if name == "msedge" else None,
            popen_fn=fake_popen,
        )
        self.assertTrue(res_edge["ok"])
        self.assertEqual(res_edge["mode"], "desktop_app")
        self.assertTrue(any("--app=http://127.0.0.1:8765" in part for part in launched[-1]))

        # 3. Graceful fallback to browser when neither Edge nor Chrome is available
        opened_urls = []
        res_fb = nifty_watch.launch_desktop_app(
            "http://127.0.0.1:8765",
            which_fn=lambda _name: None,
            popen_fn=fake_popen,
            browser_open_fn=lambda u: opened_urls.append(u) or True,
        )
        self.assertTrue(res_fb["ok"])
        self.assertEqual(res_fb["mode"], "browser_fallback")
        self.assertEqual(opened_urls, ["http://127.0.0.1:8765"])

        # 4. start-engine.bat supports `app` launch mode
        bat_path = os.path.join(REPO_ROOT, "start-engine.bat")
        with open(bat_path, encoding="utf-8") as f:
            bat_text = f.read()
        self.assertIn("--app", bat_text)


class TestNiftyBotUIShellContract(_NiftyBotHTTPTestCase):
    """AC-11: Chat-first UI shell with compact header and collapsible drawer for 9 edges & journal."""

    @locked_red_proof
    def test_html_shell_is_chat_first_with_composer_and_collapsible_drawer(self):
        self._start_server(provider="none", demo=True)
        st, html_text = self._req("GET", "/")
        self.assertEqual(st, 200)

        # Chat-first shell elements
        self.assertIn("NiftyBot", html_text)
        self.assertIn('id="chat-feed"', html_text)
        self.assertIn('id="chat-input"', html_text)
        self.assertIn('id="chat-send"', html_text)
        self.assertIn("/api/chat", html_text)

        # Collapsible side drawer for secondary panels
        self.assertIn('id="drawer-toggle"', html_text)
        self.assertIn('id="side-drawer"', html_text)

        # Existing v4 dashboard sections preserved inside the drawer so test_app.py stays green
        self.assertIn("All 9 v4 Edge Statuses", html_text)
        self.assertIn("Groww 1-Strike ITM CE / PE Card", html_text)
        self.assertIn("Manual Trade Controls", html_text)
        self.assertIn("Trade Journal", html_text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
