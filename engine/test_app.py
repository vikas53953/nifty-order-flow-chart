#!/usr/bin/env python3
"""Comprehensive unit & HTTP integration tests for the Nifty v4 local CLI, Claude bridge, alerts, and Web GUI."""
import contextlib
import io
import json
import os
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

import alerts
import claude_bridge
import journal
import live_engine as eng
import nifty_watch
import web_ui


class _FakeCompletedProcess:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class _FakeHTTPResponse:
    def __init__(self, status=200, body=b'{"ok":true}'):
        self.status = status
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TestClaudeBridge(unittest.TestCase):
    def setUp(self):
        self.payload = nifty_watch.make_demo_payload()
        self.det_call = nifty_watch.evaluate_action_call(self.payload)

    def test_invokes_claude_cli_on_setup_trigger_and_skips_unchanged(self):
        calls = []

        def fake_runner(cmd, **kwargs):
            calls.append((cmd, kwargs.get("input")))
            return _FakeCompletedProcess(
                returncode=0,
                stdout="DO LONG | Entry 26,018.5 | SL 25,988.5 | T1 26,066.5\nPDL shallow SFP reclaimed with 8/10 breadth; buy NIFTY 15 Dec 25900 Call.",
            )

        cfg = claude_bridge.BridgeConfig(provider="claude", timeout_sec=15)
        res1 = claude_bridge.enhance_setup_call(
            self.payload,
            self.det_call,
            prev_signature=None,
            current_signature=self.det_call["signature"],
            config=cfg,
            runner=fake_runner,
        )
        self.assertTrue(res1["used_ai"])
        self.assertFalse(res1["skipped"])
        self.assertEqual(calls[0][0], ["claude", "--print"])
        self.assertIn("NIFTY26DECFUT", calls[0][1])

        # Same signature on next 3-min tick -> zero Claude invocations
        res2 = claude_bridge.enhance_setup_call(
            self.payload,
            self.det_call,
            prev_signature=self.det_call["signature"],
            current_signature=self.det_call["signature"],
            config=cfg,
            runner=fake_runner,
        )
        self.assertFalse(res2["used_ai"])
        self.assertTrue(res2["skipped"])
        self.assertEqual(len(calls), 1)

    def test_skips_quiet_do_wait_ticks(self):
        wait_call = {"action": "DO WAIT", "one_liner": "[10:00 AM IST] DO WAIT", "order_flow_read": "Quiet"}
        self.assertFalse(claude_bridge.should_invoke_ai(wait_call, None, "DO WAIT|NONE|wait"))
        # Fires once when transitioning back to DO WAIT from an active setup
        self.assertTrue(claude_bridge.should_invoke_ai(wait_call, "DO LONG|LONG|v4_sfp", "DO WAIT|NONE|wait"))

    def test_fallback_when_claude_cli_missing_or_timeout_or_error(self):
        cfg = claude_bridge.BridgeConfig(provider="claude", timeout_sec=5)

        def missing_runner(cmd, **kwargs):
            raise FileNotFoundError("claude not found")

        r_miss = claude_bridge.enhance_setup_call(
            self.payload, self.det_call, None, self.det_call["signature"], config=cfg, runner=missing_runner
        )
        self.assertFalse(r_miss["used_ai"])
        self.assertEqual(r_miss["fallback_reason"], "claude_cli_not_found")
        self.assertIn("DO LONG", r_miss["text"])

        def timeout_runner(cmd, **kwargs):
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=5)

        r_to = claude_bridge.enhance_setup_call(
            self.payload, self.det_call, None, self.det_call["signature"], config=cfg, runner=timeout_runner
        )
        self.assertFalse(r_to["used_ai"])
        self.assertEqual(r_to["fallback_reason"], "claude_cli_timeout")

        def fail_runner(cmd, **kwargs):
            return _FakeCompletedProcess(returncode=1, stderr="auth expired")

        r_err = claude_bridge.enhance_setup_call(
            self.payload, self.det_call, None, self.det_call["signature"], config=cfg, runner=fail_runner
        )
        self.assertFalse(r_err["used_ai"])
        self.assertIn("claude_cli_exit_1", r_err["fallback_reason"])

    def test_alternate_providers_codex_gemini_and_none(self):
        seen_cmds = []

        def ok_runner(cmd, **kwargs):
            seen_cmds.append(cmd)
            return _FakeCompletedProcess(returncode=0, stdout="DO LONG\nConfirmed.")

        r_codex = claude_bridge.enhance_setup_call(
            self.payload, self.det_call, None, self.det_call["signature"],
            config=claude_bridge.BridgeConfig(provider="codex"), runner=ok_runner,
        )
        self.assertTrue(r_codex["used_ai"])
        self.assertEqual(seen_cmds[-1][:2], ["codex", "exec"])

        r_gem = claude_bridge.enhance_setup_call(
            self.payload, self.det_call, None, self.det_call["signature"],
            config=claude_bridge.BridgeConfig(provider="gemini"), runner=ok_runner,
        )
        self.assertTrue(r_gem["used_ai"])
        self.assertEqual(seen_cmds[-1][0], "gemini")

        r_none = claude_bridge.enhance_setup_call(
            self.payload, self.det_call, None, self.det_call["signature"],
            config=claude_bridge.BridgeConfig(provider="none"), runner=ok_runner,
        )
        self.assertFalse(r_none["used_ai"])
        self.assertTrue(r_none["skipped"])


