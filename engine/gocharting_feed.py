#!/usr/bin/env python3
"""GoCharting Live Footprint (1m) & 15m HTF Swing/Range/AMT Data Feed.

Zero external Python dependencies (pure stdlib HTTP + minimal RFC6455 WebSocket
client speaking Chrome DevTools Protocol to a running Chrome instance).

Reads directly from GoCharting Terminal V2's live in-browser Redux/React chart
stores:
  1. Tab 1 (1m Footprint workspace, e.g. CB Nifty Execution - BLACK / -QR5t7Dmu):
     - Live 1m OHLCV + OI + VWAP + Swing levels
     - Tick-level footprint clusters (when authenticated): per-bar buy/sell vol,
       delta, cumulative delta, bar POC, diagonal 3:1 buy/sell imbalances,
       stacked imbalances (3+ levels), unfinished highs/lows, absorption,
       exhaustion, and trapped side
     - Custom CB Lipi indicator values when active on the chart
  2. Tab 2 (plain 15m NSE:NIFTY-I chart):
     - Live 15m OHLCV bars + Swing Indicator levels
     - 15m HTF market structure (fractal swing highs/lows, HH/HL vs LH/LL,
       BOS / CHoCH), balance range & quartile zone, and AMT levels (VAH/POC/VAL,
       poor highs/lows, auction state)

If Chrome CDP is not running or GoCharting is not signed in, footprint reports
`available: False` honestly (never fabricated) while 15m HTF structure can
cleanly fall back to Groww candles resampled to 15-minute IST bars.
"""
from __future__ import annotations

import base64
import datetime
import json
import os
import socket
import struct
import sys
import time
import urllib.parse
import urllib.request
from typing import Any

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

DEFAULT_FOOTPRINT_URL = "https://gocharting.com/terminal/chart/-QR5t7Dmu"
DEFAULT_HTF_15M_URL = "https://gocharting.com/terminal?ticker=NSE:FUTURE:NIFTY-I"
DEFAULT_CDP_URLS = ("http://127.0.0.1:29229", "http://127.0.0.1:9222")


# ---------------------------------------------------------------------------
# Minimal Stdlib RFC6455 WebSocket + CDP Client
# ---------------------------------------------------------------------------

def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("WebSocket closed unexpectedly")
        buf.extend(chunk)
    return bytes(buf)


class _SimpleWS:
    """Minimal blocking RFC6455 WebSocket client over stdlib sockets (ws://)."""

    def __init__(self, url: str, timeout: float = 2.5):
        parsed = urllib.parse.urlparse(url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)

        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode("ascii"))

        resp = bytearray()
        while b"\r\n\r\n" not in resp:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("Failed WebSocket handshake")
            resp.extend(chunk)
        header_end = resp.index(b"\r\n\r\n") + 4
        header_text = resp[:header_end].decode("latin1")
        if "101 " not in header_text.splitlines()[0]:
            raise ConnectionError(f"WebSocket upgrade rejected: {header_text.splitlines()[0]}")
        self._extra = bytes(resp[header_end:])

    def _read_bytes(self, n: int) -> bytes:
        if self._extra:
            if len(self._extra) >= n:
                out, self._extra = self._extra[:n], self._extra[n:]
                return out
            out = bytearray(self._extra)
            self._extra = b""
            out.extend(_recv_exact(self.sock, n - len(out)))
            return bytes(out)
        return _recv_exact(self.sock, n)

    def send_text(self, text: str) -> None:
        payload = text.encode("utf-8")
        mask = os.urandom(4)
        header = bytearray([0x81])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def recv_text(self) -> str:
        chunks = []
        while True:
            b1, b2 = self._read_bytes(2)
            fin = (b1 & 0x80) != 0
            opcode = b1 & 0x0F
            masked = (b2 & 0x80) != 0
            length = b2 & 0x7F
            if length == 126:
                (length,) = struct.unpack("!H", self._read_bytes(2))
            elif length == 127:
                (length,) = struct.unpack("!Q", self._read_bytes(8))
            mask = self._read_bytes(4) if masked else b""
            data = self._read_bytes(length) if length else b""
            if masked:
                data = bytes(b ^ mask[i & 3] for i, b in enumerate(data))

            if opcode == 0x8:  # Close
                raise ConnectionError("WebSocket closed by peer")
            if opcode == 0x9:  # Ping -> reply Pong
                self._send_pong(data)
                continue
            if opcode == 0xA:  # Pong
                continue
            chunks.append(data)
            if fin:
                return b"".join(chunks).decode("utf-8", errors="replace")

    def _send_pong(self, payload: bytes) -> None:
        mask = os.urandom(4)
        header = bytearray([0x8A, 0x80 | min(len(payload), 125)])
        header.extend(mask)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload[:125]))
        self.sock.sendall(bytes(header) + masked)

    def close(self) -> None:
        try:
            self.sock.close()
        except Exception:
            pass


