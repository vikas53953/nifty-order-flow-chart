"""Loopback-only HTTP + SSE server (127.0.0.1:8787) and Windows Edge/Chrome --app launcher."""
from __future__ import annotations

import argparse
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import webbrowser
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

from desk.backend.cli_router import CLIFailoverRouter
from desk.backend.db import DeskDB
from desk.backend.orchestrator import DeskOrchestrator
from desk.backend.scheduler import RawTickScheduler
from desk.backend.security import (
    check_bearer_token,
    evaluate_safety_banners,
    generate_boot_token,
    is_trusted_fetch_site,
    is_trusted_host,
    is_trusted_origin,
    validate_loopback_host,
)
from desk.backend.sse_hub import SSEHub
from desk.mcp_servers import mcp_journal, mcp_market_data, mcp_news_web
from desk.mcp_servers.stdio_server import write_mcp_config_file

DESK_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_FRONTEND_HTML = os.path.join(DESK_ROOT, "frontend", "index.html")
DEFAULT_PLAYBOOKS_DIR = os.path.join(DESK_ROOT, "playbooks")
DEFAULT_DATA_DIR = os.path.join(DESK_ROOT, "data")


@dataclass
class DeskContext:
    host: str
    port: int
    boot_token: str
    db: DeskDB
    sse_hub: SSEHub
    router: CLIFailoverRouter
    orchestrator: DeskOrchestrator
    scheduler: RawTickScheduler
    demo: bool = False
    daily_pnl_pts: float = 0.0
    shutdown_event: threading.Event | None = None


class _DemoCompletedProcess:
    def __init__(self, stdout: str, returncode: int = 0, stderr: str = "") -> None:
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = stderr


