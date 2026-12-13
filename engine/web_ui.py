#!/usr/bin/env python3
"""Local browser GUI dashboard for Nifty Futures v4 Engine (http://127.0.0.1:8765).

Pure Python standard library (`http.server.ThreadingHTTPServer`), zero external build step.
Displays:
- Live Action Banner + Claude subscription bridge status
- All 9 v4 Edge Statuses
- Groww 1-strike ITM CE / PE Strike Card
- Order-Flow Read (VWAP, Breadth, Basis, OI, Walls, Pro Flags, Global Pulse)
- Trade Journal Table + KPIs
- Manual Open / Scale-T1 / Close Trade controls
"""
from __future__ import annotations

import datetime
import json
import os
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
if ENGINE_DIR not in sys.path:
    sys.path.insert(0, ENGINE_DIR)

import alerts  # noqa: E402
import claude_bridge  # noqa: E402
import journal  # noqa: E402
import live_engine as eng  # noqa: E402
import nifty_watch  # noqa: E402


class DashboardContext:
    """Thread-safe runtime state shared between the HTTP handlers and watcher thread."""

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
        self.tick_fn = tick_fn
        self.bridge_runner = bridge_runner
        self.alert_runner = alert_runner
        self.alert_opener = alert_opener

        self._lock = threading.Lock()
        self.latest_cycle: dict | None = None
        self.last_error: str | None = None
        self.prev_signature: str | None = None

    def refresh(self, demo_override: bool | None = None) -> dict:
        use_demo = self.demo if demo_override is None else bool(demo_override)
        try:
            cycle = nifty_watch.run_cycle(
                symbol=self.symbol,
                prev_signature=self.prev_signature,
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
        return {
            "ok": True,
            "engine_version": eng.ENGINE_VERSION,
            "server_time_ist": now.strftime("%I:%M:%S %p IST"),
            "interval_sec": self.interval_sec,
            "ai_provider": self.bridge_cfg.provider,
            "demo_mode": self.demo,
            "last_error": err,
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
<title>Nifty v4 Order-Flow Engine — Local Dashboard</title>
<style>
  :root {
    --bg: #0b1120; --panel: #111827; --panel2: #0f172a; --border: #1f2937;
    --text: #f8fafc; --muted: #94a3b8; --green: #34d399; --green-bg: #064e3b;
    --red: #f87171; --red-bg: #7f1d1d; --amber: #fbbf24; --amber-bg: #78350f;
    --blue: #38bdf8; --slate-bg: #1e293b;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { background: var(--bg); color: var(--text); font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; padding: 18px; line-height: 1.4; }
  .wrap { max-width: 1240px; margin: 0 auto; }
  .topbar { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 14px; }
  .brand { font-size: 18px; font-weight: 700; display: flex; align-items: center; gap: 8px; }
  .pill { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 700; letter-spacing: 0.03em; }
  .pill-v4 { background: #1e3a8a; color: #93c5fd; }
  .pill-active { background: var(--green-bg); color: var(--green); }
  .pill-veto { background: var(--red-bg); color: var(--red); }
  .pill-caution { background: var(--amber-bg); color: var(--amber); }
  .pill-neutral { background: var(--slate-bg); color: var(--muted); }
  .controls { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
  button { background: #1e293b; color: var(--text); border: 1px solid #334155; padding: 7px 12px; border-radius: 8px; cursor: pointer; font-size: 12px; font-weight: 600; }
  button:hover { background: #334155; }
  button.primary { background: #0284c7; border-color: #38bdf8; }
  button.primary:hover { background: #0369a1; }
  button.good { background: #059669; border-color: #34d399; }
  button.danger { background: #b91c1c; border-color: #f87171; }
  .banner { border-radius: 12px; padding: 16px 20px; border: 1px solid var(--border); margin-bottom: 14px; display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 12px; }
  .banner-long { background: linear-gradient(135deg, #064e3b, #0f172a); border-color: var(--green); }
  .banner-short { background: linear-gradient(135deg, #7f1d1d, #0f172a); border-color: var(--red); }
  .banner-warn { background: linear-gradient(135deg, #78350f, #0f172a); border-color: var(--amber); }
  .banner-wait { background: linear-gradient(135deg, #1e293b, #0f172a); border-color: #475569; }
  .banner-action { font-size: 26px; font-weight: 800; letter-spacing: 0.02em; }
  .banner-sub { color: #cbd5e1; font-size: 13px; margin-top: 4px; }
  .banner-ai { margin-top: 8px; padding: 8px 10px; border-radius: 8px; background: rgba(15, 23, 42, 0.72); border: 1px solid #334155; font-size: 12px; color: #e2e8f0; }
  .levels { display: flex; gap: 10px; flex-wrap: wrap; }
  .lvl-box { background: rgba(11, 17, 32, 0.75); border: 1px solid #334155; border-radius: 8px; padding: 8px 12px; min-width: 96px; text-align: center; }
  .lvl-box .k { font-size: 10px; color: var(--muted); text-transform: uppercase; font-weight: 700; }
  .lvl-box .v { font-size: 15px; font-weight: 700; font-variant-numeric: tabular-nums; margin-top: 2px; }
  .grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(340px, 1fr)); gap: 14px; margin-bottom: 14px; }
  .grid-3 { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 10px; }
  .card { background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 14px 16px; margin-bottom: 14px; }
  .card h2 { font-size: 13px; text-transform: uppercase; letter-spacing: 0.05em; color: var(--muted); margin-bottom: 10px; display: flex; justify-content: space-between; align-items: center; }
  .edge-card { background: var(--panel2); border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px; }
  .edge-top { display: flex; justify-content: space-between; align-items: center; gap: 6px; margin-bottom: 4px; }
  .edge-name { font-size: 12px; font-weight: 700; color: #e2e8f0; }
  .edge-head { font-size: 12px; font-weight: 600; color: var(--blue); word-break: break-word; }
  .edge-det { font-size: 11px; color: var(--muted); margin-top: 3px; }
  .opt-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 10px; }
  .opt-box { background: var(--panel2); border: 1px solid var(--border); border-radius: 10px; padding: 12px; }
  .opt-title { font-size: 11px; color: var(--muted); font-weight: 700; text-transform: uppercase; }
  .opt-name { font-size: 15px; font-weight: 700; margin: 4px 0; }
  .opt-meta { font-size: 12px; color: #cbd5e1; font-variant-numeric: tabular-nums; }
  .kpi-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(120px, 1fr)); gap: 8px; margin-bottom: 10px; }
  .kpi { background: var(--panel2); border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; }
  .kpi .k { font-size: 10px; color: var(--muted); text-transform: uppercase; }
  .kpi .v { font-size: 16px; font-weight: 700; font-variant-numeric: tabular-nums; margin-top: 2px; }
  .g { color: var(--green); } .r { color: var(--red); } .a { color: var(--amber); } .muted { color: var(--muted); font-size: 12px; }
  .flag-list { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
  .flag { background: #1e293b; border: 1px solid #334155; border-radius: 6px; padding: 3px 8px; font-size: 11px; color: #e2e8f0; }
  .form-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(110px, 1fr)); gap: 8px; margin-bottom: 8px; }
  input, select { background: #0f172a; color: var(--text); border: 1px solid #334155; border-radius: 6px; padding: 6px 8px; font-size: 12px; width: 100%; }
  table { width: 100%; border-collapse: collapse; font-size: 12px; font-variant-numeric: tabular-nums; }
  th, td { text-align: left; padding: 7px 8px; border-bottom: 1px solid var(--border); }
  th { color: var(--muted); font-size: 11px; text-transform: uppercase; }
  .toast-msg { font-size: 12px; color: var(--blue); min-height: 18px; }
</style>
</head>
<body>
<div class="wrap">
  <div class="topbar">
    <div class="brand">
      Nifty Order-Flow Engine <span class="pill pill-v4" id="ver-pill">v4</span>
      <span class="muted" id="clock-lbl">--</span>
    </div>
    <div class="controls">
      <span class="toast-msg" id="status-msg"></span>
      <button class="primary" onclick="triggerTick(false)">Refresh Live</button>
      <button onclick="triggerTick(true)">Demo Tick</button>
      <button onclick="sendTestAlert()">Test Alert</button>
    </div>
  </div>

  <div class="banner banner-wait" id="action-banner">
    <div>
      <div class="banner-action" id="action-title">LOADING...</div>
      <div class="banner-sub" id="action-sub">Waiting for first v4 tick...</div>
      <div class="banner-ai" id="ai-box" style="display:none;"></div>
    </div>
    <div class="levels">
      <div class="lvl-box"><div class="k">LTP</div><div class="v" id="lvl-ltp">-</div></div>
      <div class="lvl-box"><div class="k">Entry</div><div class="v" id="lvl-entry">-</div></div>
      <div class="lvl-box"><div class="k">Stop Loss</div><div class="v r" id="lvl-stop">-</div></div>
      <div class="lvl-box"><div class="k">Target T1</div><div class="v g" id="lvl-t1">-</div></div>
      <div class="lvl-box"><div class="k">Runner</div><div class="v" id="lvl-runner">-</div></div>
    </div>
  </div>

  <div class="card">
    <h2>All 9 v4 Edge Statuses <span class="muted" id="sym-lbl">--</span></h2>
    <div class="grid-3" id="edges-grid"></div>
  </div>

  <div class="grid-2">
    <div class="card" style="margin-bottom:0;">
      <h2>Groww 1-Strike ITM CE / PE Card <span class="muted" id="oc-meta">Spot-based</span></h2>
      <div class="opt-grid" id="groww-grid"></div>
    </div>
    <div class="card" style="margin-bottom:0;">
      <h2>Order-Flow Read <span class="muted" id="day-type-lbl">--</span></h2>
      <div class="kpi-row" id="of-kpis"></div>
      <div class="muted" id="global-pulse-line">Global Pulse (display-only, 0 veto): --</div>
      <div class="flag-list" id="flags-box"></div>
    </div>
  </div>

  <div class="card" style="margin-top:14px;">
    <h2>Manual Trade Controls <span class="muted" id="risk-lbl">--</span></h2>
    <div id="active-trade-bar" style="display:none; margin-bottom:10px; padding:10px; background:#0f172a; border:1px solid #334155; border-radius:8px;">
      <div style="display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:8px;">
        <div id="active-trade-text" style="font-size:13px; font-weight:600;"></div>
        <div style="display:flex; gap:6px; align-items:center;">
          <input id="mgmt-price" type="number" step="0.5" placeholder="Price" style="width:105px;" />
          <input id="mgmt-reason" type="text" placeholder="Exit reason" style="width:150px;" />
          <button class="good" id="btn-scale-t1" onclick="scaleT1()">Scale 50% T1</button>
          <button class="danger" onclick="closeTrade()">Close Trade</button>
        </div>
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
      <button class="primary" onclick="openTrade()">Open Trade</button>
    </div>
  </div>

  <div class="card">
    <h2>Trade Journal <span class="muted" id="j-count">0 trades</span></h2>
    <div class="kpi-row" id="j-kpis"></div>
    <div style="overflow-x:auto;">
      <table>
        <thead>
          <tr><th>ID / Date</th><th>Side</th><th>Entry -&gt; Exit</th><th>P&amp;L</th><th>R</th><th>Option</th><th>Setup</th><th>Ver</th></tr>
        </thead>
        <tbody id="j-rows"></tbody>
      </table>
    </div>
  </div>
</div>

<script>
const $ = (id) => document.getElementById(id);
const fmt = (v) => (v === null || v === undefined || v === "") ? "-" : Number(v).toLocaleString("en-IN", { maximumFractionDigits: 1 });
const esc = (v) => String(v ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
let lastAutoFillSig = null;
let formDirty = false;
["tr-side", "tr-entry", "tr-stop", "tr-t1", "tr-setup", "tr-opt", "tr-opt-ltp", "tr-lots"].forEach((id) => {
  const el = $(id);
  if (el) el.addEventListener("input", () => { formDirty = true; });
});

function setMsg(txt) { $("status-msg").textContent = txt || ""; }

function statusPill(st) {
  const s = (st || "NEUTRAL").toUpperCase();
  const cls = s === "ACTIVE" ? "pill-active" : s === "VETO" ? "pill-veto" : s === "CAUTION" ? "pill-caution" : "pill-neutral";
  return `<span class="pill ${cls}">${esc(s)}</span>`;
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
  $("clock-lbl").textContent = `${data.server_time_ist || ""} | AI: ${data.ai_provider || "claude"}`;
  if (data.last_error) setMsg("Last tick error: " + data.last_error);

  const cycle = data.cycle;
  if (cycle && cycle.payload) {
    const p = cycle.payload;
    const c = cycle.action_call || {};
    const ai = cycle.ai_bridge || {};
    $("sym-lbl").textContent = `${p.symbol || "-"} @ ${p.time_ist || "-"}`;

    const banner = $("action-banner");
    banner.className = "banner " + (
      c.action === "DO LONG" ? "banner-long" :
      c.action === "DO SHORT" || c.action === "DO EXIT" ? "banner-short" :
      c.action === "SCALE OUT" || c.action === "MOVE STOP TO BE" ? "banner-warn" : "banner-wait"
    );
    $("action-title").textContent = c.action || "DO WAIT";
    $("action-sub").textContent = `${c.reason || ""} | ${c.groww_option_text || ""}`;
    $("lvl-ltp").textContent = fmt(p.ltp);
    $("lvl-entry").textContent = fmt(c.entry);
    $("lvl-stop").textContent = fmt(c.stop);
    $("lvl-t1").textContent = fmt(c.t1);
    $("lvl-runner").textContent = (c.runner_mode || "-").replace("UNCAPPED_", "");

    const aiBox = $("ai-box");
    if (ai.used_ai) {
      aiBox.style.display = "block";
      aiBox.textContent = `[${(ai.provider || "claude").toUpperCase()} Bridge] ${ai.text || ""}`;
    } else if (ai.fallback_reason && !ai.skipped) {
      aiBox.style.display = "block";
      aiBox.textContent = `[Deterministic v4 Fallback: ${ai.fallback_reason}]`;
    } else {
      aiBox.style.display = "none";
    }

    // Atomically auto-fill open trade fields only on fresh DO LONG/DO SHORT setups (not trade management)
    const go = c.groww_option || {};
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
    $("edges-grid").innerHTML = (cycle.edges || []).map((e) => `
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
  $("risk-lbl").textContent = `Day P&L: ${ts.day_pnl_pts ?? 0} pts | Trades left: ${remTrades} | Loss budget: ${remLoss} pts${ts.daily_loss_locked ? " [LOCKED]" : ""}`;

  const act = ts.active_trade;
  if (act) {
    const actSide = act.direction || act.side || "-";
    const actEntry = act.entry_price ?? act.entry ?? "-";
    const actT1 = act.t1_target ?? act.t1 ?? "-";
    $("active-trade-bar").style.display = "block";
    $("active-trade-text").textContent = `OPEN ${actSide} @ ${actEntry} | SL ${act.stop_loss} | T1 ${actT1} | Unrealized: ${act.unrealized_pts ?? 0} pts | T1 Hit: ${act.t1_hit ? "YES" : "NO"}`;
    const scaleBtn = $("btn-scale-t1");
    if (scaleBtn) scaleBtn.disabled = Boolean(act.t1_hit);
  } else {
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
    ["Profit Factor", `${esc(s.profit_factor || 0)}`],
    ["Max DD", `<span class="r">${esc(s.max_drawdown_pts || 0)}</span>`],
    ["Green Days", `${esc(s.green_days || 0)}/${esc(s.total_days || 0)}`],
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
      <td>${esc(r.engine_version || "-")}</td>
    </tr>`;
  }).join("") || `<tr><td colspan="8" class="muted">No trades logged yet.</td></tr>`;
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
  setMsg(res.ok ? (demo ? "Demo tick updated." : "Live tick updated.") : ("Tick failed: " + res.error));
  await fetchState();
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
setInterval(fetchState, 10000);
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
            path = urlparse(self.path).path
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
                    title="Nifty v4 Test Alert",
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
) -> None:
    ctx = DashboardContext(
        symbol=symbol,
        interval_sec=interval_sec,
        bridge_cfg=bridge_cfg,
        alert_cfg=alert_cfg,
        demo=demo,
        enable_alerts=enable_alerts,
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