def _cdp_list_targets(cdp_url: str, timeout: float = 1.5) -> list[dict[str, Any]]:
    url = cdp_url.rstrip("/") + "/json"
    req = urllib.request.Request(url, headers={"User-Agent": "NiftyEngine/4"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data if isinstance(data, list) else []


def _cdp_new_tab(cdp_url: str, target_url: str, timeout: float = 3.0) -> dict[str, Any]:
    encoded = urllib.parse.quote(target_url, safe=":/?=&-_.~")
    url = f"{cdp_url.rstrip('/')}/json/new?{encoded}"
    req = urllib.request.Request(url, method="PUT", headers={"User-Agent": "NiftyEngine/4"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _cdp_eval(ws_url: str, expression: str, timeout: float = 2.5) -> Any:
    ws = _SimpleWS(ws_url, timeout=timeout)
    try:
        req_id = 1
        ws.send_text(json.dumps({
            "id": req_id,
            "method": "Runtime.evaluate",
            "params": {"expression": expression, "returnByValue": True, "awaitPromise": False},
        }))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            raw = ws.recv_text()
            msg = json.loads(raw)
            if msg.get("id") == req_id:
                res = msg.get("result") or {}
                if "exceptionDetails" in res:
                    raise RuntimeError(f"JS exception: {res['exceptionDetails']}")
                return (res.get("result") or {}).get("value")
        raise TimeoutError("CDP Runtime.evaluate timed out")
    finally:
        ws.close()


# ---------------------------------------------------------------------------
# In-Page GoCharting Terminal V2 Extractor JS
# ---------------------------------------------------------------------------

_EXTRACT_TAB_JS = r"""(() => {
  const canvas = document.querySelector("canvas.gocharting-canvas");
  if (!canvas) return { ok: false, error: "NO_CANVAS" };
  const rk = Object.keys(canvas).find(k => k.startsWith("__reactInternalInstance") || k.startsWith("__reactFiber"));
  if (!rk) return { ok: false, error: "NO_REACT_FIBER" };
  let f = canvas[rk];
  while (f && !(f.stateNode && f.stateNode.dataManager)) f = f.return;
  if (!f) return { ok: false, error: "NO_CHART_STORE" };

  const sn = f.stateNode;
  const ds = f.memoizedProps.dataStore.getState();
  const st = f.memoizedProps.store.getState();
  const rs = st.transient && st.transient.rootStore ? st.transient.rootStore.getState() : {};
  const main = ds.main || {};
  const md = Array.isArray(main.mergedData) ? main.mergedData : (Array.isArray(main.mainChartData) ? main.mainChartData : []);

  const interval = String(ds.interval || st.interval || "");
  const comboKey = String(ds.comboKey || "");
  const ua = rs.userAuthenticated;
  const authenticated = Boolean(
    ua === true ||
    (ua && typeof ua === "object" && (ua.isAuthenticated === true || ua.email || ua.uid || ua.token || Object.keys(ua).length > 0))
  );

  // Discover indicator accessors by type/name
  const chartObjects = [];
  if (st.config && st.config.charts) {
    for (const ch of Object.values(st.config.charts)) {
      for (const obj of Object.values(ch.objects || {})) {
        chartObjects.push({ id: obj.id, name: obj.name || "", type: obj.type || "", accessor: obj.accessor || obj.id, visible: Boolean(obj.visible) });
      }
    }
  }
  const vwapObj = chartObjects.find(o => o.type === "VWAP");
  const swingObj = chartObjects.find(o => o.type === "SWINGINDICATOR");
  const cbScripts = chartObjects.filter(o => o.type === "GC_SCRIPT");

  const tailCount = interval === "15m" ? 120 : 60;
  const tail = md.slice(-tailCount).map(b => {
    const out = {
      date_str: b.date_str || "",
      open: Number(b.open || 0),
      high: Number(b.high || 0),
      low: Number(b.low || 0),
      close: Number(b.close || 0),
      volume: Number(b.volume || 0),
      open_interest: Number(b.open_interest || 0),
      oiChange: Number(b.oiChange || 0),
      oiDayChange: Number(b.oiDayChange || 0),
      sessionHigh: Number(b.sessionHigh || 0),
      sessionLow: Number(b.sessionLow || 0),
    };
    if (vwapObj && b[vwapObj.accessor] && typeof b[vwapObj.accessor].vwap === "number") {
      out.vwap = b[vwapObj.accessor].vwap;
    }
    if (swingObj && b[swingObj.accessor] !== undefined && b[swingObj.accessor] !== null) {
      out.swing = b[swingObj.accessor];
    }
    return out;
  });

  // Extract CB Lipi script latest non-empty values
  const cbSignals = {};
  const lastBar = md.length ? md[md.length - 1] : null;
  if (lastBar) {
    for (const sc of cbScripts) {
      const val = lastBar[sc.accessor];
      if (val && typeof val === "object" && Object.keys(val).length > 0) {
        cbSignals[sc.name || sc.accessor] = val;
      }
    }
  }

  // Extract raw footprint candles from timeSeriesStoreMap (populated when authenticated)
  let fpPriceDivisor = 10;
  const fpCandles = {};
  try {
    const tsMap = rs.transient && rs.transient.timeSeriesStoreMap;
    if (tsMap && typeof tsMap.entries === "function") {
      for (const [k, storeObj] of tsMap.entries()) {
        if (!k.includes(interval)) continue;
        const gs = storeObj.getState ? storeObj.getState() : {};
        if (gs && gs.footprint && typeof gs.footprint === "object") {
          const wantedDates = new Set(tail.slice(-15).map(x => x.date_str));
          for (const sessObj of Object.values(gs.footprint)) {
            if (!sessObj || !Array.isArray(sessObj.candles)) continue;
            if (typeof sessObj.price_divisor === "number" && sessObj.price_divisor > 0) {
              fpPriceDivisor = sessObj.price_divisor;
            }
            for (const c of sessObj.candles) {
              if (c && wantedDates.has(c.date) && Array.isArray(c.footprint)) {
                fpCandles[c.date] = c.footprint;
              }
            }
          }
        }
      }
    }
  } catch (e) {}

  // Also check precomputed fullCluster Map on dataManager.additionalData as backup
  const fullClusterSummary = {};
  try {
    const fc = sn.dataManager && sn.dataManager.additionalData && sn.dataManager.additionalData.fullCluster;
    if (fc && typeof fc.forEach === "function") {
      const tailDates = new Map();
      for (const b of md.slice(-15)) {
        if (b && b.date && typeof b.date.getTime === "function") {
          tailDates.set(b.date.getTime(), b.date_str);
        }
      }
      fc.forEach((val, ts) => {
        const dstr = tailDates.get(ts);
        if (dstr && val && val.volume) {
          fullClusterSummary[dstr] = {
            total: Number(val.volume.total || 0),
            buy: Number(val.volume.buy || 0),
            sell: Number(val.volume.sell || 0),
            poc: Number(val.volume.poc || 0),
            deltaMax: Number(val.volume.deltaMax || 0),
            deltaMin: Number(val.volume.deltaMin || 0),
          };
        }
      });
    }
  } catch (e) {}

  return {
    ok: true,
    url: location.href,
    title: document.title,
    comboKey,
    interval,
    authenticated,
    mainChartType: main.mainChartType || "",
    lastTradedPrice: main.lastTradedPrice || null,
    totalBars: md.length,
    bars: tail,
    cbSignals,
    fpPriceDivisor,
    fpCandles,
    fullClusterSummary,
  };
})()"""

_SWITCH_TO_15M_JS = r"""(() => {
  const canvas = document.querySelector("canvas.gocharting-canvas");
  if (!canvas) return { ok: false, error: "NO_CANVAS" };
  const rk = Object.keys(canvas).find(k => k.startsWith("__reactInternalInstance") || k.startsWith("__reactFiber"));
  if (!rk) return { ok: false, error: "NO_REACT_FIBER" };
  let f = canvas[rk];
  while (f && !(f.stateNode && f.stateNode.dataManager)) f = f.return;
  if (!f || !f.memoizedProps || !f.memoizedProps.actions) return { ok: false, error: "NO_ACTIONS" };
  const ds = f.memoizedProps.dataStore.getState();
  if (ds.interval !== "15m" && typeof f.memoizedProps.actions.changeInterval === "function") {
    f.memoizedProps.actions.changeInterval("15m");
    return { ok: true, changed: true, from: ds.interval, to: "15m" };
  }
  return { ok: true, changed: false, interval: ds.interval };
})()"""


# ---------------------------------------------------------------------------
# Footprint Analysis (1m Order Flow)
# ---------------------------------------------------------------------------

def analyze_footprint_bars(
    bars: list[dict[str, Any]],
    raw_fp_candles: dict[str, list[Any]],
    price_divisor: float = 10.0,
    full_cluster_summary: dict[str, dict[str, Any]] | None = None,
    imbalance_ratio: float = 3.0,
    min_imbalance_vol: float = 100.0,
) -> dict[str, Any]:
    """Compute institutional footprint metrics per bar and across the recent window."""
    full_cluster_summary = full_cluster_summary or {}
    div = float(price_divisor) if price_divisor and float(price_divisor) > 0 else 10.0

    analyzed: list[dict[str, Any]] = []
    # Restrict footprint window to the latest trading session's IST date
    # so previous-session closing bars never pollute market-open delta/CVD.
    def _session_date(date_str: str) -> str | None:
        if len(date_str) >= 10 and date_str[4] == "-" and date_str[7] == "-":
            try:
                return datetime.datetime.fromisoformat(date_str).astimezone(IST).strftime("%Y-%m-%d")
            except Exception:
                return date_str[:10]
        return None

    latest_session_date = None
    for b in reversed(bars or []):
        sd = _session_date(str(b.get("date_str") or ""))
        if sd:
            latest_session_date = sd
            break

    cum_delta = 0.0

    for bar in bars:
        dstr = str(bar.get("date_str") or "")
        if latest_session_date is not None:
            sd = _session_date(dstr)
            if sd is not None and sd != latest_session_date:
                continue
        raw_levels = raw_fp_candles.get(dstr)
        fc = full_cluster_summary.get(dstr)

        if not raw_levels and not fc:
            continue

        o = float(bar.get("open") or 0.0)
        h = float(bar.get("high") or 0.0)
        l = float(bar.get("low") or 0.0)
        c = float(bar.get("close") or 0.0)

        buy_vol = 0.0
        sell_vol = 0.0
        poc_price = None
        poc_vol = -1.0
        buy_imbs: list[float] = []
        sell_imbs: list[float] = []
        stacked_buy = 0
        stacked_sell = 0
        unfinished_high = False
        unfinished_low = False
        max_level_delta = None
        min_level_delta = None

        if raw_levels:
            # Normalize levels sorted ascending by price
            levels = []
            for row in raw_levels:
                if not isinstance(row, (list, tuple)) or len(row) < 3:
                    continue
                px = round(float(row[0]) / div, 2)
                b_arr = row[1] if isinstance(row[1], (list, tuple)) else []
                s_arr = row[2] if isinstance(row[2], (list, tuple)) else []
                bv = float(b_arr[1]) if len(b_arr) >= 2 else 0.0
                sv = float(s_arr[1]) if len(s_arr) >= 2 else 0.0
                levels.append((px, bv, sv))
            levels.sort(key=lambda x: x[0])

            for px, bv, sv in levels:
                buy_vol += bv
                sell_vol += sv
                tot = bv + sv
                if tot > poc_vol:
                    poc_vol = tot
                    poc_price = px
                ld = bv - sv
                max_level_delta = ld if max_level_delta is None else max(max_level_delta, ld)
                min_level_delta = ld if min_level_delta is None else min(min_level_delta, ld)

            # Diagonal imbalances:
            # Buy imbalance at level i: ask/buy_vol[i] >= ratio * bid/sell_vol[i-1]
            # Sell imbalance at level i: bid/sell_vol[i] >= ratio * ask/buy_vol[i+1]
            # Only compare strictly adjacent price steps and reset stacks across price gaps.
            diffs = [
                round(levels[j][0] - levels[j - 1][0], 6)
                for j in range(1, len(levels))
                if levels[j][0] > levels[j - 1][0]
            ]
            price_step = min(diffs) if diffs else (1.0 / div)
            adj_tol = price_step * 1.05

            cur_buy_stack = 0
            cur_sell_stack = 0
            for i, (px, bv, sv) in enumerate(levels):
                adj_prev = i > 0 and (px - levels[i - 1][0]) <= adj_tol
                if not adj_prev:
                    cur_buy_stack = 0
                is_buy_imb = False
                if adj_prev:
                    prev_sv = levels[i - 1][2]
                    if bv >= min_imbalance_vol and (prev_sv == 0 or bv >= imbalance_ratio * prev_sv):
                        is_buy_imb = True
                if is_buy_imb:
                    buy_imbs.append(px)
                    cur_buy_stack += 1
                    stacked_buy = max(stacked_buy, cur_buy_stack)
                else:
                    cur_buy_stack = 0

                if i > 0 and not adj_prev:
                    cur_sell_stack = 0
                adj_next = (i + 1 < len(levels)) and (levels[i + 1][0] - px) <= adj_tol
                is_sell_imb = False
                if adj_next:
                    next_bv = levels[i + 1][1]
                    if sv >= min_imbalance_vol and (next_bv == 0 or sv >= imbalance_ratio * next_bv):
                        is_sell_imb = True
                if is_sell_imb:
                    sell_imbs.append(px)
                    cur_sell_stack += 1
                    stacked_sell = max(stacked_sell, cur_sell_stack)
                else:
                    cur_sell_stack = 0

            if levels:
                # Unfinished auction: non-zero bid at bar high, or non-zero ask at bar low
                unfinished_high = levels[-1][2] > 0 and levels[-1][1] > 0
                unfinished_low = levels[0][1] > 0 and levels[0][2] > 0
        elif fc:
            buy_vol = float(fc.get("buy") or 0.0)
            sell_vol = float(fc.get("sell") or 0.0)
            poc_price = round(float(fc.get("poc") or 0.0), 2) if fc.get("poc") else None
            max_level_delta = float(fc.get("deltaMax")) if fc.get("deltaMax") is not None else None
            min_level_delta = float(fc.get("deltaMin")) if fc.get("deltaMin") is not None else None

        total_vol = buy_vol + sell_vol
        delta = round(buy_vol - sell_vol, 1)
        cum_delta = round(cum_delta + delta, 1)
        delta_pct = round((delta / total_vol) * 100.0, 1) if total_vol > 0 else 0.0

        # Absorption detection:
        # BUY_ABSORPTION: aggressive selling (delta <= -15% of vol) but candle closes green or in upper 60% of range
        # SELL_ABSORPTION: aggressive buying (delta >= +15% of vol) but candle closes red or in lower 40% of range
        bar_range = max(h - l, 0.1)
        close_pos = (c - l) / bar_range
        absorption = None
        if total_vol >= 200:
            if delta_pct <= -15.0 and (c >= o or close_pos >= 0.6):
                absorption = "BUY_ABSORPTION"
            elif delta_pct >= 15.0 and (c <= o or close_pos <= 0.4):
                absorption = "SELL_ABSORPTION"

        # Exhaustion detection: very thin volume (< 15% of bar avg per level) at high/low extreme
        exhaustion = None
        if raw_levels and len(raw_levels) >= 4 and total_vol > 0:
            avg_lvl = total_vol / len(raw_levels)
            top_tot = levels[-1][1] + levels[-1][2]
            bot_tot = levels[0][1] + levels[0][2]
            if top_tot <= avg_lvl * 0.15 and c < h - bar_range * 0.3:
                exhaustion = "BUYER_EXHAUSTION_HIGH"
            elif bot_tot <= avg_lvl * 0.15 and c > l + bar_range * 0.3:
                exhaustion = "SELLER_EXHAUSTION_LOW"

        analyzed.append({
            "time": dstr,
            "open": round(o, 2),
            "high": round(h, 2),
            "low": round(l, 2),
            "close": round(c, 2),
            "volume": round(total_vol, 1),
            "buy_vol": round(buy_vol, 1),
            "sell_vol": round(sell_vol, 1),
            "delta": delta,
            "cum_delta": cum_delta,
            "delta_pct": delta_pct,
            "poc_price": poc_price,
            "poc_vol": round(poc_vol, 1) if poc_vol >= 0 else None,
            "buy_imbalances": buy_imbs,
            "sell_imbalances": sell_imbs,
            "stacked_buy_imbalances": stacked_buy,
            "stacked_sell_imbalances": stacked_sell,
            "unfinished_high": unfinished_high,
            "unfinished_low": unfinished_low,
            "absorption": absorption,
            "exhaustion": exhaustion,
        })

    if not analyzed:
        return {
            "available": False,
            "bars": [],
            "last_bar_delta": None,
            "delta_3m": None,
            "delta_5m": None,
            "window_cum_delta": None,
            "poc_migration": None,
            "active_imbalance_bias": None,
            "absorption_signals": [],
            "exhaustion_signals": [],
            "trapped_side": "NONE",
        }

    recent3 = analyzed[-3:]
    recent5 = analyzed[-5:]
    delta_3m = round(sum(b["delta"] for b in recent3), 1)
    delta_5m = round(sum(b["delta"] for b in recent5), 1)

    # POC migration across last 3 bars
    pocs = [b["poc_price"] for b in recent3 if b["poc_price"] is not None]
    poc_migration = "FLAT"
    if len(pocs) >= 2:
        if pocs[-1] > pocs[0] + 1.0:
            poc_migration = "UP"
        elif pocs[-1] < pocs[0] - 1.0:
            poc_migration = "DOWN"

    # Stacked imbalance bias in last 3 bars
    max_sb = max(b["stacked_buy_imbalances"] for b in recent3)
    max_ss = max(b["stacked_sell_imbalances"] for b in recent3)
    if max_sb >= 3 and max_sb > max_ss:
        imb_bias = "BUY_STACKED"
    elif max_ss >= 3 and max_ss > max_sb:
        imb_bias = "SELL_STACKED"
    else:
        imb_bias = "BALANCED"

    abs_sigs = [b["absorption"] for b in recent3 if b["absorption"]]
    exh_sigs = [b["exhaustion"] for b in recent3 if b["exhaustion"]]

    # Trapped traders heuristic
    trapped = "NONE"
    if "BUY_ABSORPTION" in abs_sigs and analyzed[-1]["close"] > analyzed[0]["open"]:
        trapped = "TRAPPED_SHORTS"
    elif "SELL_ABSORPTION" in abs_sigs and analyzed[-1]["close"] < analyzed[0]["open"]:
        trapped = "TRAPPED_LONGS"

    return {
        "available": True,
        "bars": analyzed[-10:],
        "last_bar_delta": analyzed[-1]["delta"],
        "last_bar_poc": analyzed[-1]["poc_price"],
        "delta_3m": delta_3m,
        "delta_5m": delta_5m,
        "window_cum_delta": analyzed[-1]["cum_delta"],
        "poc_migration": poc_migration,
        "active_imbalance_bias": imb_bias,
        "max_stacked_buy_3m": max_sb,
        "max_stacked_sell_3m": max_ss,
        "absorption_signals": abs_sigs,
        "exhaustion_signals": exh_sigs,
        "trapped_side": trapped,
    }


# ---------------------------------------------------------------------------
# 15m HTF Swing Highs/Lows, Range & AMT Analyzer
# ---------------------------------------------------------------------------

def groww_candles_to_15m_bars(candles: list[Any]) -> list[dict[str, Any]]:
    """Resample Groww [ts_sec, o, h, l, c, vol] candles into 15-minute IST bars.

    Groww FNO intraday candles report cumulative session volume; detect and
    convert cumulative volume to per-bar delta per IST day before summing.
    """
    parsed: list[tuple[str, datetime.datetime, Any, float]] = []
    for row in candles or []:
        if not isinstance(row, (list, tuple)) or len(row) < 5:
            continue
        ts = int(row[0])
        if ts > 10**11:
            ts //= 1000
        dt = datetime.datetime.fromtimestamp(ts, IST)
        mins = dt.hour * 60 + dt.minute
        if mins < 9 * 60 + 15:
            continue
        raw_v = float(row[5]) if len(row) > 5 and row[5] is not None else 0.0
        parsed.append((dt.strftime("%Y-%m-%d"), dt, row, raw_v))

    # Group by IST trading day and de-cumulate if monotonically non-decreasing
    by_day: dict[str, list[tuple[datetime.datetime, Any, float]]] = {}
    for dstr, dt, row, raw_v in parsed:
        by_day.setdefault(dstr, []).append((dt, row, raw_v))

    buckets: dict[int, list[tuple[datetime.datetime, Any, float]]] = {}
    for dstr in sorted(by_day.keys()):
        day_rows = sorted(by_day[dstr], key=lambda x: x[0])
        vols = [x[2] for x in day_rows]
        is_cumulative = (
            len(vols) >= 3
            and all(vols[i] <= vols[i + 1] for i in range(len(vols) - 1))
            and vols[-1] > vols[0]
        )
        prev_v = 0.0
        for idx, (dt, row, raw_v) in enumerate(day_rows):
            if is_cumulative:
                bar_v = raw_v if idx == 0 else max(raw_v - prev_v, 0.0)
                prev_v = raw_v
            else:
                bar_v = max(raw_v, 0.0)
            mins = dt.hour * 60 + dt.minute
            offset = mins - (9 * 60 + 15)
            b_min = (9 * 60 + 15) + (offset // 15) * 15
            b_dt = dt.replace(hour=b_min // 60, minute=b_min % 60, second=0, microsecond=0)
            key = int(b_dt.timestamp())
            buckets.setdefault(key, []).append((b_dt, row, bar_v))

    out: list[dict[str, Any]] = []
    for key in sorted(buckets.keys()):
        items = buckets[key]
        b_dt = items[0][0]
        rows = [r for _, r, _ in items]
        o = float(rows[0][1])
        h = max(float(r[2]) for r in rows)
        l = min(float(r[3]) for r in rows)
        c = float(rows[-1][4])
        v = sum(bv for _, _, bv in items)
        out.append({
            "date_str": b_dt.isoformat(),
            "open": round(o, 2),
            "high": round(h, 2),
            "low": round(l, 2),
            "close": round(c, 2),
            "volume": round(v, 1),
        })
    return out


def _compute_volume_profile_15m(bars: list[dict[str, Any]], bin_pts: float = 5.0) -> dict[str, Any]:
    if not bars:
        return {"poc": None, "vah": None, "val": None, "total_vol": 0.0}
    bins: dict[float, float] = {}
    total_vol = 0.0
    for b in bars:
        tp = (float(b["high"]) + float(b["low"]) + float(b["close"])) / 3.0
        vol = max(float(b.get("volume") or 1.0), 1.0)
        bucket = round(round(tp / bin_pts) * bin_pts, 2)
        bins[bucket] = bins.get(bucket, 0.0) + vol
        total_vol += vol

    sorted_prices = sorted(bins.keys())
    poc = max(sorted_prices, key=lambda p: bins[p])
    poc_idx = sorted_prices.index(poc)
    target = total_vol * 0.70
    acc = bins[poc]
    lo_idx = poc_idx
    hi_idx = poc_idx
    while acc < target and (lo_idx > 0 or hi_idx < len(sorted_prices) - 1):
        up_vol = bins[sorted_prices[hi_idx + 1]] if hi_idx + 1 < len(sorted_prices) else -1.0
        dn_vol = bins[sorted_prices[lo_idx - 1]] if lo_idx > 0 else -1.0
        if up_vol >= dn_vol and hi_idx + 1 < len(sorted_prices):
            hi_idx += 1
            acc += bins[sorted_prices[hi_idx]]
        elif lo_idx > 0:
            lo_idx -= 1
            acc += bins[sorted_prices[lo_idx]]
        else:
            break
    return {
        "poc": round(poc, 2),
        "vah": round(sorted_prices[hi_idx], 2),
        "val": round(sorted_prices[lo_idx], 2),
        "total_vol": round(total_vol, 1),
    }


def analyze_htf_15m_structure(
    bars_15m: list[dict[str, Any]],
    source: str = "gocharting_15m_tab",
    pivot_left: int = 2,
    pivot_right: int = 2,
    range_lookback: int = 20,
    now: datetime.datetime | None = None,
) -> dict[str, Any]:
    """Compute 15m swing highs/lows, market structure (BOS/CHoCH), range, and AMT levels."""
    if not bars_15m or len(bars_15m) < 3:
        return {
            "available": False,
            "source": source,
            "bar_count": len(bars_15m or []),
            "structure": "INSUFFICIENT_DATA",
            "bos_signal": None,
            "swing_highs": [],
            "swing_lows": [],
            "latest_swing_high": None,
            "latest_swing_low": None,
            "range": {"high": None, "low": None, "mid": None, "width_pts": None, "price_pos_pct": None, "zone": None},
            "amt": {"poc": None, "vah": None, "val": None, "poor_high": False, "poor_low": False, "auction_state": None},
        }

    n = len(bars_15m)
    swing_highs: list[dict[str, Any]] = []
    swing_lows: list[dict[str, Any]] = []

    for i in range(pivot_left, n - pivot_right):
        h = float(bars_15m[i]["high"])
        l = float(bars_15m[i]["low"])
        left_h = [float(bars_15m[j]["high"]) for j in range(i - pivot_left, i)]
        right_h = [float(bars_15m[j]["high"]) for j in range(i + 1, i + pivot_right + 1)]
        if h >= max(left_h) and h > max(right_h):
            swing_highs.append({"index": i, "time": bars_15m[i].get("date_str", ""), "price": round(h, 2)})

        left_l = [float(bars_15m[j]["low"]) for j in range(i - pivot_left, i)]
        right_l = [float(bars_15m[j]["low"]) for j in range(i + 1, i + pivot_right + 1)]
        if l <= min(left_l) and l < min(right_l):
            swing_lows.append({"index": i, "time": bars_15m[i].get("date_str", ""), "price": round(l, 2)})

    latest_sh = swing_highs[-1] if swing_highs else None
    prev_sh = swing_highs[-2] if len(swing_highs) >= 2 else None
    latest_sl = swing_lows[-1] if swing_lows else None
    prev_sl = swing_lows[-2] if len(swing_lows) >= 2 else None

    last_bar = bars_15m[-1]
    last_close = float(last_bar["close"])

    # Structure & BOS / CHoCH
    structure = "RANGE_BALANCED"
    if latest_sh and prev_sh and latest_sl and prev_sl:
        hh = latest_sh["price"] > prev_sh["price"]
        hl = latest_sl["price"] > prev_sl["price"]
        lh = latest_sh["price"] < prev_sh["price"]
        ll = latest_sl["price"] < prev_sl["price"]
        if hh and hl:
            structure = "HH_HL_UPTREND"
        elif lh and ll:
            structure = "LH_LL_DOWNTREND"

    bos_signal = None
    if latest_sh and last_close > latest_sh["price"]:
        bos_signal = "CHOCH_UP" if structure == "LH_LL_DOWNTREND" else "BOS_UP"
    elif latest_sl and last_close < latest_sl["price"]:
        bos_signal = "CHOCH_DOWN" if structure == "HH_HL_UPTREND" else "BOS_DOWN"

    # Balance Range (recent 15m window)
    win = bars_15m[-range_lookback:]
    r_high = max(float(b["high"]) for b in win)
    r_low = min(float(b["low"]) for b in win)
    r_mid = round((r_high + r_low) / 2.0, 2)
    r_width = round(r_high - r_low, 2)
    pos_pct = round(((last_close - r_low) / r_width) * 100.0, 1) if r_width > 0 else 50.0
    if pos_pct >= 75.0:
        zone = "UPPER_QUARTILE_PREMIUM"
    elif pos_pct <= 25.0:
        zone = "LOWER_QUARTILE_DISCOUNT"
    else:
        zone = "EQUILIBRIUM"

    # AMT Value Area & Poor High/Low on 15m
    vp = _compute_volume_profile_15m(win, bin_pts=5.0)
    highs = [float(b["high"]) for b in win]
    lows = [float(b["low"]) for b in win]
    max_h = max(highs)
    min_l = min(lows)
    poor_high = sum(1 for x in highs if abs(x - max_h) <= 3.0) >= 2
    poor_low = sum(1 for x in lows if abs(x - min_l) <= 3.0) >= 2

    vah = vp["vah"]
    val = vp["val"]

    # Check if the latest 15m candle is still open/forming; never count an open candle
    # as a completed close for 2-bar AMT acceptance outside VAH/VAL.
    now_ist = (now.astimezone(IST) if (now and now.tzinfo) else (now.replace(tzinfo=IST) if now else datetime.datetime.now(IST)))
    last_bar_forming = False
    last_dstr = str(last_bar.get("date_str") or "")
    if last_dstr:
        try:
            lb_dt = datetime.datetime.fromisoformat(last_dstr)
            if lb_dt.tzinfo is None:
                lb_dt = lb_dt.replace(tzinfo=IST)
            else:
                lb_dt = lb_dt.astimezone(IST)
            elapsed_sec = (now_ist - lb_dt).total_seconds()
            if 0 <= elapsed_sec < 15 * 60:
                last_bar_forming = True
        except Exception:
            last_bar_forming = False

    closed_bars = bars_15m[:-1] if last_bar_forming else bars_15m
    auction_state = "IN_BALANCE"
    if vah is not None and val is not None:
        if last_close > vah:
            two_closed_above = (
                len(closed_bars) >= 2
                and float(closed_bars[-1]["close"]) > vah
                and float(closed_bars[-2]["close"]) > vah
            )
            auction_state = "ACCEPTANCE_ABOVE_VAH" if two_closed_above else "IMBALANCE_UP"
        elif last_close < val:
            two_closed_below = (
                len(closed_bars) >= 2
                and float(closed_bars[-1]["close"]) < val
                and float(closed_bars[-2]["close"]) < val
            )
            auction_state = "ACCEPTANCE_BELOW_VAL" if two_closed_below else "IMBALANCE_DOWN"
        else:
            # Check failed auction at extremes
            if float(last_bar["high"]) > vah and last_close <= vah:
                auction_state = "FAILED_AUCTION_HIGH"
            elif float(last_bar["low"]) < val and last_close >= val:
                auction_state = "FAILED_AUCTION_LOW"

    # Native GoCharting swing lines if present on bars
    gc_swing_levels = []
    for b in win:
        sw = b.get("swing")
        if isinstance(sw, dict) and sw.get("level") is not None:
            gc_swing_levels.append({"time": b.get("date_str", ""), "level": round(float(sw["level"]), 2)})

    return {
        "available": True,
        "source": source,
        "bar_count": n,
        "last_bar": {
            "time": last_bar.get("date_str", ""),
            "open": round(float(last_bar["open"]), 2),
            "high": round(float(last_bar["high"]), 2),
            "low": round(float(last_bar["low"]), 2),
            "close": round(last_close, 2),
            "volume": round(float(last_bar.get("volume") or 0.0), 1),
        },
        "structure": structure,
        "bos_signal": bos_signal,
        "swing_highs": swing_highs[-5:],
        "swing_lows": swing_lows[-5:],
        "latest_swing_high": latest_sh,
        "latest_swing_low": latest_sl,
        "gc_swing_levels": gc_swing_levels[-6:],
        "range": {
            "high": round(r_high, 2),
            "low": round(r_low, 2),
            "mid": r_mid,
            "width_pts": r_width,
            "price_pos_pct": pos_pct,
            "zone": zone,
        },
        "amt": {
            "poc": vp["poc"],
            "vah": vah,
            "val": val,
            "poor_high": poor_high,
            "poor_low": poor_low,
            "poor_high_level": round(max_h, 2) if poor_high else None,
            "poor_low_level": round(min_l, 2) if poor_low else None,
            "auction_state": auction_state,
        },
    }


# ---------------------------------------------------------------------------
# Public Snapshot Fetcher & Tab Manager
# ---------------------------------------------------------------------------

def _resolve_cdp_urls(cdp_urls: list[str] | tuple[str, ...] | None = None) -> list[str]:
    if cdp_urls:
        return list(cdp_urls)
    env_url = os.environ.get("GOCHARTING_CDP_URL", "").strip()
    if env_url:
        return [env_url]
    return list(DEFAULT_CDP_URLS)


def _is_nifty_instrument(combo_key: str | None) -> bool:
    """Ensure a GoCharting chart instrument is Nifty (excluding BankNifty/FinNifty/MidcpNifty)."""
    ck = str(combo_key or "").upper()
    if "NIFTY" not in ck:
        return False
    for other in ("BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50", "NIFTYIT"):
        if other in ck:
            return False
    return True


def _is_gocharting_url(url: str | None) -> bool:
    """Strictly validate that a Chrome tab URL belongs to gocharting.com."""
    if not url:
        return False
    try:
        parsed = urllib.parse.urlparse(str(url))
    except Exception:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    return host == "gocharting.com" or host.endswith(".gocharting.com")


def fetch_gocharting_snapshot(
    cdp_urls: list[str] | tuple[str, ...] | None = None,
    timeout: float = 2.5,
) -> dict[str, Any]:
    """Read live 1m footprint tab and 15m HTF tab from Chrome CDP if available."""
    urls = _resolve_cdp_urls(cdp_urls)
    targets = None
    active_cdp = None
    last_err = None
    for u in urls:
        try:
            targets = _cdp_list_targets(u, timeout=min(timeout, 1.5))
            active_cdp = u
            break
        except Exception as exc:
            last_err = f"{type(exc).__name__}: {exc}"

    if targets is None:
        return {
            "cdp_connected": False,
            "cdp_url": None,
            "error": last_err,
            "footprint": {
                "available": False,
                "authenticated": False,
                "status": "CDP_UNAVAILABLE",
                "source": "none",
                "bars": [],
                "last_bar_delta": None,
            },
            "htf_15m": {
                "available": False,
                "source": "none",
            },
        }

    gc_pages = [
        t for t in targets
        if t.get("type") == "page" and _is_gocharting_url(t.get("url")) and t.get("webSocketDebuggerUrl")
    ]
    if not gc_pages:
        return {
            "cdp_connected": True,
            "cdp_url": active_cdp,
            "error": "NO_GOCHARTING_TAB",
            "footprint": {
                "available": False,
                "authenticated": False,
                "status": "NO_GOCHARTING_TAB",
                "source": "none",
                "bars": [],
                "last_bar_delta": None,
            },
            "htf_15m": {
                "available": False,
                "source": "none",
            },
        }

    tab_1m = None
    tab_15m = None
    for p in gc_pages:
        try:
            data = _cdp_eval(p["webSocketDebuggerUrl"], _EXTRACT_TAB_JS, timeout=timeout)
        except Exception:
            continue
        if not isinstance(data, dict) or not data.get("ok"):
            continue
        if not _is_nifty_instrument(data.get("comboKey")):
            continue
        interval = str(data.get("interval") or "").lower()
        url_str = str(data.get("url") or "")
        if interval == "1m":
            if tab_1m is None or "-QR5t7Dmu" in url_str:
                tab_1m = data
        elif interval == "15m":
            if tab_15m is None:
                tab_15m = data

    # Build footprint section from Tab 1 (1m)
    if tab_1m:
        fp_analysis = analyze_footprint_bars(
            bars=tab_1m.get("bars") or [],
            raw_fp_candles=tab_1m.get("fpCandles") or {},
            price_divisor=float(tab_1m.get("fpPriceDivisor") or 10.0),
            full_cluster_summary=tab_1m.get("fullClusterSummary") or {},
        )
        last_1m = (tab_1m.get("bars") or [None])[-1]
        auth = bool(tab_1m.get("authenticated"))
        if fp_analysis["available"]:
            status = "LIVE_FOOTPRINT"
            source = "gocharting_live_footprint_cdp"
        elif auth:
            status = "AUTHENTICATED_WAITING_FOOTPRINT"
            source = "gocharting_live_ohlcv_cdp"
        else:
            status = "UNAUTHENTICATED_OHLCV_ONLY"
            source = "gocharting_ohlcv_cdp"

        footprint_out = {
            **fp_analysis,
            "authenticated": auth,
            "status": status,
            "source": source,
            "tab_url": tab_1m.get("url"),
            "symbol": tab_1m.get("comboKey"),
            "interval": tab_1m.get("interval"),
            "ltp": tab_1m.get("lastTradedPrice") or (last_1m.get("close") if last_1m else None),
            "vwap": round(float(last_1m["vwap"]), 2) if (last_1m and last_1m.get("vwap") is not None) else None,
            "oi": last_1m.get("open_interest") if last_1m else None,
            "oi_change_1m": last_1m.get("oiChange") if last_1m else None,
            "oi_day_change": last_1m.get("oiDayChange") if last_1m else None,
            "last_1m_bar": last_1m,
            "cb_signals": tab_1m.get("cbSignals") or {},
        }
    else:
        footprint_out = {
            "available": False,
            "authenticated": False,
            "status": "NO_1M_TAB",
            "source": "none",
            "bars": [],
            "last_bar_delta": None,
        }

    # Build 15m HTF structure from Tab 2 (15m)
    if tab_15m and tab_15m.get("bars"):
        htf_out = analyze_htf_15m_structure(tab_15m["bars"], source="gocharting_15m_tab")
        htf_out["tab_url"] = tab_15m.get("url")
        htf_out["authenticated"] = bool(tab_15m.get("authenticated"))
    else:
        htf_out = {"available": False, "source": "none"}

    return {
        "cdp_connected": True,
        "cdp_url": active_cdp,
        "footprint": footprint_out,
        "htf_15m": htf_out,
    }


def ensure_gocharting_tabs(
    cdp_url: str | None = None,
    open_footprint: bool = True,
    open_15m: bool = True,
    wait_sec: float = 6.0,
) -> dict[str, Any]:
    """Ensure the 1m footprint tab and plain 15m NIFTY-I tab are open in Chrome."""
    urls = _resolve_cdp_urls([cdp_url] if cdp_url else None)
    active_cdp = None
    targets = None
    for u in urls:
        try:
            targets = _cdp_list_targets(u, timeout=2.0)
            active_cdp = u
            break
        except Exception:
            continue
    if targets is None or active_cdp is None:
        return {"ok": False, "error": "Chrome CDP not reachable"}

    gc_pages = [t for t in targets if t.get("type") == "page" and _is_gocharting_url(t.get("url"))]
    has_fp = any("-QR5t7Dmu" in str(t.get("url") or "") for t in gc_pages)
    other_gc = [t for t in gc_pages if "-QR5t7Dmu" not in str(t.get("url") or "")]

    opened = []
    if open_footprint and not has_fp:
        _cdp_new_tab(active_cdp, DEFAULT_FOOTPRINT_URL)
        opened.append("footprint_1m")

    tab_15m_id = other_gc[0]["id"] if other_gc else None
    if open_15m and not tab_15m_id:
        created = _cdp_new_tab(active_cdp, DEFAULT_HTF_15M_URL)
        tab_15m_id = created.get("id")
        opened.append("htf_15m")

    if opened:
        time.sleep(wait_sec)

    # Switch the 15m tab to 15m interval via GoCharting's Redux action
    switch_res = None
    if open_15m and tab_15m_id:
        refreshed = _cdp_list_targets(active_cdp, timeout=2.0)
        t15 = next((t for t in refreshed if t.get("id") == tab_15m_id), None)
        if t15 and t15.get("webSocketDebuggerUrl"):
            try:
                switch_res = _cdp_eval(t15["webSocketDebuggerUrl"], _SWITCH_TO_15M_JS, timeout=3.0)
                if isinstance(switch_res, dict) and switch_res.get("changed"):
                    time.sleep(3.0)
            except Exception as exc:
                switch_res = {"ok": False, "error": str(exc)}

    snap = fetch_gocharting_snapshot(cdp_urls=[active_cdp], timeout=3.0)
    return {
        "ok": True,
        "cdp_url": active_cdp,
        "opened": opened,
        "switch_15m": switch_res,
        "footprint_status": snap["footprint"].get("status"),
        "footprint_authenticated": snap["footprint"].get("authenticated"),
        "htf_15m_available": snap["htf_15m"].get("available"),
        "htf_15m_source": snap["htf_15m"].get("source"),
    }


def _cli() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "snapshot"
    if cmd in ("open-tabs", "open-15m"):
        res = ensure_gocharting_tabs(open_footprint=(cmd == "open-tabs"), open_15m=True)
        print(json.dumps(res, indent=2))
    else:
        print(json.dumps(fetch_gocharting_snapshot(), indent=2))


if __name__ == "__main__":
    _cli()