def _make_demo_cli_runner() -> Callable[..., Any]:
    """Deterministic offline AI simulator for --demo mode (zero external CLI required)."""
    tick_counter = {"n": 0}

    def demo_runner(cmd: list[str], **kwargs: Any) -> _DemoCompletedProcess:
        prompt = kwargs.get("input") or " ".join(cmd)
        # Detect raw tick turn vs interactive Q&A (Chief of Staff embeds tick JSON after "User question:")
        if '"fut_ltp"' in prompt and '"call_wall"' in prompt and "User question:" not in prompt and "Chief of Staff consultation:" not in prompt:
            step = tick_counter["n"] % 3
            tick_counter["n"] += 1
            if step == 0:
                payload = {
                    "action_call": (
                        "DO LONG — NIFTY26DECFUT @ 25,945 | SL 25,905 (-40 pts) | "
                        "T1 26,010 (+65 pts, R:R 1.62) | Groww Pick: NIFTY 15 Dec 25900 CE @ Rs 166.55 (Lot Rs 10,826)"
                    ),
                    "tape_read": (
                        "Price reclaimed session VWAP (25,928) with 8/10 heavyweights green. "
                        "26,000 CE wall unwound -93,480 OI while 25,900 PE added +41,926 OI."
                    ),
                    "setup_signature": "DO LONG|TREND_UP|25900CE",
                    "setup_changed": True,
                    "tool_calls": ["mcp:groww_raw_tick", "mcp:option_chain_oi", "bot:banknifty_check"],
                    "card": {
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
                    },
                }
            elif step == 1:
                payload = {
                    "action_call": (
                        "DO HOLD — NIFTY26DECFUT @ 25,958 | Runner open above VWAP 25,928 | "
                        "Groww Active: NIFTY 15 Dec 25900 CE @ Rs 174.20 (Lot Rs 11,323)"
                    ),
                    "tape_read": (
                        "Setup unchanged: buyers holding above VWAP with 8/10 heavyweights green. "
                        "No duplicate Order-Flow Card emitted on unchanged tick."
                    ),
                    "setup_signature": "DO LONG|TREND_UP|25900CE",
                    "setup_changed": False,
                    "tool_calls": ["mcp:groww_raw_tick", "mcp:option_chain_oi"],
                    "card": None,
                }
            else:
                payload = {
                    "action_call": (
                        "DO WAIT — NIFTY26DECFUT @ 25,940 | Mid-range pause near VWAP | "
                        "Groww Watch: 25900 CE @ Rs 166.55 / 25950 PE @ Rs 138.10"
                    ),
                    "tape_read": (
                        "Quiet 3m bar inside VWAP band; posting visibly per playbook with zero card spam."
                    ),
                    "setup_signature": "DO WAIT|RANGE|NONE",
                    "setup_changed": False,
                    "tool_calls": ["mcp:groww_raw_tick"],
                    "card": None,
                }
        else:
            low = prompt.lower()
            user_q_lines = [ln for ln in low.splitlines() if ln.strip().startswith("user question:")]
            user_q_line = user_q_lines[-1] if user_q_lines else ""
            if user_q_line and ("brief" in user_q_line or "status" in user_q_line or "desk" in user_q_line):
                payload = {
                    "text": (
                        "Desk brief: Nifty Bot is LONG above VWAP (25,928) with 8/10 heavyweights green, "
                        "Macro Bot reports balanced VIX 13.8 (display-only), and Journal Coach shows Dec 9-11 benchmark +211.4 pts."
                    ),
                    "tool_calls": ["bot:nifty_bot", "bot:macro_bot", "mcp:journal_sql"],
                }
            elif "26,000" in low or "26000" in low or "fade" in low or "wall" in low:
                payload = {
                    "text": (
                        "26,000 CE OI dropped -93,480 today — call writers are covering, not defending. "
                        "Per your editable nifty.md playbook, fading an unwinding wall with 8/10 heavyweights above VWAP is a trap."
                    ),
                    "tool_calls": ["mcp:option_chain_oi", "playbook:nifty.md"],
                }
            elif "news" in low or "rbi" in low or "shock" in low or "macro" in low:
                payload = {
                    "text": (
                        "Consulted Global & Macro Bot: zero breaking RBI, SEBI, or US macro shocks in the last 30 minutes. "
                        "Global Pulse (display-only, veto_weight=0): Nasdaq +0.35%, India VIX 13.8."
                    ),
                    "tool_calls": ["bot:macro_bot", "mcp:web_news_search"],
                }
            elif "failover" in low or "cap" in low or "429" in low or "claude" in low:
                payload = {
                    "text": (
                        "If Claude CLI hits a 429 or 5-hour cap, the local router automatically hands your editable nifty.md + "
                        "last 6 turns + raw tick JSON to Codex CLI (then Gemini CLI), and auto-recovers after resetsAt."
                    ),
                    "tool_calls": ["router:cli_failover", "playbook:nifty.md"],
                }
            else:
                payload = {
                    "text": (
                        "Desk brief: Nifty Bot is tracking NIFTY26DECFUT above VWAP (25,928) with 8/10 heavyweights green. "
                        "Dec 9-11 benchmark (+211.4 pts across 8 trades) is loaded in the Journal drawer. Read-only mode active."
                    ),
                    "tool_calls": ["bot:nifty_bot", "bot:macro_bot", "mcp:journal_sql"],
                }

        stream = (
            json.dumps({"type": "system", "session_id": "sess-demo-01"}) + "\n"
            + json.dumps({"type": "rate_limit_event", "status": "allowed"}) + "\n"
            + json.dumps({"type": "result", "result": json.dumps(payload)})
        )
        return _DemoCompletedProcess(stdout=stream, returncode=0)

    return demo_runner


