#!/usr/bin/env python3
"""Automatic Nifty Futures Trade Journal (CSV + self-contained HTML report)."""
import csv
import datetime
import html
import json
import os
import sys

NIFTY_DIR = os.path.dirname(os.path.abspath(__file__))
JOURNAL_CSV = os.path.join(NIFTY_DIR, "trade_journal.csv")
JOURNAL_HTML = os.path.join(NIFTY_DIR, "trade_journal_report.html")

FIELDNAMES = [
    "trade_id",
    "date",
    "entry_time",
    "exit_time",
    "symbol",
    "direction",
    "entry_price",
    "exit_price",
    "stop_loss",
    "t1_price",
    "t1_hit",
    "pnl_pts",
    "r_multiple",
    "lots",
    "lot_size",
    "pnl_inr",
    "option_contract",
    "option_entry_ltp",
    "option_exit_ltp",
    "setup_tag",
    "mistake_tag",
    "engine_version",
    "outcome",
    "notes",
]

CONFIRMED_BACKFILL_TRADES = [
    {
        "trade_id": "2026-12-09-T1",
        "date": "2026-12-09",
        "entry_time": "09:51",
        "exit_time": "11:19",
        "symbol": "NIFTY26DECFUT",
        "direction": "SHORT",
        "entry_price": 26155.2,
        "exit_price": 26082.6,
        "stop_loss": "",
        "t1_price": "",
        "t1_hit": "True",
        "pnl_pts": 72.6,
        "r_multiple": "",
        "lots": 1,
        "lot_size": 65,
        "pnl_inr": 4719,
        "option_contract": "",
        "option_entry_ltp": "",
        "option_exit_ltp": "",
        "setup_tag": "opening_drive_short",
        "mistake_tag": "late_start_951",
        "engine_version": "v1",
        "outcome": "WIN",
        "notes": "Trail stop hit at ~26,080; late 9:51 AM start missed earlier opening drive",
    },
    {
        "trade_id": "2026-12-09-T2",
        "date": "2026-12-09",
        "entry_time": "13:34",
        "exit_time": "14:40",
        "symbol": "NIFTY26DECFUT",
        "direction": "SHORT",
        "entry_price": 26018.0,
        "exit_price": 26075.0,
        "stop_loss": 26075.0,
        "t1_price": "",
        "t1_hit": "False",
        "pnl_pts": -57.0,
        "r_multiple": -1.0,
        "lots": 1,
        "lot_size": 65,
        "pnl_inr": -3705,
        "option_contract": "",
        "option_entry_ltp": "",
        "option_exit_ltp": "",
        "setup_tag": "breakdown_short",
        "mistake_tag": "chased_near_26000_wall",
        "engine_version": "v1",
        "outcome": "LOSS",
        "notes": "Shorted 18 pts above 26,000 support (0.32:1 R:R); led to 25-pt no-chase filter",
    },
    {
        "trade_id": "2026-12-10-T1",
        "date": "2026-12-10",
        "entry_time": "",
        "exit_time": "",
        "symbol": "NIFTY26DECFUT",
        "direction": "SHORT",
        "entry_price": "",
        "exit_price": "",
        "stop_loss": "",
        "t1_price": "",
        "t1_hit": "True",
        "pnl_pts": 43.4,
        "r_multiple": "",
        "lots": 1,
        "lot_size": 65,
        "pnl_inr": 2821,
        "option_contract": "",
        "option_entry_ltp": "",
        "option_exit_ltp": "",
        "setup_tag": "orb_breakdown_short",
        "mistake_tag": "none",
        "engine_version": "v1.5",
        "outcome": "WIN",
        "notes": "First session with 9:15 AM ORB launch and 6 Pro Rules",
    },
    {
        "trade_id": "2026-12-10-T2",
        "date": "2026-12-10",
        "entry_time": "",
        "exit_time": "",
        "symbol": "NIFTY26DECFUT",
        "direction": "SHORT",
        "entry_price": "",
        "exit_price": "",
        "stop_loss": "",
        "t1_price": "",
        "t1_hit": "True",
        "pnl_pts": 92.2,
        "r_multiple": "",
        "lots": 1,
        "lot_size": 65,
        "pnl_inr": 5993,
        "option_contract": "",
        "option_entry_ltp": "",
        "option_exit_ltp": "",
        "setup_tag": "trend_continuation_short",
        "mistake_tag": "none",
        "engine_version": "v1.5",
        "outcome": "WIN",
        "notes": "Captured 52.1% of Dec 10 range (+135.6 pts day net)",
    },
    {
        "trade_id": "2026-12-11-T1",
        "date": "2026-12-11",
        "entry_time": "",
        "exit_time": "",
        "symbol": "NIFTY26DECFUT",
        "direction": "LONG",
        "entry_price": "",
        "exit_price": "",
        "stop_loss": "",
        "t1_price": "",
        "t1_hit": "False",
        "pnl_pts": -18.1,
        "r_multiple": -1.0,
        "lots": 1,
        "lot_size": 65,
        "pnl_inr": -1177,
        "option_contract": "",
        "option_entry_ltp": "",
        "option_exit_ltp": "",
        "setup_tag": "morning_long",
        "mistake_tag": "pre_v2_morning_whipsaw",
        "engine_version": "v1.5",
        "outcome": "LOSS",
        "notes": "Morning whipsaw before v2 VWAP + Top-10 breadth lock went live",
    },
    {
        "trade_id": "2026-12-11-T2",
        "date": "2026-12-11",
        "entry_time": "",
        "exit_time": "",
        "symbol": "NIFTY26DECFUT",
        "direction": "SHORT",
        "entry_price": "",
        "exit_price": "",
        "stop_loss": "",
        "t1_price": "",
        "t1_hit": "False",
        "pnl_pts": -8.0,
        "r_multiple": -0.5,
        "lots": 1,
        "lot_size": 65,
        "pnl_inr": -520,
        "option_contract": "",
        "option_entry_ltp": "",
        "option_exit_ltp": "",
        "setup_tag": "morning_short",
        "mistake_tag": "pre_v2_morning_whipsaw",
        "engine_version": "v1.5",
        "outcome": "LOSS",
        "notes": "Counter-trend morning whipsaw; fixed by breadth >=7/10 VWAP block",
    },
    {
        "trade_id": "2026-12-11-T3",
        "date": "2026-12-11",
        "entry_time": "",
        "exit_time": "",
        "symbol": "NIFTY26DECFUT",
        "direction": "LONG",
        "entry_price": "",
        "exit_price": 25938.0,
        "stop_loss": "",
        "t1_price": "",
        "t1_hit": "True",
        "pnl_pts": 85.0,
        "r_multiple": "",
        "lots": 1,
        "lot_size": 65,
        "pnl_inr": 5525,
        "option_contract": "",
        "option_entry_ltp": "",
        "option_exit_ltp": "",
        "setup_tag": "trend_up_long",
        "mistake_tag": "fixed_t2_cap_on_trend_day",
        "engine_version": "v1.5",
        "outcome": "WIN",
        "notes": "Closed runner at 25,938 while Nifty ran +119 pts further to 26,057.4; led to uncapped 15m runner",
    },
    {
        "trade_id": "2026-12-11-T4",
        "date": "2026-12-11",
        "entry_time": "",
        "exit_time": "",
        "symbol": "NIFTY26DECFUT",
        "direction": "LONG",
        "entry_price": "",
        "exit_price": "",
        "stop_loss": "",
        "t1_price": "",
        "t1_hit": "False",
        "pnl_pts": 1.3,
        "r_multiple": "",
        "lots": 1,
        "lot_size": 65,
        "pnl_inr": 85,
        "option_contract": "",
        "option_entry_ltp": "",
        "option_exit_ltp": "",
        "setup_tag": "v2_pm_pullback_long",
        "mistake_tag": "none",
        "engine_version": "v2",
        "outcome": "WIN",
        "notes": "First afternoon live v2 trade; day net +60.2 pts",
    },
]


