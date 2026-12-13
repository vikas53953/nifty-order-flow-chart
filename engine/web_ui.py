#!/usr/bin/env python3
"""NiftyBot — Interactive Nifty Futures v4 Order-Flow Chat Agent (http://127.0.0.1:8765).

Pure Python standard library (`http.server.ThreadingHTTPServer`), zero external build step.
Chat-first AI trading desk interface:
- Primary live 3-minute bot chat stream (Message 1: 1-line action call + Groww CE/PE strike;
  Message 2: short order-flow read + visual order-flow card attached ONLY on setup change)
- Interactive bottom chat composer grounded in live v4 state via local CLI (`claude`, `codex`, `gemini`)
  with deterministic v4 fallback
- Compact top status bar (Symbol/LTP, Action Call, Groww strike, Active Trade P&L, AI provider)
- Collapsible right-side drawer holding All 9 v4 Edge Statuses, Groww CE/PE Card, Order-Flow Read,
  Manual Trade Controls, and Trade Journal
- Persistent JSONL chat history (`chat_history.jsonl`) surviving browser refresh and server restart
"""
from __future__ import annotations

import datetime
import json
import os
import sys
import threading
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
if ENGINE_DIR not in sys.path:
    sys.path.insert(0, ENGINE_DIR)

import alerts  # noqa: E402
import claude_bridge  # noqa: E402
import journal  # noqa: E402
import live_engine as eng  # noqa: E402
import nifty_watch  # noqa: E402

DEFAULT_CHAT_HISTORY_FILE = os.path.join(ENGINE_DIR, "chat_history.jsonl")


def _fmt_num(val) -> str:
    if val is None or val == "":
        return "-"
    try:
        return f"{float(val):,.1f}"
    except (TypeError, ValueError):
        return str(val)


def build_order_flow_card(payload: dict, action_call: dict) -> dict:
    """Build the structured visual order-flow card attached on setup changes."""
    p = payload or {}
    call = action_call or {}
    flags = p.get("pro_flags") or []
    amt = p.get("amt_and_absorption") or {}
    pin_sigs = (amt.get("pinbar_absorption") or {}).get("signals") or []
    prior_amt = amt.get("prior_day_poor_extremes") or {}
    sfp = p.get("sfp_signals") or {}
    sfp_sigs = sfp.get("signals") or []
    vwap_prof = p.get("vwap_profile") or {}
    breadth = p.get("breadth") or {}
    walls = p.get("nearest_walls") or {}
    oc = p.get("options_walls") or {}
    day_type = p.get("day_type") or "RANGE"
    session_name = (p.get("session_window") or {}).get("name") or "SESSION"

    # Absorption
    if pin_sigs:
        absorption = pin_sigs[0].get("flag") or "Wall pin-bar absorption active"
    else:
        wall_def = next((f for f in flags if "DEFENDING" in f or "ABSORPTION" in f), None)
        absorption = wall_def or f"Put wall {walls.get('support', '-')} / Call wall {walls.get('resistance', '-')}"

    # Exhaustion
    exh_flag = next((f for f in flags if "EXHAUST" in f or "POOR_HIGH" in f or "POOR_LOW" in f), None)
    if exh_flag:
        exhaustion = exh_flag
    elif prior_amt.get("poor_high") or prior_amt.get("poor_low"):
        parts = []
        if prior_amt.get("poor_high"):
            parts.append(f"Poor High {_fmt_num(prior_amt.get('high'))}")
        if prior_amt.get("poor_low"):
            parts.append(f"Poor Low {_fmt_num(prior_amt.get('low'))}")
        exhaustion = " / ".join(parts)
    else:
        exhaustion = "No exhaustion spike"

    # Delta Flip
    buy_q = p.get("buy_qty")
    sell_q = p.get("sell_qty")
    sbr = p.get("sell_buy_ratio")
    if sbr is not None:
        bias_word = "Buyers dominant" if float(sbr) < 0.9 else "Sellers dominant" if float(sbr) > 1.1 else "Balanced"
        delta_flip = f"{bias_word} (S/B {float(sbr):.2f} | B {buy_q or 0:,} vs S {sell_q or 0:,})"
    else:
        delta_flip = f"OI 3m {float(p.get('oi_3m') or 0):+.0f} / 15m {float(p.get('oi_15m') or 0):+.0f}"

    # Trapped Traders
    trapped_flag = next(
        (f for f in flags if any(k in f for k in ("SFP", "COVERING", "SQUEEZE", "UNWINDING", "TRAP"))),
        None,
    )
    if trapped_flag:
        trapped_traders = trapped_flag
    elif sfp_sigs:
        trapped_traders = sfp_sigs[0].get("flag") or "SFP sweep reclaimed"
    else:
        trapped_traders = "No trapped breakout detected"

    # Flow
    oi_3m = float(p.get("oi_3m") or 0.0)
    oi_15m = float(p.get("oi_15m") or 0.0)
    green = breadth.get("green", 0)
    total_b = breadth.get("total", 10)
    pcr = oc.get("pcr") if isinstance(oc, dict) else None
    flow = f"OI 3m {oi_3m:+.0f} | 15m {oi_15m:+.0f} | Breadth {green}/{total_b} | PCR {pcr if pcr is not None else '-'}"

    # Day Bias
    vwap_val = vwap_prof.get("vwap")
    basis = breadth.get("basis")
    day_bias = f"{day_type} | VWAP {_fmt_num(vwap_val)} | Basis {basis if basis is not None else '-'}"

    # Plan
    entry = call.get("entry")
    stop = call.get("stop")
    t1 = call.get("t1")
    runner = call.get("runner_mode") or "FIXED_T2"
    if entry is not None and stop is not None:
        plan = f"Entry {_fmt_num(entry)} | SL {_fmt_num(stop)} | T1 {_fmt_num(t1)} | {runner}"
    else:
        plan = f"Wait for clean trigger | {call.get('reason') or 'No chase near walls'}"

    # Context
    context = (
        f"{p.get('symbol') or 'NIFTYFUT'} @ {_fmt_num(p.get('ltp'))} | "
        f"{session_name} | Walls {walls.get('support', '-')}/{walls.get('resistance', '-')}"
    )

    # Direction
    side = call.get("side")
    if side in ("LONG", "SHORT"):
        direction = side
    elif "UP" in day_type:
        direction = "BULLISH"
    elif "DOWN" in day_type:
        direction = "BEARISH"
    else:
        direction = "NEUTRAL"

    return {
        "action": call.get("action") or "DO WAIT",
        "groww_option": call.get("groww_option_text") or "Unavailable",
        "absorption": absorption,
        "exhaustion": exhaustion,
        "delta_flip": delta_flip,
        "trapped_traders": trapped_traders,
        "flow": flow,
        "day_bias": day_bias,
        "plan": plan,
        "context": context,
        "direction": direction,
    }