class TestAlertsDispatcher(unittest.TestCase):
    def test_windows_powershell_toast_and_xml_escaping(self):
        captured = []

        def fake_runner(cmd, **kwargs):
            captured.append(cmd)
            return _FakeCompletedProcess(returncode=0)

        res = alerts.send_desktop_alert(
            title="Nifty v4: DO LONG <CE>",
            message="Entry 26,018 & SL 25,988's trail",
            system_name="Windows",
            runner=fake_runner,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["mode"], "windows_powershell_toast")
        self.assertEqual(captured[0][0], "powershell")
        script = captured[0][-1]
        self.assertIn("&lt;CE&gt;", script)
        self.assertIn("&amp;", script)
        self.assertIn("''s trail", script)
        self.assertIn("NotifyIcon", script)

    def test_linux_safe_fallback_never_raises(self):
        def failing_runner(cmd, **kwargs):
            raise FileNotFoundError("no notify-send")

        res = alerts.send_desktop_alert(
            title="Nifty v4", message="Safe fallback", system_name="Linux", runner=failing_runner
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["mode"], "fallback_log")

    def test_ntfy_and_telegram_phone_webhooks(self):
        requests_seen = []

        def fake_opener(req, timeout=6):
            requests_seen.append((req.full_url, req.data, dict(req.header_items())))
            return _FakeHTTPResponse(status=200)

        cfg = alerts.AlertConfig(
            desktop_enabled=True,
            ntfy_topic="vikas-nifty-private",
            telegram_bot_token="123456:SECRET_TOKEN",
            telegram_chat_id="99887766",
        )
        out = alerts.dispatch_alert(
            title="DO LONG",
            message="NIFTY26DECFUT 26018",
            urgency="high",
            config=cfg,
            system_name="Windows",
            runner=lambda cmd, **kw: _FakeCompletedProcess(0),
            opener=fake_opener,
        )
        self.assertTrue(out["ok"])
        self.assertEqual(len(out["channels"]), 3)
        self.assertEqual(requests_seen[0][0], "https://ntfy.sh/vikas-nifty-private")
        self.assertIn("api.telegram.org/bot123456:SECRET_TOKEN/sendMessage", requests_seen[1][0])

        # Verify Telegram error redacts bot token
        def broken_opener(req, timeout=6):
            raise RuntimeError("failed connecting to 123456:SECRET_TOKEN")

        err_res = alerts.send_telegram_alert("123456:SECRET_TOKEN", "99887766", "T", "M", opener=broken_opener)
        self.assertFalse(err_res["ok"])
        self.assertNotIn("SECRET_TOKEN", err_res["error"])
        self.assertIn("[REDACTED]", err_res["error"])