def launch_desktop_app(
    url: str,
    *,
    which_fn: Callable[[str], str | None] | None = None,
    popen_fn: Callable[..., Any] | None = None,
    browser_open_fn: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """Launch standalone frameless Edge/Chrome --app window, falling back to default browser."""
    which = which_fn or shutil.which
    popen = popen_fn or subprocess.Popen
    open_browser = browser_open_fn or webbrowser.open

    candidates = [
        ("msedge", ["msedge", "microsoft-edge"]),
        ("chrome", ["chrome", "google-chrome", "chromium"]),
    ]

    for label, names in candidates:
        exe_path = None
        for name in names:
            exe_path = which(name)
            if exe_path:
                break
        if not exe_path and which_fn is None and os.name == "nt":
            win_paths = (
                [
                    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
                ]
                if label == "msedge"
                else [
                    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                ]
            )
            for wp in win_paths:
                if os.path.isfile(wp):
                    exe_path = wp
                    break

        if exe_path:
            popen([exe_path, f"--app={url}", "--new-window"])
            return {"ok": True, "mode": "desktop_app", "browser": label, "url": url}

    opened = bool(open_browser(url))
    return {"ok": opened, "mode": "browser_fallback", "browser": "default", "url": url}


def _build_handler(ctx: DeskContext) -> type[BaseHTTPRequestHandler]:
    class DeskHTTPHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, default=str, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, status: int, html_text: str) -> None:
            body = html_text.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(length).decode("utf-8", errors="replace")
            if not raw.strip():
                return {}
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError("JSON body must be an object.")
            return data

        def _check_headers_only(self) -> bool:
            if not is_trusted_host(self.headers.get("Host")):
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Untrusted Host header"})
                return False
            if not is_trusted_origin(self.headers.get("Origin"), expected_port=ctx.port):
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Untrusted Origin header"})
                return False
            if not is_trusted_fetch_site(self.headers.get("Sec-Fetch-Site")):
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Cross-site request blocked"})
                return False
            return True

        def _authorize(
            self,
            query_params: dict[str, list[str]],
            *,
            allow_query_token: bool = False,
        ) -> bool:
            if not self._check_headers_only():
                return False
            q_token = (query_params.get("token") or [None])[0] if allow_query_token else None
            if not check_bearer_token(self.headers.get("Authorization"), q_token, ctx.boot_token):
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Missing or invalid bearer token"})
                return False
            return True

        def _serve_index_html(self) -> None:
            if not self._check_headers_only():
                return
            if os.path.isfile(DEFAULT_FRONTEND_HTML):
                with open(DEFAULT_FRONTEND_HTML, encoding="utf-8") as fh:
                    html = fh.read()
            else:
                html = "<html><body><h1>Vikas AI Trading Desk</h1></body></html>"
            # Inject per-boot token safely for loopback browser session
            boot_script = (
                f'<script>window.__DESK_BOOT_TOKEN__ = {json.dumps(ctx.boot_token)};'
                f'window.__DESK_DEMO_MODE__ = {json.dumps(ctx.demo)};</script>'
            )
            if "</head>" in html:
                html = html.replace("</head>", f"{boot_script}\n</head>", 1)
            else:
                html = boot_script + html
            self._send_html(HTTPStatus.OK, html)

        def _serve_sse(self) -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()

            sub_q = ctx.sse_hub.subscribe()
            try:
                self.wfile.write(b": connected\n\n")
                self.wfile.flush()
                while not (ctx.shutdown_event and ctx.shutdown_event.is_set()):
                    try:
                        frame = sub_q.get(timeout=0.5)
                        self.wfile.write(frame.encode("utf-8"))
                        self.wfile.flush()
                    except queue.Empty:
                        try:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                        except OSError:
                            break
                    except OSError:
                        break
            finally:
                ctx.sse_hub.unsubscribe(sub_q)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path in ("/", "/index.html"):
                self._serve_index_html()
                return

            if not path.startswith("/api/"):
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
                return

            if not self._authorize(qs, allow_query_token=(path == "/api/stream")):
                return

            if path == "/api/health":
                health = ctx.router.get_health_snapshot()
                live_pnl = round(
                    ctx.daily_pnl_pts + mcp_journal.get_today_pnl_pts(db_path=ctx.db.db_path),
                    2,
                )
                trades_today = mcp_journal.get_today_trade_count(db_path=ctx.db.db_path)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "read_only": True,
                        "host": ctx.host,
                        "port": ctx.port,
                        "demo": ctx.demo,
                        "daily_pnl_pts": live_pnl,
                        "trades_today": trades_today,
                        "daily_loss_lock_active": live_pnl <= mcp_journal.DAILY_LOSS_LOCK_PTS,
                        "max_trades_lock_active": trades_today >= mcp_journal.MAX_TRADES_PER_DAY,
                        "active_provider": health["active_provider"],
                        "state": health["state"],
                        "failover": health,
                    },
                )
                return

            if path == "/api/bots":
                self._send_json(HTTPStatus.OK, {"bots": ctx.orchestrator.list_bots()})
                return

            if path == "/api/stream":
                self._serve_sse()
                return

            if path == "/api/drawer/tape":
                latest = ctx.db.get_latest_tick_snapshot()
                recent = ctx.db.list_tick_snapshots(limit=12)
                feed_fresh = bool(latest.get("feed_fresh", True)) if latest else True
                live_pnl = round(
                    ctx.daily_pnl_pts + mcp_journal.get_today_pnl_pts(db_path=ctx.db.db_path),
                    2,
                )
                trades_today = mcp_journal.get_today_trade_count(db_path=ctx.db.db_path)
                banners = evaluate_safety_banners(
                    daily_pnl_pts=live_pnl,
                    feed_fresh=feed_fresh,
                    trades_today=trades_today,
                )
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "latest": latest,
                        "recent": recent,
                        "safety_banners": banners,
                        "daily_pnl_pts": live_pnl,
                        "trades_today": trades_today,
                        "daily_loss_lock_active": live_pnl <= mcp_journal.DAILY_LOSS_LOCK_PTS,
                        "max_trades_lock_active": trades_today >= mcp_journal.MAX_TRADES_PER_DAY,
                    },
                )
                return

            if path == "/api/drawer/journal":
                summary = mcp_journal.get_journal_summary(
                    db_path=ctx.db.db_path,
                    include_benchmark=True,
                    pnl_offset_pts=ctx.daily_pnl_pts,
                )
                trades = mcp_journal.list_trades(db_path=ctx.db.db_path, include_benchmark=True)
                live_pnl = summary["today_net_pts"]
                trades_today = summary["today_trade_count"]
                latest = ctx.db.get_latest_tick_snapshot()
                feed_fresh = bool(latest.get("feed_fresh", True)) if latest else True
                banners = evaluate_safety_banners(
                    daily_pnl_pts=live_pnl,
                    feed_fresh=feed_fresh,
                    trades_today=trades_today,
                )
                summary = dict(summary)
                summary["effective_today_net_pts"] = live_pnl
                summary["daily_loss_lock_active"] = live_pnl <= mcp_journal.DAILY_LOSS_LOCK_PTS
                summary["guardrails_active"] = (
                    summary["daily_loss_lock_active"] or summary["max_trades_lock_active"]
                )
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "summary": summary,
                        "trades": trades,
                        "daily_pnl_pts": live_pnl,
                        "trades_today": trades_today,
                        "safety_banners": banners,
                    },
                )
                return

            if path == "/api/trades":
                date_filter = (qs.get("date") or [None])[0]
                mode_filter = (qs.get("mode") or [None])[0]
                trades = ctx.db.list_trades(date=date_filter, mode=mode_filter)
                summary = mcp_journal.get_journal_summary(
                    db_path=ctx.db.db_path,
                    include_benchmark=True,
                    pnl_offset_pts=ctx.daily_pnl_pts,
                )
                self._send_json(HTTPStatus.OK, {"trades": trades, "summary": summary})
                return

            if path == "/api/drawer/failover":
                self._send_json(HTTPStatus.OK, ctx.router.get_health_snapshot())
                return

            if path == "/api/drawer/global_pulse":
                self._send_json(HTTPStatus.OK, mcp_news_web.get_global_pulse(demo=ctx.demo))
                return

            parts = [p for p in path.split("/") if p]
            if len(parts) == 4 and parts[0] == "api" and parts[1] == "bots" and parts[3] == "messages":
                bot_id = parts[2]
                if ctx.db.get_bot(bot_id) is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Bot {bot_id!r} not found"})
                    return
                limit = int((qs.get("limit") or ["200"])[0])
                since_raw = (qs.get("since_id") or [None])[0]
                since_id = int(since_raw) if since_raw is not None else None
                msgs = ctx.db.get_messages(bot_id, limit=limit, since_id=since_id)
                self._send_json(HTTPStatus.OK, {"bot_id": bot_id, "messages": msgs})
                return

            if len(parts) == 3 and parts[0] == "api" and parts[1] == "playbook":
                bot_id = parts[2]
                try:
                    pb = ctx.orchestrator.get_playbook(bot_id)
                    self._send_json(HTTPStatus.OK, pb)
                except KeyError as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint not found"})

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if not self._authorize(qs):
                return

            try:
                body = self._read_json_body()
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Invalid JSON: {exc}"})
                return

            if path in ("/api/trades", "/api/drawer/journal/trades"):
                try:
                    trade = ctx.db.add_trade(
                        direction=body.get("dir") or body.get("direction") or "",
                        pts=body.get("pts"),
                        mode=body.get("mode", "paper"),
                        date=body.get("date"),
                        contract=body.get("contract"),
                        entry_price=body.get("entry_price"),
                        exit_price=body.get("exit_price"),
                        note=body.get("note", ""),
                    )
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return

                summary = mcp_journal.get_journal_summary(
                    db_path=ctx.db.db_path,
                    include_benchmark=True,
                    pnl_offset_pts=ctx.daily_pnl_pts,
                )
                live_pnl = summary["today_net_pts"]
                trades_today = summary["today_trade_count"]
                latest = ctx.db.get_latest_tick_snapshot()
                feed_fresh = bool(latest.get("feed_fresh", True)) if latest else True
                banners = evaluate_safety_banners(
                    daily_pnl_pts=live_pnl,
                    feed_fresh=feed_fresh,
                    trades_today=trades_today,
                )
                summary = dict(summary)
                summary["effective_today_net_pts"] = live_pnl
                summary["daily_loss_lock_active"] = live_pnl <= mcp_journal.DAILY_LOSS_LOCK_PTS
                summary["guardrails_active"] = (
                    summary["daily_loss_lock_active"] or summary["max_trades_lock_active"]
                )
                for b in banners:
                    ctx.sse_hub.publish("safety_banner", b)
                ctx.sse_hub.publish(
                    "trade_logged",
                    {
                        "trade": trade,
                        "summary": summary,
                        "daily_pnl_pts": live_pnl,
                        "trades_today": trades_today,
                        "safety_banners": banners,
                    },
                )
                self._send_json(
                    HTTPStatus.CREATED,
                    {
                        "ok": True,
                        "trade": trade,
                        "summary": summary,
                        "daily_pnl_pts": live_pnl,
                        "trades_today": trades_today,
                        "safety_banners": banners,
                    },
                )
                return

            if path == "/api/bots":
                try:
                    bot = ctx.orchestrator.create_custom_bot(body)
                    self._send_json(HTTPStatus.CREATED, {"ok": True, "bot": bot})
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if path == "/api/tick":
                try:
                    res = ctx.scheduler.run_once()
                    ai_res = res["ai_result"]
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "snapshot_id": res["snapshot_id"],
                            "raw_snapshot": res["raw_snapshot"],
                            "messages": ai_res["messages"],
                            "provider_used": ai_res["provider_used"],
                            "state": ai_res["state"],
                            "failover_notice": ai_res["failover_notice"],
                            "safety_banners": ai_res["safety_banners"],
                        },
                    )
                except Exception as exc:
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
                return

            parts = [p for p in path.split("/") if p]
            if len(parts) == 4 and parts[0] == "api" and parts[1] == "bots" and parts[3] == "chat":
                bot_id = parts[2]
                try:
                    res = ctx.orchestrator.handle_chat(bot_id, body.get("message", ""))
                    self._send_json(HTTPStatus.OK, res)
                except KeyError as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                except Exception as exc:
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint not found"})

        def do_PUT(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if not self._authorize(qs):
                return

            try:
                body = self._read_json_body()
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Invalid JSON: {exc}"})
                return

            parts = [p for p in path.split("/") if p]
            if len(parts) == 3 and parts[0] == "api" and parts[1] == "playbook":
                bot_id = parts[2]
                try:
                    res = ctx.orchestrator.save_playbook(bot_id, body.get("content", ""))
                    self._send_json(HTTPStatus.OK, res)
                except KeyError as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint not found"})

        def do_DELETE(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if not self._authorize(qs):
                return

            parts = [p for p in path.split("/") if p]
            if len(parts) == 3 and parts[0] == "api" and parts[1] == "trades":
                try:
                    trade_id = int(parts[2])
                except ValueError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Trade id must be an integer."})
                    return
                if not ctx.db.delete_trade(trade_id):
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Trade {trade_id} not found"})
                    return
                summary = mcp_journal.get_journal_summary(
                    db_path=ctx.db.db_path,
                    include_benchmark=True,
                    pnl_offset_pts=ctx.daily_pnl_pts,
                )
                live_pnl = summary["today_net_pts"]
                trades_today = summary["today_trade_count"]
                latest = ctx.db.get_latest_tick_snapshot()
                feed_fresh = bool(latest.get("feed_fresh", True)) if latest else True
                banners = evaluate_safety_banners(
                    daily_pnl_pts=live_pnl,
                    feed_fresh=feed_fresh,
                    trades_today=trades_today,
                )
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "deleted": trade_id,
                        "summary": summary,
                        "daily_pnl_pts": live_pnl,
                        "trades_today": trades_today,
                        "safety_banners": banners,
                    },
                )
                return

            if len(parts) == 3 and parts[0] == "api" and parts[1] == "bots":
                bot_id = parts[2]
                try:
                    ctx.orchestrator.delete_custom_bot(bot_id)
                    self._send_json(HTTPStatus.OK, {"ok": True, "deleted": bot_id})
                except KeyError as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint not found"})

    return DeskHTTPHandler