class DashboardContext:
    """Thread-safe runtime state shared between HTTP handlers, chat feed, and watcher thread."""

    def __init__(
        self,
        symbol: str = "AUTO",
        interval_sec: int = 180,
        bridge_cfg: claude_bridge.BridgeConfig | None = None,
        alert_cfg: alerts.AlertConfig | None = None,
        demo: bool = False,
        enable_alerts: bool = True,
        state_file: str = eng.STATE_FILE,
        risk_config_file: str = eng.RISK_CONFIG_FILE,
        csv_path: str = journal.JOURNAL_CSV,
        html_path: str = journal.JOURNAL_HTML,
        chat_history_file: str = DEFAULT_CHAT_HISTORY_FILE,
        tick_fn=None,
        bridge_runner=None,
        alert_runner=None,
        alert_opener=None,
    ):
        self.symbol = symbol
        self.interval_sec = max(int(interval_sec or 180), 5)
        self.bridge_cfg = bridge_cfg or claude_bridge.BridgeConfig.from_env()
        self.alert_cfg = alert_cfg or alerts.AlertConfig.from_env()
        self.demo = demo
        self.enable_alerts = enable_alerts
        self.state_file = state_file
        self.risk_config_file = risk_config_file
        self.csv_path = csv_path
        self.html_path = html_path
        self.chat_history_file = chat_history_file
        self.tick_fn = tick_fn
        self.bridge_runner = bridge_runner
        self.alert_runner = alert_runner
        self.alert_opener = alert_opener

        self._lock = threading.Lock()
        self.latest_cycle: dict | None = None
        self.last_error: str | None = None
        self.prev_signature: str | None = None
        self._chat_messages: list[dict] = []
        self._msg_seq: int = 0
        self._load_chat_history()

    def _load_chat_history(self) -> None:
        if not self.chat_history_file or not os.path.exists(self.chat_history_file):
            return
        loaded: list[dict] = []
        max_seq = 0
        try:
            with open(self.chat_history_file, encoding="utf-8") as fh:
                for line in fh:
                    raw = line.strip()
                    if not raw:
                        continue
                    try:
                        item = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(item, dict) or "text" not in item:
                        continue
                    loaded.append(item)
                    mid = str(item.get("id") or "")
                    if mid.startswith("msg-"):
                        try:
                            max_seq = max(max_seq, int(mid.split("-")[1]))
                        except (ValueError, IndexError):
                            pass
        except OSError:
            return
        self._chat_messages = loaded[-1000:]
        self._msg_seq = max(max_seq, len(loaded))

    def _append_chat_message(
        self,
        *,
        role: str,
        kind: str,
        text: str,
        setup_changed: bool = False,
        card: dict | None = None,
        meta: dict | None = None,
    ) -> dict:
        now = datetime.datetime.now(eng.IST)
        with self._lock:
            self._msg_seq += 1
            msg_meta = dict(meta or {})
            msg = {
                "id": f"msg-{self._msg_seq:04d}-{uuid.uuid4().hex[:6]}",
                "ts_ist": now.strftime("%I:%M:%S %p IST"),
                "role": role,
                "kind": kind,
                "text": text,
                "setup_changed": bool(setup_changed),
                "card": card,
                "meta": msg_meta,
            }
            self._chat_messages.append(msg)
            if len(self._chat_messages) > 1000:
                self._chat_messages = self._chat_messages[-1000:]
            if self.chat_history_file:
                try:
                    parent = os.path.dirname(os.path.abspath(self.chat_history_file))
                    if parent:
                        os.makedirs(parent, exist_ok=True)
                    with open(self.chat_history_file, "a", encoding="utf-8") as fh:
                        fh.write(json.dumps(msg, separators=(",", ":")) + "\n")
                        fh.flush()
                except OSError as exc:
                    msg_meta["persisted"] = False
                    self.last_error = f"chat_history_write_failed: {exc}"
            return msg

    def get_chat_messages(self, since_id: str | None = None, limit: int = 200) -> dict:
        try:
            capped_limit = max(1, min(int(limit or 200), 500))
        except (TypeError, ValueError):
            capped_limit = 200
        with self._lock:
            all_msgs = list(self._chat_messages)
        total = len(all_msgs)
        if since_id:
            idx = next((i for i, m in enumerate(all_msgs) if m.get("id") == since_id), -1)
            if idx >= 0:
                all_msgs = all_msgs[idx + 1:]
        return {
            "ok": True,
            "messages": all_msgs[-capped_limit:],
            "total": total,
        }

    def handle_user_chat(self, message: str, provider_override: str | None = None) -> dict:
        clean_msg = (message or "").strip()
        if not clean_msg:
            return {"ok": False, "error": "message_required"}

        user_msg = self._append_chat_message(
            role="user",
            kind="user_question",
            text=clean_msg,
            setup_changed=False,
            card=None,
            meta={},
        )

        with self._lock:
            cycle = self.latest_cycle
            recent = list(self._chat_messages[-8:])

        payload = (cycle or {}).get("payload")
        action_call = (cycle or {}).get("action_call")
        if payload is None and self.demo:
            payload = nifty_watch.make_demo_payload()
            payload["demo_mode"] = True
            action_call = nifty_watch.evaluate_action_call(payload)

        cfg = self.bridge_cfg
        if provider_override:
            prov = str(provider_override).strip().lower()
            if prov in claude_bridge.SUPPORTED_PROVIDERS:
                cfg = claude_bridge.BridgeConfig(
                    provider=prov,
                    cli_binary=self.bridge_cfg.cli_binary,
                    timeout_sec=self.bridge_cfg.timeout_sec,
                    model=self.bridge_cfg.model,
                )

        ans = claude_bridge.answer_user_question(
            question=clean_msg,
            payload=payload,
            deterministic_call=action_call,
            recent_messages=recent,
            config=cfg,
            runner=self.bridge_runner,
        )

        bot_msg = self._append_chat_message(
            role="assistant",
            kind="bot_reply",
            text=ans["text"],
            setup_changed=False,
            card=None,
            meta={
                "provider": ans.get("provider"),
                "used_ai": bool(ans.get("used_ai")),
                "fallback_reason": ans.get("fallback_reason"),
                "demo": bool((payload or {}).get("demo_mode")),
            },
        )
        return {
            "ok": True,
            "user_message": user_msg,
            "bot_message": bot_msg,
        }

    def refresh(self, demo_override: bool | None = None) -> dict:
        use_demo = self.demo if demo_override is None else bool(demo_override)
        try:
            with self._lock:
                prev_sig = self.prev_signature
            cycle = nifty_watch.run_cycle(
                symbol=self.symbol,
                prev_signature=prev_sig,
                bridge_cfg=self.bridge_cfg,
                alert_cfg=self.alert_cfg,
                demo=use_demo,
                enable_alerts=self.enable_alerts,
                tick_fn=self.tick_fn,
                bridge_runner=self.bridge_runner,
                alert_runner=self.alert_runner,
                alert_opener=self.alert_opener,
            )
            with self._lock:
                self.latest_cycle = cycle
                self.prev_signature = cycle["signature"]
                self.last_error = None

            payload = cycle.get("payload") or {}
            if use_demo:
                payload["demo_mode"] = True
            cycle["demo_mode"] = use_demo
            call = cycle.get("action_call") or {}
            ai = cycle.get("ai_bridge") or {}
            setup_changed = bool(cycle.get("setup_changed"))
            action = call.get("action") or "DO WAIT"

            # Emit Message 1: crisp 1-line action call + Groww 1-strike ITM CE/PE strike
            self._append_chat_message(
                role="assistant",
                kind="action_call",
                text=call.get("one_liner") or action,
                setup_changed=setup_changed,
                card=None,
                meta={
                    "action": action,
                    "side": call.get("side"),
                    "signature": cycle.get("signature"),
                    "symbol": payload.get("symbol"),
                    "ltp": payload.get("ltp"),
                    "demo": use_demo,
                },
            )

            # Attach visual order-flow card ONLY when setup genuinely changes (never on quiet DO WAIT spam)
            attach_card = setup_changed and (
                action != "DO WAIT"
                or (prev_sig is not None and not prev_sig.startswith("DO WAIT|"))
            )
            card = build_order_flow_card(payload, call) if attach_card else None

            read_text = call.get("order_flow_read") or ""
            if ai.get("used_ai") and (ai.get("text") or "").strip():
                ai_note = " ".join(ln.strip() for ln in ai["text"].splitlines() if ln.strip())
                read_text = f"{read_text}\n[{str(ai.get('provider') or 'ai').upper()}] {ai_note}".strip()

            # Emit Message 2: short order-flow read (+ visual card only on setup change)
            self._append_chat_message(
                role="assistant",
                kind="order_flow_read",
                text=read_text,
                setup_changed=setup_changed,
                card=card,
                meta={
                    "action": action,
                    "signature": cycle.get("signature"),
                    "used_ai": bool(ai.get("used_ai")),
                    "provider": ai.get("provider"),
                    "fallback_reason": ai.get("fallback_reason"),
                    "demo": use_demo,
                },
            )

            return {"ok": True, "cycle": cycle}
        except Exception as exc:
            with self._lock:
                self.last_error = str(exc)
            return {"ok": False, "error": str(exc)}

    def get_journal_data(self) -> dict:
        rows = journal.read_journal(self.csv_path)
        stats = journal.compute_stats(rows)
        return {"rows": list(reversed(rows[-30:])), "stats": stats}

    def get_state(self) -> dict:
        now = datetime.datetime.now(eng.IST)
        st = eng.load_state(now.strftime("%Y-%m-%d"), state_file=self.state_file)
        rc = eng.load_risk_config(self.risk_config_file)
        with self._lock:
            cycle = self.latest_cycle
            err = self.last_error
            chat_total = len(self._chat_messages)
        return {
            "ok": True,
            "engine_version": eng.ENGINE_VERSION,
            "server_time_ist": now.strftime("%I:%M:%S %p IST"),
            "interval_sec": self.interval_sec,
            "ai_provider": self.bridge_cfg.provider,
            "demo_mode": self.demo,
            "last_error": err,
            "chat_total": chat_total,
            "cycle": cycle,
            "trade_state": st.get("trade_state"),
            "risk_config": rc,
            "journal": self.get_journal_data(),
        }


DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>NiftyBot — Nifty v4 Order-Flow Engine</title>
<style>
  :root {
    --bg: #080d18; --surface: #0f172a; --surface2: #111c33; --border: #1e293b;
    --border-hi: #334155; --text: #f8fafc; --muted: #94a3b8;
    --green: #34d399; --green-bg: rgba(6, 78, 59, 0.55); --green-bd: #10b981;
    --red: #f87171; --red-bg: rgba(127, 29, 29, 0.55); --red-bd: #ef4444;
    --amber: #fbbf24; --amber-bg: rgba(120, 53, 15, 0.55); --amber-bd: #f59e0b;
    --blue: #38bdf8; --blue-bg: rgba(14, 116, 144, 0.35); --slate-bg: #1e293b;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body { height: 100%; overflow: hidden; background: var(--bg); color: var(--text); font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, sans-serif; line-height: 1.45; }
  .app-shell { display: flex; flex-direction: column; height: 100vh; width: 100%; }

  /* Compact Live Header */
  .topbar {
    display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px;
    padding: 10px 16px; background: var(--surface); border-bottom: 1px solid var(--border); flex-shrink: 0; z-index: 20;
  }
  .brand-group { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  .brand { font-size: 16px; font-weight: 800; letter-spacing: -0.01em; display: flex; align-items: center; gap: 8px; }
  .live-dot { width: 8px; height: 8px; border-radius: 50%; background: var(--green); box-shadow: 0 0 8px var(--green); }
  .pill { display: inline-flex; align-items: center; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 700; letter-spacing: 0.03em; white-space: nowrap; }
  .pill-v4 { background: #1e3a8a; color: #93c5fd; }
  .pill-active { background: var(--green-bg); color: var(--green); border: 1px solid rgba(52,211,153,0.35); }
  .pill-veto { background: var(--red-bg); color: var(--red); border: 1px solid rgba(248,113,113,0.35); }
  .pill-caution { background: var(--amber-bg); color: var(--amber); border: 1px solid rgba(251,191,36,0.35); }
  .pill-neutral { background: var(--slate-bg); color: var(--muted); border: 1px solid var(--border-hi); }
  .pill-blue { background: var(--blue-bg); color: var(--blue); border: 1px solid rgba(56,189,248,0.35); }

  .telemetry-strip { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 12px; font-variant-numeric: tabular-nums; }
  .chip { background: var(--bg); border: 1px solid var(--border); border-radius: 8px; padding: 4px 9px; display: inline-flex; align-items: center; gap: 6px; }
  .chip .k { color: var(--muted); font-size: 10px; text-transform: uppercase; font-weight: 700; }
  .chip .v { font-weight: 700; color: var(--text); }

  .controls { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
  button {
    background: #1e293b; color: var(--text); border: 1px solid #334155;
    padding: 6px 11px; border-radius: 8px; cursor: pointer; font-size: 12px; font-weight: 600; transition: background 0.15s, border-color 0.15s;
  }
  button:hover { background: #334155; }
  button:disabled { opacity: 0.5; cursor: not-allowed; }
  button.primary { background: #0284c7; border-color: #38bdf8; }
  button.primary:hover { background: #0369a1; }
  button.good { background: #059669; border-color: #34d399; }
  button.danger { background: #b91c1c; border-color: #f87171; }
  button.drawer-btn { background: #172554; border-color: #3b82f6; color: #bfdbfe; }
  button.drawer-btn.open { background: #1d4ed8; color: #fff; }
  .toast-msg { font-size: 11px; color: var(--blue); max-width: 220px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

  /* Workspace: Primary Chat Pane + Collapsible Right Drawer */
  .workspace { flex: 1; display: flex; min-height: 0; position: relative; overflow: hidden; }
  .chat-pane { flex: 1; display: flex; flex-direction: column; min-width: 0; height: 100%; }

  #chat-feed {
    flex: 1; overflow-y: auto; padding: 18px 20px 24px;
    display: flex; flex-direction: column; gap: 12px;
    max-width: 920px; width: 100%; margin: 0 auto;
  }

  .empty-state {
    margin: auto; text-align: center; max-width: 520px; padding: 28px 24px;
    background: var(--surface); border: 1px solid var(--border); border-radius: 16px;
  }
  .empty-state h1 { font-size: 20px; font-weight: 800; margin-bottom: 6px; }
  .empty-state p { font-size: 13px; color: var(--muted); margin-bottom: 16px; }
  .quick-chips { display: flex; flex-wrap: wrap; gap: 8px; justify-content: center; }
  .qchip { background: var(--surface2); border: 1px solid var(--border-hi); color: #e2e8f0; border-radius: 999px; padding: 6px 12px; font-size: 12px; cursor: pointer; }
  .qchip:hover { border-color: var(--blue); color: var(--blue); }

  /* Chat Bubbles */
  .msg-row { display: flex; flex-direction: column; max-width: 88%; }
  .msg-row.assistant { align-self: flex-start; width: 100%; max-width: 820px; }
  .msg-row.user { align-self: flex-end; max-width: 72%; }
  .msg-meta { font-size: 11px; color: var(--muted); margin-bottom: 4px; display: flex; align-items: center; gap: 8px; }
  .msg-row.user .msg-meta { justify-content: flex-end; }
  .bubble {
    border-radius: 14px; padding: 11px 15px; border: 1px solid var(--border);
    font-size: 13.5px; white-space: pre-wrap; word-break: break-word;
  }
  .bubble-user { background: #172554; border-color: #2563eb; color: #f8fafc; border-bottom-right-radius: 4px; }
  .bubble-read { background: var(--surface); border-color: var(--border); color: #e2e8f0; border-top-left-radius: 4px; }
  .bubble-reply { background: #0f1f38; border-color: #1e3a5f; color: #f1f5f9; border-top-left-radius: 4px; }
  .bubble-action {
    font-weight: 700; font-size: 14px; font-variant-numeric: tabular-nums;
    border-left: 4px solid #475569; background: var(--surface2);
  }
  .bubble-action.act-long { border-left-color: var(--green); background: linear-gradient(90deg, rgba(6,78,59,0.42), var(--surface2)); }
  .bubble-action.act-short { border-left-color: var(--red); background: linear-gradient(90deg, rgba(127,29,29,0.42), var(--surface2)); }
  .bubble-action.act-warn { border-left-color: var(--amber); background: linear-gradient(90deg, rgba(120,53,15,0.42), var(--surface2)); }
  .bubble-action.act-wait { border-left-color: #64748b; }

  /* Embedded Visual Order-Flow Card (Setup Change Only) */
  .of-card {
    margin-top: 10px; border-radius: 12px; overflow: hidden;
    border: 1px solid var(--border-hi); background: #0b1324;
  }
  .of-card-head {
    padding: 10px 14px; display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 8px;
    border-bottom: 1px solid var(--border); background: rgba(15, 23, 42, 0.9);
  }
  .of-card-head.act-long { background: linear-gradient(135deg, rgba(6,78,59,0.85), rgba(15,23,42,0.95)); }
  .of-card-head.act-short { background: linear-gradient(135deg, rgba(127,29,29,0.85), rgba(15,23,42,0.95)); }
  .of-card-head.act-warn { background: linear-gradient(135deg, rgba(120,53,15,0.85), rgba(15,23,42,0.95)); }
  .of-card-title { font-size: 14px; font-weight: 800; letter-spacing: 0.02em; }
  .of-card-opt { font-size: 12px; color: #cbd5e1; font-weight: 600; }
  .of-card-grid {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 8px; padding: 10px 12px;
  }
  .of-cell { background: rgba(15, 23, 42, 0.72); border: 1px solid var(--border); border-radius: 8px; padding: 7px 9px; }
  .of-cell .k { font-size: 10px; color: var(--muted); text-transform: uppercase; font-weight: 700; letter-spacing: 0.04em; }
  .of-cell .v { font-size: 12px; color: #e2e8f0; margin-top: 2px; font-variant-numeric: tabular-nums; }

  /* Bottom Chat Composer */
  .composer-wrap {
    border-top: 1px solid var(--border); background: var(--surface); padding: 12px 16px; flex-shrink: 0;
  }
  .composer-inner { max-width: 920px; margin: 0 auto; display: flex; flex-direction: column; gap: 8px; }
  .composer-bar { display: flex; gap: 8px; align-items: center; }
  #chat-input {
    flex: 1; background: var(--bg); color: var(--text); border: 1px solid var(--border-hi);
    border-radius: 10px; padding: 10px 14px; font-size: 13.5px; outline: none;
  }
  #chat-input:focus { border-color: var(--blue); box-shadow: 0 0 0 2px rgba(56,189,248,0.18); }
  #chat-send { padding: 10px 18px; border-radius: 10px; font-size: 13px; }
  .composer-hints { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; font-size: 11px; color: var(--muted); }
  .hint-btn { background: transparent; border: 1px solid var(--border); color: var(--muted); border-radius: 999px; padding: 2px 9px; font-size: 11px; font-weight: 500; }
  .hint-btn:hover { border-color: var(--blue); color: var(--blue); background: transparent; }

  /* Collapsible Right-Side Drawer (closed by default) */
  #side-drawer {
    width: 0; opacity: 0; overflow: hidden; border-left: 0 solid var(--border);
    background: #0b1222; transition: width 0.22s ease, opacity 0.18s ease;
    display: flex; flex-direction: column; flex-shrink: 0;
  }
  #side-drawer.open { width: 470px; max-width: 92vw; opacity: 1; border-left-width: 1px; }
  .drawer-header {
    padding: 12px 14px; border-bottom: 1px solid var(--border); background: var(--surface);
    display: flex; justify-content: space-between; align-items: center; flex-shrink: 0;
  }
  .drawer-header h2 { font-size: 13px; text-transform: uppercase; letter-spacing: 0.05em; color: #e2e8f0; }
  .drawer-body { flex: 1; overflow-y: auto; padding: 12px 14px 28px; display: flex; flex-direction: column; gap: 12px; }

  .card { background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 12px 14px; }
  .card h2 { font-size: 12px; text-transform: uppercase; letter-spacing: 0.05em; color: var(--muted); margin-bottom: 10px; display: flex; justify-content: space-between; align-items: center; gap: 8px; }
  .levels { display: grid; grid-template-columns: repeat(5, 1fr); gap: 6px; }
  .lvl-box { background: var(--bg); border: 1px solid var(--border); border-radius: 8px; padding: 6px; text-align: center; }
  .lvl-box .k { font-size: 9px; color: var(--muted); text-transform: uppercase; font-weight: 700; }
  .lvl-box .v { font-size: 13px; font-weight: 700; font-variant-numeric: tabular-nums; margin-top: 2px; }

  .edges-list { display: grid; grid-template-columns: 1fr; gap: 8px; }
  .edge-card { background: var(--bg); border: 1px solid var(--border); border-radius: 9px; padding: 9px 11px; }
  .edge-top { display: flex; justify-content: space-between; align-items: center; gap: 6px; margin-bottom: 3px; }
  .edge-name { font-size: 12px; font-weight: 700; color: #e2e8f0; }
  .edge-head { font-size: 12px; font-weight: 600; color: var(--blue); word-break: break-word; }
  .edge-det { font-size: 11px; color: var(--muted); margin-top: 2px; }

  .opt-grid { display: grid; grid-template-columns: 1fr; gap: 8px; }
  .opt-box { background: var(--bg); border: 1px solid var(--border); border-radius: 9px; padding: 10px 12px; }
  .opt-title { font-size: 11px; color: var(--muted); font-weight: 700; text-transform: uppercase; }
  .opt-name { font-size: 14px; font-weight: 700; margin: 3px 0; }
  .opt-meta { font-size: 11.5px; color: #cbd5e1; font-variant-numeric: tabular-nums; }

  .kpi-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(110px, 1fr)); gap: 6px; margin-bottom: 8px; }
  .kpi { background: var(--bg); border: 1px solid var(--border); border-radius: 8px; padding: 7px 9px; }
  .kpi .k { font-size: 10px; color: var(--muted); text-transform: uppercase; }
  .kpi .v { font-size: 14px; font-weight: 700; font-variant-numeric: tabular-nums; margin-top: 2px; }

  .g { color: var(--green); } .r { color: var(--red); } .a { color: var(--amber); } .muted { color: var(--muted); font-size: 11.5px; }
  .flag-list { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 8px; }
  .flag { background: #1e293b; border: 1px solid #334155; border-radius: 6px; padding: 2px 7px; font-size: 10.5px; color: #e2e8f0; }

  .form-row { display: grid; grid-template-columns: repeat(2, 1fr); gap: 6px; margin-bottom: 8px; }
  input, select { background: var(--bg); color: var(--text); border: 1px solid #334155; border-radius: 6px; padding: 6px 8px; font-size: 12px; width: 100%; }
  table { width: 100%; border-collapse: collapse; font-size: 11.5px; font-variant-numeric: tabular-nums; }
  th, td { text-align: left; padding: 6px; border-bottom: 1px solid var(--border); }
  th { color: var(--muted); font-size: 10px; text-transform: uppercase; }
</style>
</head>
<body>
<div class="app-shell">
  <header class="topbar">
    <div class="brand-group">
      <div class="brand">
        <span class="live-dot"></span>
        NiftyBot <span class="pill pill-v4" id="ver-pill">v4</span>
      </div>
      <div class="telemetry-strip">
        <span class="chip"><span class="k" id="hdr-sym">NIFTY</span><span class="v" id="hdr-ltp">-</span></span>
        <span class="pill pill-neutral" id="hdr-action">DO WAIT</span>
        <span class="chip"><span class="k">Groww</span><span class="v" id="hdr-groww">-</span></span>
        <span class="chip" id="hdr-pnl-chip" style="display:none;"><span class="k">Trade</span><span class="v" id="hdr-pnl">-</span></span>
        <span class="pill pill-blue" id="hdr-provider">AI: claude</span>
        <span class="muted" id="clock-lbl">--</span>
      </div>
    </div>
    <div class="controls">
      <span class="toast-msg" id="status-msg"></span>
      <button class="primary" onclick="triggerTick(false)">Refresh Live</button>
      <button onclick="triggerTick(true)">Demo Tick</button>
      <button onclick="sendTestAlert()">Test Alert</button>
      <button class="drawer-btn" id="drawer-toggle" onclick="toggleDrawer()">9 Edges &amp; Journal</button>
    </div>
  </header>

  <div class="workspace">
    <main class="chat-pane">
      <div id="chat-feed">
        <div class="empty-state" id="empty-state">
          <h1>NiftyBot Order-Flow Desk</h1>
          <p>Live 3-minute Nifty futures action calls, Groww 1-strike ITM CE/PE picks, setup-change cards, and interactive Q&amp;A grounded in v4 state.</p>
          <div class="quick-chips">
            <button class="qchip" onclick="triggerTick(true)">Run Demo Tick</button>
            <button class="qchip" onclick="askQuick('Where is the nearest put wall and call wall?')">Nearest walls?</button>
            <button class="qchip" onclick="askQuick('Explain the current setup and stop loss.')">Explain setup</button>
          </div>
        </div>
      </div>

      <div class="composer-wrap">
        <div class="composer-inner">
          <div class="composer-bar">
            <input id="chat-input" type="text" placeholder="Ask NiftyBot about live tape, walls, VWAP, Groww strike, or active trade..." autocomplete="off" />
            <button class="primary" id="chat-send" onclick="sendChat()">Send</button>
          </div>
          <div class="composer-hints">
            <span>Quick ask:</span>
            <button class="hint-btn" onclick="askQuick('Where is the nearest put wall?')">Nearest put wall</button>
            <button class="hint-btn" onclick="askQuick('Is breadth supporting this move?')">Breadth check</button>
            <button class="hint-btn" onclick="askQuick('What is the stop loss and T1?')">Levels &amp; SL</button>
            <button class="hint-btn" onclick="askQuick('Which Groww option strike is best right now?')">Groww strike</button>
          </div>
        </div>
      </div>
    </main>

    <aside id="side-drawer" aria-label="Nifty v4 Secondary Panels">
      <div class="drawer-header">
        <h2>Nifty v4 Order-Flow Engine — Desk Panel</h2>
        <button onclick="toggleDrawer(false)">Close</button>
      </div>
      <div class="drawer-body">
        <div class="card">
          <h2>Live Levels <span class="muted" id="sym-lbl">--</span></h2>
          <div class="levels">
            <div class="lvl-box"><div class="k">LTP</div><div class="v" id="lvl-ltp">-</div></div>
            <div class="lvl-box"><div class="k">Entry</div><div class="v" id="lvl-entry">-</div></div>
            <div class="lvl-box"><div class="k">SL</div><div class="v r" id="lvl-stop">-</div></div>
            <div class="lvl-box"><div class="k">T1</div><div class="v g" id="lvl-t1">-</div></div>
            <div class="lvl-box"><div class="k">Runner</div><div class="v" id="lvl-runner">-</div></div>
          </div>
        </div>

        <div class="card">
          <h2>All 9 v4 Edge Statuses <span class="muted" id="edges-summary">0 active</span></h2>
          <div class="edges-list" id="edges-grid"></div>
        </div>

        <div class="card">
          <h2>Groww 1-Strike ITM CE / PE Card <span class="muted" id="oc-meta">Spot-based</span></h2>
          <div class="opt-grid" id="groww-grid"></div>
        </div>

        <div class="card">
          <h2>Order-Flow Read <span class="muted" id="day-type-lbl">--</span></h2>
          <div class="kpi-row" id="of-kpis"></div>
          <div class="muted" id="global-pulse-line">Global Pulse (display-only, 0 veto): --</div>
          <div class="flag-list" id="flags-box"></div>
        </div>

        <div class="card">
          <h2>Manual Trade Controls <span class="muted" id="risk-lbl">--</span></h2>
          <div id="active-trade-bar" style="display:none; margin-bottom:10px; padding:10px; background:#080d18; border:1px solid #334155; border-radius:8px;">
            <div id="active-trade-text" style="font-size:12px; font-weight:600; margin-bottom:8px;"></div>
            <div style="display:flex; flex-wrap:wrap; gap:6px; align-items:center;">
              <input id="mgmt-price" type="number" step="0.5" placeholder="Price" style="width:95px;" />
              <input id="mgmt-reason" type="text" placeholder="Exit reason" style="flex:1; min-width:110px;" />
              <button class="good" id="btn-scale-t1" onclick="scaleT1()">Scale 50% T1</button>
              <button class="danger" onclick="closeTrade()">Close Trade</button>
            </div>
          </div>
          <div class="form-row">
            <select id="tr-side"><option value="LONG">LONG</option><option value="SHORT">SHORT</option></select>
            <input id="tr-entry" type="number" step="0.5" placeholder="Entry price" />
            <input id="tr-stop" type="number" step="0.5" placeholder="Stop loss" />
            <input id="tr-t1" type="number" step="0.5" placeholder="Target T1" />
            <input id="tr-setup" type="text" placeholder="Setup tag" />
            <input id="tr-opt" type="text" placeholder="Groww contract" />
            <input id="tr-opt-ltp" type="number" step="0.5" placeholder="Option LTP" />
            <input id="tr-lots" type="number" min="1" value="1" placeholder="Lots" />
          </div>
          <button class="primary" style="width:100%;" onclick="openTrade()">Open Trade</button>
        </div>

        <div class="card">
          <h2>Trade Journal <span class="muted" id="j-count">0 trades</span></h2>
          <div class="kpi-row" id="j-kpis"></div>
          <div style="overflow-x:auto;">
            <table>
              <thead>
                <tr><th>ID / Date</th><th>Side</th><th>Entry -&gt; Exit</th><th>P&amp;L</th><th>R</th><th>Option</th><th>Setup</th></tr>
              </thead>
              <tbody id="j-rows"></tbody>
            </table>
          </div>
        </div>
      </div>
    </aside>
  </div>
</div>

<script>
const $ = (id) => document.getElementById(id);
const fmt = (v) => (v === null || v === undefined || v === "") ? "-" : Number(v).toLocaleString("en-IN", { maximumFractionDigits: 1 });
const esc = (v) => String(v ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");

let lastAutoFillSig = null;
let formDirty = false;
let lastMsgId = null;
const renderedIds = new Set();

["tr-side", "tr-entry", "tr-stop", "tr-t1", "tr-setup", "tr-opt", "tr-opt-ltp", "tr-lots"].forEach((id) => {
  const el = $(id);
  if (el) el.addEventListener("input", () => { formDirty = true; });
});

$("chat-input").addEventListener("keydown", (ev) => {
  if (ev.key === "Enter" && !ev.shiftKey) {
    ev.preventDefault();
    sendChat();
  }
});

document.addEventListener("keydown", (ev) => {
  if (ev.key === "Escape") toggleDrawer(false);
});

function setMsg(txt) { $("status-msg").textContent = txt || ""; }

function toggleDrawer(force) {
  const drawer = $("side-drawer");
  const btn = $("drawer-toggle");
  const open = typeof force === "boolean" ? force : !drawer.classList.contains("open");
  drawer.classList.toggle("open", open);
  btn.classList.toggle("open", open);
}

function actionClass(action) {
  const a = String(action || "DO WAIT").toUpperCase();
  if (a === "DO LONG") return "act-long";
  if (a === "DO SHORT" || a === "DO EXIT") return "act-short";
  if (a === "SCALE OUT" || a === "MOVE STOP TO BE" || a === "DO CHECK") return "act-warn";
  return "act-wait";
}

function actionPillClass(action) {
  const a = String(action || "DO WAIT").toUpperCase();
  if (a === "DO LONG") return "pill-active";
  if (a === "DO SHORT" || a === "DO EXIT") return "pill-veto";
  if (a === "SCALE OUT" || a === "MOVE STOP TO BE" || a === "DO CHECK") return "pill-caution";
  return "pill-neutral";
}

function statusPill(st) {
  const s = (st || "NEUTRAL").toUpperCase();
  const cls = s === "ACTIVE" ? "pill-active" : s === "VETO" ? "pill-veto" : s === "CAUTION" ? "pill-caution" : "pill-neutral";
  return `<span class="pill ${cls}">${esc(s)}</span>`;
}

function renderOrderFlowCard(card) {
  if (!card) return "";
  const actCls = actionClass(card.action);
  const fields = [
    ["Absorption", card.absorption],
    ["Exhaustion", card.exhaustion],
    ["Delta Flip", card.delta_flip],
    ["Trapped Traders", card.trapped_traders],
    ["Flow", card.flow],
    ["Day Bias", card.day_bias],
    ["Plan", card.plan],
    ["Context", card.context],
    ["Direction", card.direction],
  ];
  return `
    <div class="of-card">
      <div class="of-card-head ${actCls}">
        <span class="of-card-title">${esc(card.action || "SETUP CHANGE")} — ORDER-FLOW CARD</span>
        <span class="of-card-opt">${esc(card.groww_option || "")}</span>
      </div>
      <div class="of-card-grid">
        ${fields.map(([k, v]) => `<div class="of-cell"><div class="k">${esc(k)}</div><div class="v">${esc(v ?? "-")}</div></div>`).join("")}
      </div>
    </div>`;
}

function appendChatMessage(msg) {
  if (!msg || !msg.id || renderedIds.has(msg.id)) return;
  renderedIds.add(msg.id);
  lastMsgId = msg.id;

  const empty = $("empty-state");
  if (empty) empty.remove();

  const feed = $("chat-feed");
  const row = document.createElement("div");
  const isUser = msg.role === "user";
  row.className = `msg-row ${isUser ? "user" : "assistant"}`;
  row.dataset.msgId = msg.id;

  const meta = msg.meta || {};
  let label = isUser ? "Vikas" : "NiftyBot";
  let badge = "";
  if (msg.kind === "action_call") {
    label = "NiftyBot · Action Call";
    badge = `<span class="pill ${actionPillClass(meta.action)}">${esc(meta.action || "CALL")}</span>`;
  } else if (msg.kind === "order_flow_read") {
    label = msg.setup_changed ? "NiftyBot · Order-Flow Read (Setup Change)" : "NiftyBot · Order-Flow Read";
  } else if (msg.kind === "bot_reply") {
    const prov = meta.used_ai ? `${meta.provider || "ai"} CLI` : "v4 deterministic";
    badge = `<span class="pill pill-blue">${esc(prov)}</span>`;
  }

  if (meta.demo) {
    badge += `<span class="pill pill-caution">DEMO</span>`;
  }

  let bubbleCls = "bubble ";
  if (isUser) bubbleCls += "bubble-user";
  else if (msg.kind === "action_call") bubbleCls += `bubble-action ${actionClass(meta.action)}`;
  else if (msg.kind === "bot_reply") bubbleCls += "bubble-reply";
  else bubbleCls += "bubble-read";

  row.innerHTML = `
    <div class="msg-meta"><span>${esc(label)}</span>${badge}<span>${esc(msg.ts_ist || "")}</span></div>
    <div class="${bubbleCls}">${esc(msg.text || "")}${renderOrderFlowCard(msg.card)}</div>
  `;
  feed.appendChild(row);
  feed.scrollTop = feed.scrollHeight;
}

async function fetchChat(incremental = true) {
  try {
    const qs = incremental && lastMsgId ? `?since_id=${encodeURIComponent(lastMsgId)}` : "?limit=200";
    const r = await fetch(`/api/chat${qs}`);
    const d = await r.json();
    if (d && d.ok && Array.isArray(d.messages)) {
      d.messages.forEach(appendChatMessage);
    }
  } catch (e) {
    setMsg("Chat sync error: " + e.message);
  }
}

async function sendChat() {
  const input = $("chat-input");
  const btn = $("chat-send");
  const text = (input.value || "").trim();
  if (!text) return;

  input.value = "";
  input.disabled = true;
  btn.disabled = true;
  setMsg("NiftyBot is thinking...");
  try {
    const res = await postJson("/api/chat", { message: text });
    if (res.ok) {
      appendChatMessage(res.user_message);
      appendChatMessage(res.bot_message);
      setMsg("");
    } else {
      setMsg("Chat error: " + (res.error || "failed"));
    }
  } catch (e) {
    setMsg("Chat failed: " + e.message);
  } finally {
    input.disabled = false;
    btn.disabled = false;
    input.focus();
  }
}

function askQuick(text) {
  $("chat-input").value = text;
  sendChat();
}

function renderOptCard(label, opt) {
  if (!opt) return `<div class="opt-box"><div class="opt-title">${esc(label)}</div><div class="muted">Unavailable</div></div>`;
  const grade = opt.quality_grade || "-";
  const gCls = grade === "GOOD" ? "g" : grade === "CAUTION" ? "a" : "r";
  const warns = (opt.quality_warnings || []).join(", ");
  return `
    <div class="opt-box">
      <div class="opt-title">${esc(label)} <span class="${gCls}">[${esc(grade)}]</span></div>
      <div class="opt-name">${esc(opt.display || opt.contract_id || "-")}</div>
      <div class="opt-meta">LTP: <strong>${esc(fmt(opt.ltp))}</strong> | Lot: <strong>Rs ${opt.lot_cost ? Math.round(opt.lot_cost).toLocaleString("en-IN") : "-"}</strong></div>
      <div class="opt-meta">IV: ${esc(opt.iv_pct ?? "-")}% | Delta: ${esc(opt.delta ?? "-")} | Theta/d: ${esc(opt.theta_per_day ?? "-")}</div>
      ${warns ? `<div class="a" style="font-size:11px;margin-top:4px;">${esc(warns)}</div>` : ""}
    </div>`;
}

function renderState(data) {
  $("ver-pill").textContent = data.engine_version || "v4";
  $("hdr-provider").textContent = `AI: ${data.ai_provider || "claude"}`;
  $("clock-lbl").textContent = data.server_time_ist || "--";
  if (data.last_error) setMsg("Last tick error: " + data.last_error);

  const cycle = data.cycle;
  if (cycle && cycle.payload) {
    const p = cycle.payload;
    const c = cycle.action_call || {};
    $("hdr-sym").textContent = p.symbol || "NIFTY";
    $("hdr-ltp").textContent = fmt(p.ltp);
    $("hdr-action").textContent = c.action || "DO WAIT";
    $("hdr-action").className = `pill ${actionPillClass(c.action)}`;
    const go = c.groww_option || {};
    $("hdr-groww").textContent = go.display ? `${go.display} @ ${fmt(go.ltp)}` : (c.groww_option_text || "-");

    $("sym-lbl").textContent = `${p.symbol || "-"} @ ${p.time_ist || "-"}`;
    $("lvl-ltp").textContent = fmt(p.ltp);
    $("lvl-entry").textContent = fmt(c.entry);
    $("lvl-stop").textContent = fmt(c.stop);
    $("lvl-t1").textContent = fmt(c.t1);
    $("lvl-runner").textContent = (c.runner_mode || "-").replace("UNCAPPED_", "");

    // Auto-fill open trade form on fresh DO LONG/DO SHORT setups
    const isFreshEntry = c.action === "DO LONG" || c.action === "DO SHORT";
    const setupKey = `${c.signature || ""}|${c.entry ?? ""}|${c.stop ?? ""}|${c.t1 ?? ""}|${go.contract_id || ""}|${go.ltp ?? ""}`;
    if (!formDirty && isFreshEntry && c.entry && c.stop && setupKey !== lastAutoFillSig) {
      if (c.side) $("tr-side").value = c.side;
      $("tr-entry").value = c.entry;
      $("tr-stop").value = c.stop;
      $("tr-t1").value = c.t1 ?? "";
      $("tr-setup").value = c.setup_tag || "";
      $("tr-opt").value = go.contract_id || "";
      $("tr-opt-ltp").value = go.ltp ?? "";
      lastAutoFillSig = setupKey;
    }

    // 9 edges
    const edges = cycle.edges || [];
    const activeCnt = edges.filter((e) => e.status === "ACTIVE" || e.status === "VETO").length;
    $("edges-summary").textContent = `${activeCnt} active/veto`;
    $("drawer-toggle").textContent = `9 Edges & Journal (${activeCnt})`;
    $("edges-grid").innerHTML = edges.map((e) => `
      <div class="edge-card">
        <div class="edge-top"><span class="edge-name">#${esc(e.id)} ${esc(e.name)}</span>${statusPill(e.status)}</div>
        <div class="edge-head">${esc(e.headline || "-")}</div>
        <div class="edge-det">${esc(e.detail || "")}</div>
      </div>`).join("");

    // Groww CE/PE
    const oc = p.options_walls || {};
    const gw = oc.groww_options || {};
    $("oc-meta").textContent = `Spot ATM ${oc.atm || "-"} | PCR ${oc.pcr ?? "-"} | Exp ${gw.expiry || "-"}`;
    $("groww-grid").innerHTML = renderOptCard("LONG 1-ITM CE", gw.long_pick) + renderOptCard("SHORT 1-ITM PE", gw.short_pick);

    // Order-flow read
    const vp = p.vwap_profile || {};
    const br = p.breadth || {};
    const nw = p.nearest_walls || {};
    $("day-type-lbl").textContent = `${p.day_type || "-"} | ${(p.session_window || {}).name || "-"}`;
    $("of-kpis").innerHTML = [
      ["VWAP", fmt(vp.vwap)],
      ["DPOC", fmt(vp.dpoc)],
      ["Breadth", `${br.green ?? 0}/${br.total ?? 10}`],
      ["Basis", fmt(br.basis)],
      ["OI 3m / 15m", `${p.oi_3m ?? 0} / ${p.oi_15m ?? 0}`],
      ["Walls S / R", `${nw.support ?? "-"} / ${nw.resistance ?? "-"}`],
    ].map(([k, v]) => `<div class="kpi"><div class="k">${k}</div><div class="v">${v}</div></div>`).join("");

    const gp = p.global_pulse || {};
    const vix = (gp.india_vix || {}).price ?? "-";
    const nq = (gp.nasdaq_fut || {}).pct;
    const inr = (gp.usdinr || {}).price ?? "-";
    $("global-pulse-line").textContent = `Global Pulse (display-only, 0 veto): India VIX ${vix} | Nasdaq ${nq !== undefined && nq !== null ? nq + "%" : "-"} | USD/INR ${inr}`;
    $("flags-box").innerHTML = (p.pro_flags || []).slice(0, 14).map((f) => `<span class="flag">${esc(f)}</span>`).join("");
  }

  // Trade state + Risk guardrails
  const ts = data.trade_state || {};
  const rc = data.risk_config || {};
  const remTrades = Math.max((rc.max_trades_per_day || 4) - (ts.trades_today || 0), 0);
  const remLoss = ((rc.max_daily_loss_pts || 60) + (ts.day_pnl_pts || 0)).toFixed(1);
  $("risk-lbl").textContent = `Day P&L: ${ts.day_pnl_pts ?? 0} pts | Left: ${remTrades} | Budget: ${remLoss} pts${ts.daily_loss_locked ? " [LOCKED]" : ""}`;

  const act = ts.active_trade;
  if (act) {
    const actSide = act.direction || act.side || "-";
    const actEntry = act.entry_price ?? act.entry ?? "-";
    const actT1 = act.t1_target ?? act.t1 ?? "-";
    const unrl = Number(act.unrealized_pts ?? 0);
    $("hdr-pnl-chip").style.display = "inline-flex";
    $("hdr-pnl").textContent = `${actSide} ${unrl >= 0 ? "+" : ""}${unrl.toFixed(1)} pts`;
    $("hdr-pnl").className = `v ${unrl >= 0 ? "g" : "r"}`;
    $("active-trade-bar").style.display = "block";
    $("active-trade-text").textContent = `OPEN ${actSide} @ ${actEntry} | SL ${act.stop_loss} | T1 ${actT1} | Unrealized: ${unrl.toFixed(1)} pts | T1 Hit: ${act.t1_hit ? "YES" : "NO"}`;
    const scaleBtn = $("btn-scale-t1");
    if (scaleBtn) scaleBtn.disabled = Boolean(act.t1_hit);
  } else {
    $("hdr-pnl-chip").style.display = "none";
    $("active-trade-bar").style.display = "none";
  }

  // Journal
  const j = data.journal || { rows: [], stats: {} };
  const s = j.stats || {};
  $("j-count").textContent = `${s.total_trades || 0} trades`;
  const netCls = (s.net_pts || 0) >= 0 ? "g" : "r";
  $("j-kpis").innerHTML = [
    ["Net Pts", `<span class="${netCls}">${(s.net_pts || 0) >= 0 ? "+" : ""}${esc(s.net_pts || 0)}</span>`],
    ["Win Rate", `${esc(s.win_rate_pct || 0)}%`],
    ["PF", `${esc(s.profit_factor || 0)}`],
    ["Max DD", `<span class="r">${esc(s.max_drawdown_pts || 0)}</span>`],
  ].map(([k, v]) => `<div class="kpi"><div class="k">${esc(k)}</div><div class="v">${v}</div></div>`).join("");

  $("j-rows").innerHTML = (j.rows || []).map((r) => {
    const pnl = Number(r.pnl_pts || 0);
    const cls = pnl > 0 ? "g" : pnl < 0 ? "r" : "a";
    return `<tr>
      <td><strong>${esc(r.trade_id || "")}</strong><br><span class="muted">${esc(r.date || "")}</span></td>
      <td>${esc(r.direction || "")}</td>
      <td>${esc(r.entry_price || "-")} -&gt; ${esc(r.exit_price || "-")}</td>
      <td class="${cls}">${pnl >= 0 ? "+" : ""}${pnl.toFixed(1)}</td>
      <td>${esc(r.r_multiple || "-")}</td>
      <td>${esc(r.option_contract || "-")}</td>
      <td>${esc(r.setup_tag || "-")}</td>
    </tr>`;
  }).join("") || `<tr><td colspan="7" class="muted">No trades logged yet.</td></tr>`;
}

async function fetchState() {
  try {
    const r = await fetch("/api/state");
    const d = await r.json();
    renderState(d);
  } catch (e) { setMsg("Connection lost: " + e.message); }
}

async function postJson(url, body) {
  const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
  return r.json();
}

async function triggerTick(demo) {
  setMsg(demo ? "Running demo tick..." : "Fetching live tick...");
  const res = await postJson("/api/tick", { demo });
  setMsg(res.ok ? (demo ? "Demo tick posted." : "Live tick posted.") : ("Tick failed: " + res.error));
  await Promise.all([fetchState(), fetchChat(true)]);
}

async function sendTestAlert() {
  const res = await postJson("/api/alert/test", {});
  setMsg(res.ok ? "Test alert dispatched." : "Alert error: " + JSON.stringify(res));
}

async function openTrade() {
  const body = {
    side: $("tr-side").value,
    entry: Number($("tr-entry").value),
    stop: Number($("tr-stop").value),
    t1: $("tr-t1").value ? Number($("tr-t1").value) : null,
    setup_tag: $("tr-setup").value || "manual_gui",
    option_contract: $("tr-opt").value || "",
    option_ltp: $("tr-opt-ltp").value ? Number($("tr-opt-ltp").value) : null,
    lots: Number($("tr-lots").value || 1),
  };
  const res = await postJson("/api/trade/open", body);
  if (res.ok) { formDirty = false; lastAutoFillSig = null; }
  setMsg(res.ok ? "Trade opened." : ("Open rejected: " + res.error));
  await fetchState();
}

async function scaleT1() {
  const price = Number($("mgmt-price").value);
  if (!price) { setMsg("Enter scale-out price first."); return; }
  const res = await postJson("/api/trade/scale-t1", { price });
  setMsg(res.ok ? "Scaled 50% at T1; stop moved to BE." : ("Scale failed: " + res.error));
  await fetchState();
}

async function closeTrade() {
  const price = Number($("mgmt-price").value);
  if (!price) { setMsg("Enter exit price first."); return; }
  const res = await postJson("/api/trade/close", { price, reason: $("mgmt-reason").value || "manual_close" });
  setMsg(res.ok ? `Trade closed (${res.closed_trade.pnl_pts} pts).` : ("Close failed: " + res.error));
  await fetchState();
}

fetchState();
fetchChat(false);
setInterval(() => { fetchState(); fetchChat(true); }, 6000);
</script>
</body>
</html>
"""


def _make_handler(ctx: DashboardContext):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            return

        def _send_json(self, data: dict, status: int = HTTPStatus.OK):
            raw = json.dumps(data).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _send_html(self, html_str: str, status: int = HTTPStatus.OK):
            raw = html_str.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self) -> tuple[dict | None, str | None]:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return None, "invalid_content_length"
            if length <= 0:
                return {}, None
            raw = self.rfile.read(length)
            try:
                data = json.loads(raw.decode("utf-8"))
            except Exception:
                return None, "invalid_json"
            if not isinstance(data, dict):
                return None, "json_body_must_be_object"
            return data, None

        def _is_trusted_loopback(self, check_origin: bool = False) -> tuple[bool, str]:
            allowed_hosts = {"127.0.0.1", "localhost", "::1"}
            host_hdr = (self.headers.get("Host") or "").strip()
            if host_hdr:
                parsed_host = urlparse(f"http://{host_hdr}").hostname or ""
                if parsed_host.lower() not in allowed_hosts:
                    return False, "untrusted_host"
            if check_origin:
                sec_fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
                if sec_fetch_site == "cross-site":
                    return False, "cross_site_request_blocked"
                origin = (self.headers.get("Origin") or "").strip()
                if origin:
                    origin_host = (urlparse(origin).hostname or "").lower()
                    if origin_host not in allowed_hosts:
                        return False, "untrusted_origin"
                    if host_hdr:
                        host_port = urlparse(f"http://{host_hdr}").port
                        origin_port = urlparse(origin).port
                        if host_port != origin_port:
                            return False, "origin_port_mismatch"
                referer = (self.headers.get("Referer") or "").strip()
                if referer:
                    ref_host = (urlparse(referer).hostname or "").lower()
                    if ref_host not in allowed_hosts:
                        return False, "untrusted_referer"
            return True, ""

        def do_GET(self):  # noqa: N802
            ok_req, req_err = self._is_trusted_loopback(check_origin=False)
            if not ok_req:
                self._send_json({"ok": False, "error": req_err}, status=HTTPStatus.FORBIDDEN)
                return
            parsed = urlparse(self.path)
            path = parsed.path
            if path in ("/", "/index.html"):
                self._send_html(DASHBOARD_HTML)
                return
            if path == "/api/health":
                now = datetime.datetime.now(eng.IST)
                self._send_json({
                    "ok": True,
                    "engine_version": eng.ENGINE_VERSION,
                    "time_ist": now.strftime("%I:%M:%S %p IST"),
                })
                return
            if path == "/api/state":
                self._send_json(ctx.get_state())
                return
            if path == "/api/journal":
                self._send_json({"ok": True, **ctx.get_journal_data()})
                return
            if path == "/api/chat":
                qs = parse_qs(parsed.query)
                since_id = (qs.get("since_id") or [None])[0]
                limit_raw = (qs.get("limit") or ["200"])[0]
                self._send_json(ctx.get_chat_messages(since_id=since_id, limit=limit_raw))
                return
            self._send_json({"ok": False, "error": "not_found"}, status=HTTPStatus.NOT_FOUND)

        def do_POST(self):  # noqa: N802
            ok_req, req_err = self._is_trusted_loopback(check_origin=True)
            if not ok_req:
                self._send_json({"ok": False, "error": req_err}, status=HTTPStatus.FORBIDDEN)
                return
            path = urlparse(self.path).path
            body, err = self._read_json_body()
            if err:
                self._send_json({"ok": False, "error": err}, status=HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/chat":
                msg_raw = body.get("message")
                if not isinstance(msg_raw, str) or not msg_raw.strip():
                    self._send_json({"ok": False, "error": "message_required"}, status=HTTPStatus.BAD_REQUEST)
                    return
                res = ctx.handle_user_chat(msg_raw, provider_override=body.get("provider"))
                status = HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST
                self._send_json(res, status=status)
                return

            if path == "/api/tick":
                demo_override = body.get("demo") if "demo" in body else None
                res = ctx.refresh(demo_override=demo_override)
                status = HTTPStatus.OK if res.get("ok") else HTTPStatus.INTERNAL_SERVER_ERROR
                self._send_json(res, status=status)
                return

            if path == "/api/trade/open":
                try:
                    side = str(body["side"]).upper()
                    entry = float(body["entry"])
                    stop = float(body["stop"])
                except (KeyError, TypeError, ValueError):
                    self._send_json({"ok": False, "error": "side, entry, and stop are required"}, status=HTTPStatus.BAD_REQUEST)
                    return
                active_sym = ((ctx.latest_cycle or {}).get("payload") or {}).get("symbol")
                if not active_sym:
                    active_sym = (
                        eng.current_month_futures_symbol(datetime.datetime.now(eng.IST))
                        if str(ctx.symbol or "AUTO").upper() == "AUTO"
                        else str(ctx.symbol).upper()
                    )
                res = eng.open_trade(
                    side=side,
                    entry=entry,
                    stop=stop,
                    t1=float(body["t1"]) if body.get("t1") not in (None, "") else None,
                    t2=float(body["t2"]) if body.get("t2") not in (None, "") else None,
                    runner_mode=str(body.get("runner_mode") or "UNCAPPED_TRAIL_15M"),
                    setup_tag=str(body.get("setup_tag") or "manual_gui"),
                    option_contract=str(body.get("option_contract") or ""),
                    option_ltp=float(body["option_ltp"]) if body.get("option_ltp") not in (None, "") else None,
                    lots=int(body.get("lots") or 1),
                    symbol=str(body.get("symbol") or active_sym),
                    state_file=ctx.state_file,
                    risk_config_file=ctx.risk_config_file,
                )
                self._send_json(res, status=HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/trade/scale-t1":
                try:
                    price = float(body["price"])
                except (KeyError, TypeError, ValueError):
                    self._send_json({"ok": False, "error": "price is required"}, status=HTTPStatus.BAD_REQUEST)
                    return
                res = eng.scale_t1(price, state_file=ctx.state_file)
                self._send_json(res, status=HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/trade/close":
                try:
                    price = float(body["price"])
                except (KeyError, TypeError, ValueError):
                    self._send_json({"ok": False, "error": "price is required"}, status=HTTPStatus.BAD_REQUEST)
                    return
                res = eng.close_trade(
                    price,
                    reason=str(body.get("reason") or "manual_close"),
                    mistake_tag=str(body.get("mistake_tag") or "none"),
                    option_exit_ltp=float(body["option_exit_ltp"]) if body.get("option_exit_ltp") not in (None, "") else None,
                    state_file=ctx.state_file,
                    risk_config_file=ctx.risk_config_file,
                    csv_path=ctx.csv_path,
                    html_path=ctx.html_path,
                )
                self._send_json(res, status=HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/alert/test":
                res = alerts.dispatch_alert(
                    title="NiftyBot v4 Test Alert",
                    message="Desktop and phone alert pipeline is ready.",
                    urgency="normal",
                    config=ctx.alert_cfg,
                    runner=ctx.alert_runner,
                    opener=ctx.alert_opener,
                )
                self._send_json(res)
                return

            if path == "/api/risk-config":
                cfg = eng.load_risk_config(ctx.risk_config_file)
                for key in ("max_daily_loss_pts", "max_trades_per_day", "min_rr", "capital_inr", "risk_per_trade_pct", "lot_size"):
                    if key in body:
                        cfg[key] = body[key]
                saved = eng.save_risk_config(cfg, path=ctx.risk_config_file)
                self._send_json({"ok": True, "risk_config": saved})
                return

            self._send_json({"ok": False, "error": "not_found"}, status=HTTPStatus.NOT_FOUND)

    return Handler


def create_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    ctx: DashboardContext | None = None,
) -> ThreadingHTTPServer:
    context = ctx or DashboardContext()
    server = ThreadingHTTPServer((host, port), _make_handler(context))
    server.dashboard_ctx = context  # type: ignore[attr-defined]
    return server


def serve_dashboard(
    host: str = "127.0.0.1",
    port: int = 8765,
    symbol: str = "AUTO",
    interval_sec: int = 180,
    bridge_cfg: claude_bridge.BridgeConfig | None = None,
    alert_cfg: alerts.AlertConfig | None = None,
    demo: bool = False,
    enable_alerts: bool = True,
    chat_history_file: str = DEFAULT_CHAT_HISTORY_FILE,
) -> None:
    ctx = DashboardContext(
        symbol=symbol,
        interval_sec=interval_sec,
        bridge_cfg=bridge_cfg,
        alert_cfg=alert_cfg,
        demo=demo,
        enable_alerts=enable_alerts,
        chat_history_file=chat_history_file,
    )
    stop_event = threading.Event()

    def _bg_loop():
        while not stop_event.is_set():
            ctx.refresh()
            stop_event.wait(ctx.interval_sec)

    worker = threading.Thread(target=_bg_loop, daemon=True)
    worker.start()

    server = create_server(host=host, port=port, ctx=ctx)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        server.server_close()


def main() -> int:
    return nifty_watch.main(["--gui"] + sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