class TestNiftyWatchCLI(unittest.TestCase):
    def test_nine_edges_summary_and_action_evaluation(self):
        payload = nifty_watch.make_demo_payload()
        edges = nifty_watch.summarize_nine_edges(payload)
        self.assertEqual(len(edges), 9)
        self.assertEqual([e["id"] for e in edges], list(range(1, 10)))

        call = nifty_watch.evaluate_action_call(payload)
        self.assertEqual(call["action"], "DO LONG")
        self.assertEqual(call["side"], "LONG")
        self.assertIn("NIFTY 15 Dec 25900 Call", call["one_liner"])

        # Wall no-chase guardrail blocks LONG within 25 pts of resistance wall
        payload["nearest_walls"]["dist_res"] = 18.0
        blocked = nifty_watch.evaluate_action_call(payload)
        self.assertEqual(blocked["action"], "DO WAIT")
        self.assertIn("25 pts", blocked["reason"])

        # Active trade T1 hit -> SCALE OUT
        payload["trade_state"] = {
            "active_trade": {"side": "LONG", "entry": 25950.0, "stop_loss": 25920.0, "t1": 26000.0, "unrealized_pts": 68.5}
        }
        payload["pro_flags"] = ["T1_HIT_SCALE_50_MOVE_BE (T1 26000)"]
        scale = nifty_watch.evaluate_action_call(payload)
        self.assertEqual(scale["action"], "SCALE OUT")

    def test_cli_once_demo_prints_one_liner_and_read(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = nifty_watch.main(["--once", "--demo", "--provider", "none", "--no-alerts"])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("DO LONG", out)
        self.assertIn("NIFTY 15 Dec 25900 Call", out)
        self.assertIn("Read: Day: TREND_UP", out)


class TestWebUIDashboardHTTP(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.state_file = os.path.join(self.tmpdir.name, "live_state.json")
        self.risk_file = os.path.join(self.tmpdir.name, "risk_config.json")
        self.csv_file = os.path.join(self.tmpdir.name, "trade_journal.csv")
        self.html_file = os.path.join(self.tmpdir.name, "trade_journal_report.html")
        journal.ensure_backfilled(csv_path=self.csv_file, html_path=self.html_file)

        self.ctx = web_ui.DashboardContext(
            symbol="AUTO",
            interval_sec=180,
            bridge_cfg=claude_bridge.BridgeConfig(provider="none"),
            alert_cfg=alerts.AlertConfig(desktop_enabled=True),
            demo=True,
            enable_alerts=True,
            state_file=self.state_file,
            risk_config_file=self.risk_file,
            csv_path=self.csv_file,
            html_path=self.html_file,
            alert_runner=lambda cmd, **kw: _FakeCompletedProcess(0),
        )
        self.server = web_ui.create_server(host="127.0.0.1", port=0, ctx=self.ctx)
        self.port = self.server.server_port
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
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

    def test_dashboard_html_and_health(self):
        status, html_text = self._req("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("Nifty v4 Order-Flow Engine", html_text)
        self.assertIn("All 9 v4 Edge Statuses", html_text)
        self.assertIn("Groww 1-Strike ITM CE / PE Card", html_text)
        self.assertIn("Manual Trade Controls", html_text)
        self.assertIn("Trade Journal", html_text)

        h_status, h_raw = self._req("GET", "/api/health")
        self.assertEqual(h_status, 200)
        h_data = json.loads(h_raw)
        self.assertTrue(h_data["ok"])
        self.assertEqual(h_data["engine_version"], "v4")

    def test_tick_state_trade_lifecycle_and_journal_api(self):
        # 1. Trigger demo tick
        st, raw = self._req("POST", "/api/tick", {"demo": True})
        self.assertEqual(st, 200)
        tick_res = json.loads(raw)
        self.assertTrue(tick_res["ok"])
        self.assertEqual(len(tick_res["cycle"]["edges"]), 9)
        self.assertEqual(tick_res["cycle"]["action_call"]["action"], "DO LONG")

        # 2. Fetch full state
        st, raw = self._req("GET", "/api/state")
        self.assertEqual(st, 200)
        state = json.loads(raw)
        self.assertEqual(state["engine_version"], "v4")
        self.assertEqual(state["journal"]["stats"]["total_trades"], 8)

        # 3. Open -> Scale T1 -> Close trade via HTTP API
        st, raw = self._req("POST", "/api/trade/open", {
            "side": "LONG", "entry": 26000, "stop": 25970, "t1": 26050,
            "setup_tag": "gui_test_long", "option_contract": "NIFTY26D1525900CE", "option_ltp": 148.5,
        })
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(raw)["ok"])

        st, raw = self._req("POST", "/api/trade/scale-t1", {"price": 26050})
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw)["trade"]["stop_loss"], 26000.0)

        st, raw = self._req("POST", "/api/trade/close", {"price": 26090, "reason": "trail_hit"})
        self.assertEqual(st, 200)
        closed = json.loads(raw)
        self.assertTrue(closed["ok"])
        self.assertEqual(closed["closed_trade"]["pnl_pts"], 70.0)

        # 4. Journal API reflects the new closed trade
        st, raw = self._req("GET", "/api/journal")
        self.assertEqual(st, 200)
        jdata = json.loads(raw)
        self.assertEqual(jdata["stats"]["total_trades"], 9)

        # 5. Test alert & risk-config endpoints
        st, raw = self._req("POST", "/api/alert/test", {})
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(raw)["ok"])

        st, raw = self._req("POST", "/api/risk-config", {"max_trades_per_day": 3})
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw)["risk_config"]["max_trades_per_day"], 3)

        # 6. Error handling (400 & 404)
        st, _ = self._req("POST", "/api/trade/open", {"side": "LONG"})
        self.assertEqual(st, 400)
        st, _ = self._req("GET", "/api/does-not-exist")
        self.assertEqual(st, 404)

    def test_security_host_origin_and_csv_formula_and_engine_edge_fixes(self):
        # SEC_0003: Untrusted Host header (DNS rebinding) blocked with 403
        st, raw = self._req("GET", "/api/state", extra_headers={"Host": "evil.example.com"})
        self.assertEqual(st, 403)
        self.assertIn("untrusted_host", raw)

        # SEC_0001: Cross-origin POST blocked with 403
        st, raw = self._req("POST", "/api/risk-config", {"max_trades_per_day": 1}, extra_headers={"Origin": "https://evil.example.com"})
        self.assertEqual(st, 403)
        self.assertIn("untrusted_origin", raw)

        st, raw = self._req("POST", "/api/risk-config", {"max_trades_per_day": 1}, extra_headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(st, 403)
        self.assertIn("cross_site_request_blocked", raw)

        # BUG_0001 + BUG_0003 + BUG_0004: Float OI + real live_engine active_trade keys + exit flags
        p = nifty_watch.make_demo_payload()
        p["oi_3m"] = 620.5
        p["oi_15m"] = -142.3
        p["trade_state"] = {
            "active_trade": {
                "direction": "SHORT",
                "entry_price": 26000.0,
                "stop_loss": 26030.0,
                "t1_target": 25940.0,
                "unrealized_pts": -31.0,
            }
        }
        p["pro_flags"] = ["ACTIVE_TRADE_STOP_HIT (26031.0 >= 26030.0)"]
        c_exit = nifty_watch.evaluate_action_call(p)
        self.assertEqual(c_exit["action"], "DO EXIT")
        self.assertEqual(c_exit["side"], "SHORT")
        self.assertEqual(c_exit["entry"], 26000.0)
        self.assertEqual(c_exit["t1"], 25940.0)
        self.assertIn("Put", c_exit["groww_option_text"])

        # BUG_0008: Duplicate scale_t1 rejected
        st, _ = self._req("POST", "/api/trade/open", {"side": "LONG", "entry": 26000, "stop": 25970, "t1": 26050, "setup_tag": "=HYPERLINK(\"http://evil\")"})
        self.assertEqual(st, 200)
        st1, _ = self._req("POST", "/api/trade/scale-t1", {"price": 26050})
        self.assertEqual(st1, 200)
        st2, raw2 = self._req("POST", "/api/trade/scale-t1", {"price": 26080})
        self.assertEqual(st2, 400)
        self.assertIn("already scaled", raw2)

        # BUG_0006: Overnight active trade preserved across midnight date change
        next_day_state = eng.load_state("2099-01-01", state_file=self.state_file)
        self.assertIsNotNone(next_day_state["trade_state"]["active_trade"])
        self.assertEqual(next_day_state["trade_state"]["active_trade"]["entry_price"], 26000.0)

        # BUG_0005: Rollover symbol mismatch skips cross-symbol evaluation
        mismatched = eng.evaluate_active_trade(
            next_day_state["trade_state"], ltp=26500.0, trail_15m=None, risk_cfg=eng.load_risk_config(self.risk_file), active_symbol="NIFTY27JANFUT"
        )
        self.assertTrue(any("ACTIVE_TRADE_SYMBOL_MISMATCH" in f for f in mismatched))

        # SEC_0004: Formula prefix neutralized in CSV export on trade close
        st_c, _ = self._req("POST", "/api/trade/close", {"price": 26090, "reason": "done"})
        self.assertEqual(st_c, 200)
        with open(self.csv_file, encoding="utf-8") as f:
            csv_txt = f.read()
        self.assertIn("'=HYPERLINK", csv_txt)


if __name__ == "__main__":
    unittest.main(verbosity=2)