def create_desk_server(
    *,
    host: str = "127.0.0.1",
    port: int = 8787,
    db_path: str | None = None,
    jsonl_path: str | None = None,
    playbooks_dir: str | None = None,
    mcp_config_path: str | None = None,
    tick_fetcher: Callable[[], dict[str, Any]] | None = None,
    cli_runner: Callable[..., Any] | None = None,
    clock_fn: Callable[[], float] | None = None,
    daily_pnl_pts: float = 0.0,
    demo: bool = False,
) -> tuple[ThreadingHTTPServer, DeskContext]:
    """Build and bind the loopback-only Local Multi-Bot AI Trading Desk server."""
    safe_host = validate_loopback_host(host)
    default_db_name = "demo_desk.db" if demo else "desk.db"
    default_jsonl_name = "demo_live_metrics_log.jsonl" if demo else "live_metrics_log.jsonl"
    resolved_db = db_path or os.path.join(DEFAULT_DATA_DIR, default_db_name)
    resolved_jsonl = jsonl_path or os.path.join(DEFAULT_DATA_DIR, default_jsonl_name)
    if playbooks_dir:
        resolved_playbooks = playbooks_dir
    elif demo:
        resolved_playbooks = os.path.join(DEFAULT_DATA_DIR, "demo_playbooks")
        os.makedirs(os.path.join(resolved_playbooks, "bots"), exist_ok=True)
        for root_dir, _, files in os.walk(DEFAULT_PLAYBOOKS_DIR):
            rel = os.path.relpath(root_dir, DEFAULT_PLAYBOOKS_DIR)
            dst_dir = os.path.join(resolved_playbooks, rel) if rel != "." else resolved_playbooks
            os.makedirs(dst_dir, exist_ok=True)
            for fname in files:
                src_f = os.path.join(root_dir, fname)
                dst_f = os.path.join(dst_dir, fname)
                if not os.path.exists(dst_f):
                    shutil.copy2(src_f, dst_f)
    else:
        resolved_playbooks = DEFAULT_PLAYBOOKS_DIR

    db = DeskDB(resolved_db, jsonl_path=resolved_jsonl)
    sse_hub = SSEHub()
    effective_runner = cli_runner or (_make_demo_cli_runner() if demo else None)
    resolved_mcp_config = mcp_config_path or write_mcp_config_file(
        os.path.join(
            os.path.dirname(os.path.abspath(resolved_db)),
            "demo_mcp_servers.json" if demo else "mcp_servers.json",
        ),
        db_path=resolved_db,
        demo=demo,
    )
    router = CLIFailoverRouter(
        db=db,
        runner=effective_runner,
        clock_fn=clock_fn,
        mcp_config_path=resolved_mcp_config,
        demo=demo,
    )
    orchestrator = DeskOrchestrator(
        db=db,
        router=router,
        playbooks_dir=resolved_playbooks,
        sse_hub=sse_hub,
        daily_pnl_pts=daily_pnl_pts,
        demo=demo,
    )

    scheduler = RawTickScheduler(
        db=db,
        fetch_raw_fn=tick_fetcher,
        on_tick_ai_fn=lambda snap: orchestrator.handle_nifty_tick(
            snap,
            daily_pnl_pts=round(
                float(daily_pnl_pts) + mcp_journal.get_today_pnl_pts(db_path=db.db_path),
                2,
            ),
            trades_today=mcp_journal.get_today_trade_count(db_path=db.db_path),
        ),
        interval_sec=180,
        sse_hub=sse_hub,
        demo=demo,
    )

    shutdown_event = threading.Event()
    ctx = DeskContext(
        host=safe_host,
        port=port,
        boot_token=generate_boot_token(),
        db=db,
        sse_hub=sse_hub,
        router=router,
        orchestrator=orchestrator,
        scheduler=scheduler,
        demo=demo,
        daily_pnl_pts=float(daily_pnl_pts),
        shutdown_event=shutdown_event,
    )

    handler_cls = _build_handler(ctx)
    server = ThreadingHTTPServer((safe_host, port), handler_cls)
    server.daemon_threads = True
    ctx.port = server.server_port

    orig_shutdown = server.shutdown

    def _clean_shutdown() -> None:
        shutdown_event.set()
        scheduler.stop()
        orig_shutdown()

    server.shutdown = _clean_shutdown  # type: ignore[method-assign]
    return server, ctx


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Vikas Local Multi-Bot AI Trading Desk (Read-Only)")
    parser.add_argument("--host", default="127.0.0.1", help="Loopback bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8787, help="Port (default: 8787)")
    parser.add_argument("--app", action="store_true", help="Launch Edge/Chrome --app desktop window")
    parser.add_argument("--demo", action="store_true", help="Run offline demo mode with simulated AI + ticks")
    parser.add_argument("--auto-loop", action="store_true", help="Start 3-minute NSE market-hours background loop")
    parser.add_argument("--daily-pnl-pts", type=float, default=0.0, help="Starting intraday P&L offset in points")
    parser.add_argument("--pid-file", default=None, help="Write daemon PID to file for Stop-TradingDesk.bat")
    args = parser.parse_args(argv)

    server, ctx = create_desk_server(
        host=args.host,
        port=args.port,
        demo=args.demo,
        daily_pnl_pts=args.daily_pnl_pts,
    )
    url = f"http://{ctx.host}:{ctx.port}/?token={ctx.boot_token}"

    if args.pid_file:
        os.makedirs(os.path.dirname(os.path.abspath(args.pid_file)), exist_ok=True)
        with open(args.pid_file, "w", encoding="utf-8") as fh:
            fh.write(str(os.getpid()))

    if args.auto_loop:
        ctx.scheduler.start()

    print(f"[Vikas AI Trading Desk] Listening on http://{ctx.host}:{ctx.port} (READ-ONLY, demo={args.demo})")
    print(f"[Vikas AI Trading Desk] Boot URL: {url}")
    sys.stdout.flush()

    if args.app:
        threading.Timer(0.6, lambda: launch_desktop_app(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
        if args.pid_file and os.path.isfile(args.pid_file):
            try:
                os.remove(args.pid_file)
            except OSError:
                pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