def _to_float(val, default=None):
    if val is None or val == "":
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def read_journal(csv_path=JOURNAL_CSV):
    if not os.path.exists(csv_path):
        return []
    with open(csv_path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


_CSV_TEXT_FIELDS = frozenset({
    "trade_id",
    "symbol",
    "option_contract",
    "setup_tag",
    "mistake_tag",
    "engine_version",
    "outcome",
    "notes",
})
_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _sanitize_csv_cell(key, val):
    if val is None:
        return ""
    if key in _CSV_TEXT_FIELDS:
        s = str(val)
        if s and (s[0] in _CSV_FORMULA_PREFIXES or s.lstrip(" ")[0:1] in _CSV_FORMULA_PREFIXES):
            return "'" + s
        return s
    return val


def write_journal(rows, csv_path=JOURNAL_CSV):
    os.makedirs(os.path.dirname(os.path.abspath(csv_path)), exist_ok=True)
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        writer.writeheader()
        for r in rows:
            clean = {k: _sanitize_csv_cell(k, r.get(k, "")) for k in FIELDNAMES}
            writer.writerow(clean)


def ensure_backfilled(csv_path=JOURNAL_CSV, html_path=JOURNAL_HTML):
    existing = read_journal(csv_path)
    existing_ids = {r.get("trade_id") for r in existing}
    changed = False
    for t in CONFIRMED_BACKFILL_TRADES:
        if t["trade_id"] not in existing_ids:
            existing.append({k: str(t.get(k, "")) for k in FIELDNAMES})
            changed = True
    if changed or not os.path.exists(csv_path):
        existing.sort(key=lambda r: (r.get("date", ""), r.get("trade_id", "")))
        write_journal(existing, csv_path)
    if html_path:
        generate_html_report(csv_path, html_path)
    return existing


def append_trade(trade, csv_path=JOURNAL_CSV, html_path=JOURNAL_HTML):
    rows = read_journal(csv_path)
    pnl = _to_float(trade.get("pnl_pts"), 0.0)
    outcome = trade.get("outcome")
    if not outcome:
        outcome = "WIN" if pnl > 0 else ("LOSS" if pnl < 0 else "BE")

    entry_p = _to_float(trade.get("entry_price"))
    stop_p = _to_float(trade.get("stop_loss"))
    r_mult = trade.get("r_multiple", "")
    if (r_mult is None or r_mult == "") and entry_p is not None and stop_p is not None:
        risk = abs(entry_p - stop_p)
        if risk > 0:
            r_mult = round(pnl / risk, 2)

    lots = int(_to_float(trade.get("lots"), 1) or 1)
    lot_size = int(_to_float(trade.get("lot_size"), 65) or 65)
    pnl_inr = trade.get("pnl_inr")
    if pnl_inr is None or pnl_inr == "":
        pnl_inr = int(round(pnl * lots * lot_size))

    row = {k: "" for k in FIELDNAMES}
    row.update({k: ("" if v is None else v) for k, v in trade.items() if k in FIELDNAMES})
    row["pnl_pts"] = round(pnl, 2)
    row["outcome"] = outcome
    row["r_multiple"] = "" if r_mult is None else r_mult
    row["lots"] = lots
    row["lot_size"] = lot_size
    row["pnl_inr"] = pnl_inr
    if not row.get("engine_version"):
        row["engine_version"] = "v3"
    if not row.get("mistake_tag"):
        row["mistake_tag"] = "none"

    tid = row.get("trade_id")
    replaced = False
    for idx, existing in enumerate(rows):
        if tid and existing.get("trade_id") == tid:
            rows[idx] = {k: str(row.get(k, "")) for k in FIELDNAMES}
            replaced = True
            break
    if not replaced:
        rows.append({k: str(row.get(k, "")) for k in FIELDNAMES})

    write_journal(rows, csv_path)
    if html_path:
        generate_html_report(csv_path, html_path)
    return row


def compute_stats(rows):
    pnls = [_to_float(r.get("pnl_pts"), 0.0) for r in rows]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    bes = [p for p in pnls if p == 0]

    net_pts = round(sum(pnls), 2)
    gross_win = round(sum(wins), 2)
    gross_loss = round(sum(losses), 2)
    win_rate = round((len(wins) / len(pnls)) * 100.0, 1) if pnls else 0.0
    profit_factor = round(gross_win / abs(gross_loss), 2) if gross_loss < 0 else (99.9 if gross_win > 0 else 0.0)
    avg_win = round(gross_win / len(wins), 1) if wins else 0.0
    avg_loss = round(gross_loss / len(losses), 1) if losses else 0.0
    payoff_ratio = round(avg_win / abs(avg_loss), 2) if avg_loss < 0 else (99.9 if avg_win > 0 else 0.0)

    cum = 0.0
    peak = 0.0
    max_dd = 0.0
    equity_curve = []
    for r, p in zip(rows, pnls):
        cum = round(cum + p, 2)
        if cum > peak:
            peak = cum
        dd = round(cum - peak, 2)
        if dd < max_dd:
            max_dd = dd
        equity_curve.append({
            "trade_id": r.get("trade_id", ""),
            "date": r.get("date", ""),
            "pnl_pts": round(p, 2),
            "cum_pts": cum,
        })

    by_day = {}
    by_mistake = {}
    by_setup = {}
    for r, p in zip(rows, pnls):
        d = r.get("date", "unknown")
        day_entry = by_day.setdefault(d, {"date": d, "trades": 0, "wins": 0, "losses": 0, "net_pts": 0.0, "versions": set()})
        day_entry["trades"] += 1
        if p > 0:
            day_entry["wins"] += 1
        elif p < 0:
            day_entry["losses"] += 1
        day_entry["net_pts"] = round(day_entry["net_pts"] + p, 2)
        if r.get("engine_version"):
            day_entry["versions"].add(r["engine_version"])

        mtag = (r.get("mistake_tag") or "none").strip()
        if mtag and mtag != "none":
            me = by_mistake.setdefault(mtag, {"tag": mtag, "count": 0, "net_pts": 0.0})
            me["count"] += 1
            me["net_pts"] = round(me["net_pts"] + p, 2)

        stag = (r.get("setup_tag") or "untagged").strip()
        se = by_setup.setdefault(stag, {"tag": stag, "count": 0, "wins": 0, "net_pts": 0.0})
        se["count"] += 1
        if p > 0:
            se["wins"] += 1
        se["net_pts"] = round(se["net_pts"] + p, 2)

    day_list = []
    green_days = 0
    for d in sorted(by_day.keys()):
        item = by_day[d]
        item["versions"] = ", ".join(sorted(item["versions"]))
        if item["net_pts"] > 0:
            green_days += 1
        day_list.append(item)

    return {
        "total_trades": len(pnls),
        "wins": len(wins),
        "losses": len(losses),
        "breakevens": len(bes),
        "win_rate_pct": win_rate,
        "net_pts": net_pts,
        "gross_win_pts": gross_win,
        "gross_loss_pts": gross_loss,
        "profit_factor": profit_factor,
        "avg_win_pts": avg_win,
        "avg_loss_pts": avg_loss,
        "payoff_ratio": payoff_ratio,
        "max_drawdown_pts": max_dd,
        "green_days": green_days,
        "total_days": len(day_list),
        "by_day": day_list,
        "by_mistake": sorted(by_mistake.values(), key=lambda x: x["net_pts"]),
        "by_setup": sorted(by_setup.values(), key=lambda x: x["net_pts"], reverse=True),
        "equity_curve": equity_curve,
    }


def _render_equity_svg(equity_curve):
    w, h = 880, 220
    pad_l, pad_r, pad_t, pad_b = 54, 24, 20, 34
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b
    pts = [(0, "Start", 0.0)] + [(i + 1, p["trade_id"], p["cum_pts"]) for i, p in enumerate(equity_curve)]
    ys = [p[2] for p in pts]
    y_min = min(min(ys), 0.0) - 15.0
    y_max = max(max(ys), 10.0) + 15.0
    y_span = max(y_max - y_min, 1.0)
    n = max(len(pts) - 1, 1)

    def sx(idx):
        return round(pad_l + (idx / n) * plot_w, 1)

    def sy(val):
        return round(pad_t + (1.0 - (val - y_min) / y_span) * plot_h, 1)

    zero_y = sy(0.0)
    coords = [(sx(i), sy(v), lbl, v) for i, lbl, v in pts]
    poly = " ".join(f"{x},{y}" for x, y, _, _ in coords)
    area = f"{coords[0][0]},{zero_y} " + poly + f" {coords[-1][0]},{zero_y}"

    circles = []
    x_labels = []
    for i, (x, y, lbl, v) in enumerate(coords):
        col = "#34d399" if v >= 0 else "#f87171"
        circles.append(
            f'<circle cx="{x}" cy="{y}" r="4.5" fill="{col}" stroke="#0b1120" stroke-width="1.5">'
            f'<title>{html.escape(lbl)}: {v:+.1f} pts</title></circle>'
        )
        if i == 0 or i == len(coords) - 1 or len(coords) <= 12 or i % 2 == 0:
            short_lbl = lbl.replace("2026-", "")
            x_labels.append(
                f'<text x="{x}" y="{h - 10}" fill="#94a3b8" font-size="10" text-anchor="middle">{html.escape(short_lbl)}</text>'
            )

    grid_lines = []
    for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
        val = y_min + frac * y_span
        gy = sy(val)
        grid_lines.append(
            f'<line x1="{pad_l}" y1="{gy}" x2="{w - pad_r}" y2="{gy}" stroke="#1f2937" stroke-width="1" />'
            f'<text x="{pad_l - 8}" y="{gy + 3}" fill="#94a3b8" font-size="10" text-anchor="end">{val:+.0f}</text>'
        )

    return f"""
    <svg viewBox="0 0 {w} {h}" width="100%" height="220" role="img" aria-label="Cumulative Equity Curve">
      <defs>
        <linearGradient id="eqGrad" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="#34d399" stop-opacity="0.32" />
          <stop offset="100%" stop-color="#34d399" stop-opacity="0.02" />
        </linearGradient>
      </defs>
      {''.join(grid_lines)}
      <line x1="{pad_l}" y1="{zero_y}" x2="{w - pad_r}" y2="{zero_y}" stroke="#475569" stroke-dasharray="4 4" stroke-width="1.2" />
      <polygon points="{area}" fill="url(#eqGrad)" />
      <polyline points="{poly}" fill="none" stroke="#34d399" stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round" />
      {''.join(circles)}
      {''.join(x_labels)}
    </svg>
    """


def generate_html_report(csv_path=JOURNAL_CSV, html_path=JOURNAL_HTML):
    rows = read_journal(csv_path)
    stats = compute_stats(rows)
    ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
    now_str = datetime.datetime.now(ist).strftime("%d %b %Y, %I:%M %p IST")

    net_cls = "g" if stats["net_pts"] >= 0 else "r"
    day_rows_html = []
    for d in stats["by_day"]:
        d_cls = "g" if d["net_pts"] >= 0 else "r"
        day_rows_html.append(
            f"<tr>"
            f"<td><strong>{html.escape(d['date'])}</strong></td>"
            f"<td>{html.escape(d['versions'] or '-')}</td>"
            f"<td>{d['trades']} ({d['wins']}W / {d['losses']}L)</td>"
            f"<td class='{d_cls}'>{d['net_pts']:+.1f} pts</td>"
            f"</tr>"
        )

    trade_rows_html = []
    for r in rows:
        pnl = _to_float(r.get("pnl_pts"), 0.0)
        p_cls = "g" if pnl > 0 else ("r" if pnl < 0 else "a")
        side = r.get("direction", "")
        side_tag = "tag-ok" if side == "LONG" else "tag-no"
        entry_s = r.get("entry_price") or "-"
        exit_s = r.get("exit_price") or "-"
        opt_s = r.get("option_contract") or "-"
        if r.get("option_entry_ltp"):
            opt_s += f" (@{r['option_entry_ltp']})"
        m_tag = r.get("mistake_tag") or "none"
        m_html = f'<span class="tag tag-part">{html.escape(m_tag)}</span>' if m_tag != "none" else '<span style="color:#64748b">none</span>'
        trade_rows_html.append(
            f"<tr>"
            f"<td><strong>{html.escape(r.get('trade_id', ''))}</strong><br><span class='muted'>{html.escape(r.get('date', ''))} {html.escape(r.get('entry_time', ''))}</span></td>"
            f"<td><span class='tag {side_tag}'>{html.escape(side)}</span></td>"
            f"<td>{html.escape(str(entry_s))} &rarr; {html.escape(str(exit_s))}</td>"
            f"<td class='{p_cls}'>{pnl:+.1f} pts</td>"
            f"<td>{html.escape(str(r.get('r_multiple') or '-'))}</td>"
            f"<td>{html.escape(opt_s)}</td>"
            f"<td>{html.escape(r.get('setup_tag') or '-')}</td>"
            f"<td>{m_html}</td>"
            f"<td>{html.escape(r.get('engine_version') or '-')}</td>"
            f"</tr>"
        )

    mistake_items = []
    for m in stats["by_mistake"]:
        mc = "r" if m["net_pts"] < 0 else "a"
        mistake_items.append(
            f"<div class='item'><div class='t'>{html.escape(m['tag'])} "
            f"<span class='{mc}'>{m['net_pts']:+.1f} pts</span></div>"
            f"<p>{m['count']} trade(s) tagged</p></div>"
        )
    if not mistake_items:
        mistake_items.append("<div class='item'><div class='t g'>Clean execution</div><p>No mistakes logged.</p></div>")

    setup_items = []
    for s in stats["by_setup"]:
        sc = "g" if s["net_pts"] >= 0 else "r"
        setup_items.append(
            f"<div class='item'><div class='t'>{html.escape(s['tag'])} "
            f"<span class='{sc}'>{s['net_pts']:+.1f} pts</span></div>"
            f"<p>{s['count']} trade(s), {s['wins']} win(s)</p></div>"
        )

    svg_html = _render_equity_svg(stats["equity_curve"])
    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Nifty 3-Min Engine — Auto Trade Journal</title>
<style>
  :root {{
    --bg: #0b1120; --panel: #111827; --border: #1f2937;
    --text: #f8fafc; --muted: #94a3b8; --green: #34d399;
    --red: #f87171; --amber: #fbbf24; --blue: #38bdf8;
  }}
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{ background: var(--bg); color: var(--text); font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; padding: 24px; line-height: 1.45; }}
  .wrap {{ max-width: 1040px; margin: 0 auto; }}
  .banner {{ background: linear-gradient(135deg, #065f46, #0f172a); border: 1px solid #34d399; border-radius: 14px; padding: 20px 24px; margin-bottom: 18px; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 14px; }}
  .banner h1 {{ font-size: 21px; letter-spacing: 0.2px; }}
  .banner p {{ color: #cbd5e1; font-size: 13px; margin-top: 4px; }}
  .pill {{ background: #0b1120; border: 1px solid #34d399; border-radius: 10px; padding: 10px 16px; text-align: center; }}
  .pill .big {{ font-size: 22px; font-weight: 800; }}
  .pill .sub {{ font-size: 11px; color: #a7f3d0; font-weight: 600; }}
  .grid4 {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin-bottom: 18px; }}
  .kpi {{ background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 14px; }}
  .kpi .lbl {{ font-size: 11px; color: var(--muted); font-weight: 700; text-transform: uppercase; }}
  .kpi .val {{ font-size: 22px; font-weight: 800; margin-top: 4px; }}
  .kpi .note {{ font-size: 12px; color: var(--muted); margin-top: 3px; }}
  .card {{ background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 18px; margin-bottom: 16px; overflow-x: auto; }}
  .card h2 {{ font-size: 14px; text-transform: uppercase; letter-spacing: 0.6px; color: var(--blue); margin-bottom: 12px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 12.5px; }}
  th, td {{ text-align: left; padding: 8px 9px; border-bottom: 1px solid var(--border); vertical-align: top; }}
  th {{ color: var(--muted); font-size: 11px; text-transform: uppercase; font-weight: 700; }}
  .muted {{ color: var(--muted); font-size: 11px; }}
  .g {{ color: var(--green); font-weight: 700; }}
  .r {{ color: var(--red); font-weight: 700; }}
  .a {{ color: var(--amber); font-weight: 700; }}
  .b {{ color: var(--blue); font-weight: 700; }}
  .tag {{ display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 10.5px; font-weight: 700; }}
  .tag-ok {{ background: rgba(52,211,153,0.14); color: var(--green); border: 1px solid rgba(52,211,153,0.4); }}
  .tag-part {{ background: rgba(251,191,36,0.14); color: var(--amber); border: 1px solid rgba(251,191,36,0.4); }}
  .tag-no {{ background: rgba(248,113,113,0.14); color: var(--red); border: 1px solid rgba(248,113,113,0.4); }}
  .two {{ display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }}
  .item {{ background: #0f172a; border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px; margin-bottom: 8px; }}
  .item .t {{ font-weight: 700; font-size: 13px; display: flex; justify-content: space-between; }}
  .item p {{ font-size: 12px; color: #cbd5e1; margin-top: 3px; }}
  .foot {{ font-size: 12px; color: var(--muted); text-align: center; margin-top: 8px; }}
  @media (max-width: 760px) {{ .grid4, .two {{ grid-template-columns: 1fr; }} }}
</style>
</head>
<body>
<div class="wrap">
  <div class="banner">
    <div>
      <h1>NIFTY 3-MIN ENGINE — TRADE JOURNAL</h1>
      <p>Auto-generated from <code>trade_journal.csv</code> &bull; Updated {html.escape(now_str)}</p>
    </div>
    <div class="pill">
      <div class="big {net_cls}">{stats['net_pts']:+.1f} PTS</div>
      <div class="sub">{stats['green_days']} / {stats['total_days']} GREEN DAYS</div>
    </div>
  </div>

  <div class="grid4">
    <div class="kpi">
      <div class="lbl">Win Rate</div>
      <div class="val g">{stats['win_rate_pct']:.1f}%</div>
      <div class="note">{stats['wins']}W / {stats['losses']}L ({stats['total_trades']} trades)</div>
    </div>
    <div class="kpi">
      <div class="lbl">Profit Factor</div>
      <div class="val g">{stats['profit_factor']:.2f}</div>
      <div class="note">{stats['gross_win_pts']:+.1f} gross vs {stats['gross_loss_pts']:.1f} loss</div>
    </div>
    <div class="kpi">
      <div class="lbl">Avg Win / Avg Loss</div>
      <div class="val b">{stats['avg_win_pts']:+.1f} / {stats['avg_loss_pts']:.1f}</div>
      <div class="note">{stats['payoff_ratio']:.2f}x payoff ratio</div>
    </div>
    <div class="kpi">
      <div class="lbl">Max Drawdown</div>
      <div class="val a">{stats['max_drawdown_pts']:.1f} pts</div>
      <div class="note">Peak-to-trough closed equity</div>
    </div>
  </div>

  <div class="card">
    <h2>1. Cumulative Equity Curve (Points)</h2>
    {svg_html}
  </div>

  <div class="card">
    <h2>2. Day-by-Day Summary</h2>
    <table>
      <thead><tr><th>Date</th><th>Engine</th><th>Trades</th><th>Net Points</th></tr></thead>
      <tbody>{''.join(day_rows_html)}</tbody>
    </table>
  </div>

  <div class="card">
    <h2>3. Complete Trade Log</h2>
    <table>
      <thead>
        <tr>
          <th>Trade</th><th>Side</th><th>Entry &rarr; Exit</th><th>Net Pts</th><th>R</th>
          <th>Groww Option</th><th>Setup</th><th>Mistake Tag</th><th>Ver</th>
        </tr>
      </thead>
      <tbody>{''.join(trade_rows_html)}</tbody>
    </table>
  </div>

  <div class="two">
    <div class="card">
      <h2>4. Mistake Attribution</h2>
      {''.join(mistake_items)}
    </div>
    <div class="card">
      <h2>5. Setup Attribution</h2>
      {''.join(setup_items)}
    </div>
  </div>

  <div class="foot">CONFIRMED trade journal generated automatically by <code>files/nifty/journal.py</code>. Read-only analytics; no broker orders placed.</div>
</div>
</body>
</html>
"""
    os.makedirs(os.path.dirname(os.path.abspath(html_path)), exist_ok=True)
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(page)
    return stats


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "backfill"
    if cmd == "backfill":
        ensure_backfilled()
        stats = compute_stats(read_journal())
        print(json.dumps({"status": "OK", "csv": JOURNAL_CSV, "html": JOURNAL_HTML, "stats": stats}, indent=2))
    elif cmd == "report":
        stats = generate_html_report()
        print(json.dumps({"status": "OK", "html": JOURNAL_HTML, "stats": stats}, indent=2))
    elif cmd == "stats":
        print(json.dumps(compute_stats(read_journal()), indent=2))
    else:
        print("Usage: journal.py [backfill|report|stats]", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
