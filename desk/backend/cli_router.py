"""Unmodified local CLI failover router: claude -> codex -> gemini with resetsAt auto-recovery."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable

from desk.backend.db import DeskDB
from desk.mcp_servers.stdio_server import write_mcp_config_file

VALID_CLIS = ("claude", "codex", "gemini")


def _windows_extra_cli_dirs(env: dict[str, str] | None = None) -> list[str]:
    """Return common Windows user install directories for claude/codex/gemini CLIs."""
    e = env if env is not None else os.environ
    dirs: list[str] = []
    appdata = e.get("APPDATA")
    userprofile = e.get("USERPROFILE")
    localappdata = e.get("LOCALAPPDATA")
    if appdata:
        dirs.append(os.path.join(appdata, "npm"))
    if userprofile:
        dirs.append(os.path.join(userprofile, ".local", "bin"))
        dirs.append(os.path.join(userprofile, ".claude", "local"))
        dirs.append(os.path.join(userprofile, ".claude", "local", "node_modules", ".bin"))
    if localappdata:
        dirs.append(os.path.join(localappdata, "Programs", "claude"))
    return dirs


def resolve_cli_binary(
    provider: str,
    *,
    is_windows: bool | None = None,
    env: dict[str, str] | None = None,
    which_fn: Callable[..., str | None] | None = None,
    isfile_fn: Callable[[str], bool] | None = None,
) -> str | None:
    """Resolve local CLI executable across PATH and common Windows install directories."""
    win = (sys.platform == "win32") if is_windows is None else bool(is_windows)
    e = env if env is not None else os.environ
    _which = which_fn or shutil.which
    _isfile = isfile_fn or os.path.isfile

    if not win:
        return _which(provider, path=e.get("PATH"))

    extra_dirs = _windows_extra_cli_dirs(e)
    base_path = e.get("PATH") or ""
    sep = ";"
    search_parts = [p for p in base_path.split(sep) if p]
    for d in extra_dirs:
        if d not in search_parts:
            search_parts.append(d)
    search_path = sep.join(search_parts)

    candidates = (f"{provider}.exe", f"{provider}.cmd", f"{provider}.bat", provider)
    for cand in candidates:
        found = _which(cand, path=search_path)
        if found:
            return found

    for d in extra_dirs:
        for ext in (".exe", ".cmd", ".bat"):
            full = os.path.join(d, f"{provider}{ext}")
            if _isfile(full):
                return full
    return None

PROVIDER_STATES = {
    "claude": "CLAUDE_PRIMARY",
    "codex": "CODEX_FALLBACK",
    "gemini": "GEMINI_OVERFLOW",
}

RECENT_TURNS_WINDOW = 20
MAX_COMPACT_TICK_HISTORY = 130

NIFTY_TICK_OUTPUT_SCHEMA_INSTRUCTIONS = """Respond with ONLY a single valid JSON object (no surrounding prose) using this exact schema:
{
  "action_call": "Message 1 ONLY: single action call (DO LONG | DO SHORT | DO HOLD | SCALE OUT | MOVE STOP TO BE | DO EXIT | DO WAIT) with Entry/SL/T1/R:R + exact Groww 1-strike ITM CE/PE contract, live LTP, and lot cost.",
  "order_flow_read": "Message 2 ONLY: concise supporting tape & order-flow read (VWAP, OI walls, breadth, v4 edge context).",
  "setup_changed": true,
  "setup_signature": "ACTION|BIAS|CONTRACT",
  "tools_used": ["mcp:groww_raw_tick", "mcp:option_chain_oi"],
  "active_trade": null,
  "card": {
    "data_source_type": "snapshot_proxy",
    "setup": "SETUP CHANGED: <short label>",
    "action": "DO LONG | DO SHORT | DO HOLD | SCALE OUT | MOVE STOP TO BE | DO EXIT | DO WAIT",
    "groww_option": "Exact Groww 1-strike ITM CE/PE contract @ Rs <ltp> (Lot Rs <cost>)",
    "absorption": "<snapshot_proxy: 3m wall OI / VWAP defense read, not L2 tick prints>",
    "exhaustion": "<snapshot_proxy: 3m stall / OI unwind read>",
    "delta_flip": "<snapshot_proxy: Top-10 breadth / 3m book ratio shift, not tick CVD>",
    "trapped_traders": "<snapshot_proxy: trapped side from VWAP + OI walls>",
    "flow": "<snapshot_proxy: option wall OI build/unwind + 3m futures OI/vol delta>",
    "day_bias": "<TREND_UP | TREND_DOWN | RANGE | REVERSAL>",
    "plan": "<entry, SL, T1 50% scale, BE/15m trail plan>",
    "context": "<VWAP/SD, ORB, prior levels, v4 edge context>",
    "direction": "LONG | SHORT | FLAT"
  }
}
Rules:
- Set "card": null whenever "setup_changed" is false.
- Groww 3m REST order-flow fields (totalBuyQty/totalSellQty, book_sell_buy_ratio, fut_volume, fut_oi_3m) are snapshot_proxy only (NOT L2 tick depth, CVD, or footprint); never hallucinate tick-level L2 prints.
- When a trade is open (DO LONG / DO SHORT / DO HOLD / SCALE OUT / MOVE STOP TO BE), set "active_trade" to {"side": "LONG|SHORT", "entry": <num>, "sl": <num>, "t1": <num>, "t1_hit": <bool>, "trail_stop": <num|null>, "option_contract": "<str>"}; set "active_trade": null when flat or on DO EXIT.
- Never omit "action_call", "order_flow_read", "setup_changed", "card", or "tools_used"."""

CHAT_OUTPUT_SCHEMA_INSTRUCTIONS = """Respond with ONLY a single valid JSON object:
{
  "text": "Short, warm plain-English answer (ASD/aviation style: clear verdict first, zero fluff).",
  "tools_used": ["bot:nifty_bot", "mcp:journal_sql"]
}"""

_HHMM_RE = re.compile(r"\b(\d{2}:\d{2})(?::\d{2})?\b")
_ACTION_PREFIX_RE = re.compile(
    r"^\s*(DO\s+LONG|DO\s+SHORT|DO\s+HOLD|SCALE\s+OUT|MOVE\s+STOP\s+TO\s+BE|DO\s+EXIT|DO\s+WAIT)\b",
    re.IGNORECASE,
)


def _parse_iso_epoch(iso_str: str | None) -> float | None:
    if not iso_str or not isinstance(iso_str, str):
        return None
    try:
        cleaned = iso_str.strip()
        if cleaned.endswith("Z"):
            cleaned = cleaned[:-1] + "+00:00"
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return None


def _extract_hhmm(ts_ist: str | None) -> str:
    if not ts_ist or not isinstance(ts_ist, str):
        return ""
    m = _HHMM_RE.search(ts_ist)
    return m.group(1) if m else ""


def _num(val: Any) -> float | None:
    if val is None:
        return None
    try:
        f = float(val)
        return f if f > 0 else None
    except Exception:
        return None


def infer_active_trade_from_messages(messages: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Reconstruct latest open trade summary from chronological action_call messages."""
    active: dict[str, Any] | None = None
    for msg in messages or []:
        if msg.get("role") != "assistant":
            continue
        kind = msg.get("msg_kind") or ""
        if kind and kind != "action_call":
            continue
        text = str(msg.get("content_md") or msg.get("content") or "").strip()
        m = _ACTION_PREFIX_RE.match(text)
        if not m:
            continue
        action = re.sub(r"\s+", " ", m.group(1).upper())
        if action == "DO EXIT":
            active = None
        elif action in ("DO LONG", "DO SHORT"):
            side = "LONG" if "LONG" in action else "SHORT"
            active = {
                "side": side,
                "status": action,
                "last_action_call": text,
                "entry_action_call": text,
                "t1_hit": False,
            }
        elif action in ("DO HOLD", "SCALE OUT", "MOVE STOP TO BE"):
            if active is None:
                active = {
                    "side": "UNKNOWN",
                    "status": action,
                    "last_action_call": text,
                    "entry_action_call": text,
                    "t1_hit": action in ("SCALE OUT", "MOVE STOP TO BE"),
                }
            else:
                active = dict(active)
                active["status"] = action
                active["last_action_call"] = text
                if action in ("SCALE OUT", "MOVE STOP TO BE"):
                    active["t1_hit"] = True
    return active


def build_intraday_session_memory(
    *,
    tick_snapshots: list[dict[str, Any]],
    messages: list[dict[str, Any]] | None = None,
    daily_pnl_pts: float = 0.0,
    trades_today: int = 0,
    active_trade: dict[str, Any] | None = None,
    max_compact_ticks: int = MAX_COMPACT_TICK_HISTORY,
) -> dict[str, Any]:
    """Build full-day rolling intraday session context (pure factual memory, zero trade rules)."""
    orb_high: float | None = None
    orb_low: float | None = None
    session_open: float | None = None
    session_high: float | None = None
    session_low: float | None = None
    compact_lines: list[str] = []

    for snap in tick_snapshots or []:
        ts = str(snap.get("ts_ist") or "")
        hhmm = _extract_hhmm(ts)
        ltp = _num(snap.get("fut_ltp"))
        hi = _num(snap.get("fut_high")) or ltp
        lo = _num(snap.get("fut_low")) or ltp

        if session_open is None and ltp is not None:
            session_open = round(ltp, 2)
        if hi is not None:
            session_high = round(hi if session_high is None else max(session_high, hi), 2)
        if lo is not None:
            session_low = round(lo if session_low is None else min(session_low, lo), 2)

        if "09:15" <= hhmm <= "09:30":
            if hi is not None:
                orb_high = round(hi if orb_high is None else max(orb_high, hi), 2)
            if lo is not None:
                orb_low = round(lo if orb_low is None else min(orb_low, lo), 2)

        vwap = snap.get("vwap")
        pcr = snap.get("atm_pcr")
        cw = snap.get("call_wall")
        pw = snap.get("put_wall")
        breadth = snap.get("top10_breadth") or {}
        b_green = breadth.get("green")
        b_total = breadth.get("total", 10)
        b_str = f"{b_green}/{b_total}" if b_green is not None else "n/a"
        oi_3m = snap.get("fut_oi_3m")
        oi_str = f" OI3m={oi_3m:+.0f}" if isinstance(oi_3m, (int, float)) else ""
        compact_lines.append(
            f"{hhmm or ts} | LTP={ltp} VWAP={vwap} PCR={pcr} CW={cw} PW={pw} B={b_str}{oi_str}"
        )

    effective_trade = active_trade if active_trade is not None else infer_active_trade_from_messages(messages or [])
    pnl_val = round(float(daily_pnl_pts), 2)
    trades_val = int(trades_today)

    return {
        "ticks_today": len(tick_snapshots or []),
        "session_open": session_open,
        "orb_915_930": {"high": orb_high, "low": orb_low},
        "session_range": {"high": session_high, "low": session_low},
        "daily_pnl_pts": pnl_val,
        "trades_today": trades_val,
        "daily_loss_lock_active": pnl_val <= -60.0,
        "max_trades_lock_active": trades_val >= 4,
        "active_trade": effective_trade,
        "compact_tick_history": compact_lines[-max_compact_ticks:],
    }


def _format_session_memory(session_memory: dict[str, Any] | str | None) -> str:
    if not session_memory:
        return "(no intraday session memory yet)"
    if isinstance(session_memory, str):
        return session_memory.strip() or "(no intraday session memory yet)"

    orb = session_memory.get("orb_915_930") or {}
    srange = session_memory.get("session_range") or {}
    trade = session_memory.get("active_trade")
    ticks = session_memory.get("compact_tick_history") or []
    pnl_val = session_memory.get("daily_pnl_pts", 0.0)
    trades_val = session_memory.get("trades_today", 0)
    loss_lock = "ACTIVE (-60 pt breach)" if session_memory.get("daily_loss_lock_active") else "OFF"
    trades_lock = "ACTIVE (4/4 limit)" if session_memory.get("max_trades_lock_active") else "OFF"
    lines = [
        f"Ticks today: {session_memory.get('ticks_today', 0)} | Session Open: {session_memory.get('session_open')}",
        f"ORB (09:15-09:30 IST): High={orb.get('high')} / Low={orb.get('low')}",
        f"Session High/Low: High={srange.get('high')} / Low={srange.get('low')}",
        f"Day P&L (pts): {pnl_val} | Trades today: {trades_val}/4 | Loss Lock: {loss_lock} | Max-Trades Lock: {trades_lock}",
        f"Active Trade State: {json.dumps(trade, default=str) if trade else 'FLAT (no open trade)'}",
    ]
    if ticks:
        lines.append("Compact Intraday Tick History (chronological):")
        lines.extend(f"  {ln}" for ln in ticks)
    return "\n".join(lines)


def _build_handoff_prompt(
    *,
    playbook_md: str,
    recent_turns: list[dict[str, Any]],
    user_prompt: str,
    session_memory: dict[str, Any] | str | None = None,
    response_schema: str | None = None,
) -> str:
    turns_lines: list[str] = []
    for turn in (recent_turns or [])[-RECENT_TURNS_WINDOW:]:
        role = turn.get("role", "assistant")
        kind = turn.get("msg_kind")
        prefix = f"{role}:{kind}" if kind else str(role)
        content = turn.get("content_md") or turn.get("content") or ""
        turns_lines.append(f"[{prefix}] {content}")
    turns_block = "\n".join(turns_lines) if turns_lines else "(no prior turns)"

    sections = [
        "=== PLAYBOOK (Editable Markdown) ===\n" + playbook_md.strip(),
    ]
    if session_memory is not None:
        sections.append(
            "=== FULL-DAY INTRADAY SESSION MEMORY ===\n" + _format_session_memory(session_memory)
        )
    sections.append(
        f"=== ROLLING SESSION MEMORY (Last {RECENT_TURNS_WINDOW} Turns) ===\n{turns_block}"
    )
    if response_schema == "nifty_tick":
        sections.append("=== REQUIRED JSON OUTPUT SCHEMA ===\n" + NIFTY_TICK_OUTPUT_SCHEMA_INSTRUCTIONS)
    elif response_schema == "chat":
        sections.append("=== REQUIRED JSON OUTPUT SCHEMA ===\n" + CHAT_OUTPUT_SCHEMA_INSTRUCTIONS)
    sections.append("=== CURRENT INPUT / RAW TICK ===\n" + user_prompt)
    return "\n\n".join(sections) + "\n"


def _try_parse_json_object(text: str) -> dict[str, Any] | None:
    stripped = (text or "").strip()
    if not stripped:
        return None
    try:
        obj = json.loads(stripped)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    # Handle fenced JSON blocks if a CLI wraps output in markdown fences
    if "```" in stripped:
        for chunk in stripped.split("```"):
            candidate = chunk.strip()
            if candidate.startswith("json"):
                candidate = candidate[4:].strip()
            try:
                obj = json.loads(candidate)
                if isinstance(obj, dict):
                    return obj
            except Exception:
                continue
    # Handle leading/trailing prose around an embedded JSON object
    brace_idx = stripped.find("{")
    if brace_idx != -1:
        decoder = json.JSONDecoder()
        try:
            obj, _end = decoder.raw_decode(stripped, brace_idx)
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return None


def _parse_claude_output(stdout: str) -> dict[str, Any]:
    """Parse Claude stream-json NDJSON (or plain JSON fallback) for session_id, rate_limit_event, result."""
    session_id: str | None = None
    rate_limited = False
    resets_at: str | None = None
    result_text: str | None = None

    lines = [ln.strip() for ln in (stdout or "").splitlines() if ln.strip()]
    if not lines:
        return {
            "session_id": None,
            "rate_limited": False,
            "resets_at": None,
            "result_text": "",
        }

    # Check if the whole stdout is a single non-envelope JSON payload (e.g. direct JSON reply)
    if len(lines) == 1:
        single = _try_parse_json_object(lines[0])
        if single is not None and single.get("type") not in ("system", "rate_limit_event", "result", "assistant"):
            return {
                "session_id": None,
                "rate_limited": False,
                "resets_at": None,
                "result_text": lines[0],
            }

    for ln in lines:
        evt = _try_parse_json_object(ln)
        if not evt:
            continue
        etype = evt.get("type")
        if etype == "system" and evt.get("session_id"):
            session_id = str(evt["session_id"])
        elif etype == "rate_limit_event":
            if str(evt.get("status", "")).lower() == "rejected":
                rate_limited = True
                if evt.get("resetsAt"):
                    resets_at = str(evt["resetsAt"])
        elif etype == "result":
            res_val = evt.get("result")
            if isinstance(res_val, str):
                result_text = res_val
            elif res_val is not None:
                result_text = json.dumps(res_val)

    if result_text is None:
        result_text = stdout.strip()

    return {
        "session_id": session_id,
        "rate_limited": rate_limited,
        "resets_at": resets_at,
        "result_text": result_text,
    }


def _is_event_type(obj: dict[str, Any], event_types: set[str]) -> bool:
    etype = obj.get("type")
    return isinstance(etype, str) and etype in event_types


def _parse_codex_or_gemini_output(stdout: str) -> str:
    """Extract final text/JSON from Codex --json NDJSON or Gemini -p output."""
    stripped = (stdout or "").strip()
    if not stripped:
        return ""
    lines = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
    metadata_types = {"turn.completed", "turn.started", "thread.started", "item.started"}
    codex_event_types = metadata_types | {"item.completed"}

    # Check single-JSON output first (strict json.loads so multi-line NDJSON isn't truncated to line 1)
    try:
        whole = json.loads(stripped)
        if isinstance(whole, dict) and not _is_event_type(whole, codex_event_types):
            if "result" in whole and isinstance(whole["result"], str):
                return whole["result"]
            return stripped
    except Exception:
        pass

    # If multi-line NDJSON contains Codex stream events, extract the final agent_message event
    is_codex_ndjson = False
    if len(lines) > 1:
        for ln in lines:
            try:
                probe = json.loads(ln)
            except Exception:
                continue
            if isinstance(probe, dict) and _is_event_type(probe, codex_event_types):
                is_codex_ndjson = True
                break

    if not is_codex_ndjson:
        direct = _try_parse_json_object(stripped)
        if direct is not None and not _is_event_type(direct, codex_event_types):
            if "result" in direct and isinstance(direct["result"], str):
                return direct["result"]
            return stripped

    # NDJSON fallback: prefer Codex item.completed agent_message events and skip pure metadata events
    for ln in reversed(lines):
        obj = _try_parse_json_object(ln)
        if obj is None:
            continue
        if _is_event_type(obj, metadata_types):
            continue
        if obj.get("type") == "item.completed" and isinstance(obj.get("item"), dict):
            item = obj["item"]
            if item.get("type") == "agent_message":
                for key in ("text", "content"):
                    if isinstance(item.get(key), str) and item[key].strip():
                        return item[key]
        for key in ("result", "text", "message", "output"):
            if isinstance(obj.get(key), str) and obj[key].strip():
                return obj[key]
        return ln
    return stripped


def _default_subprocess_runner(
    cmd: list[str],
    *,
    input: str | None = None,
    text: bool = True,
    capture_output: bool = True,
    timeout: int | float | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run CLI subprocess with Windows process-tree cleanup on timeout so failover never stalls."""
    stdout_pipe = subprocess.PIPE if capture_output else None
    stderr_pipe = subprocess.PIPE if capture_output else None
    popen_kwargs: dict[str, Any] = {
        "stdin": subprocess.PIPE if input is not None else None,
        "stdout": stdout_pipe,
        "stderr": stderr_pipe,
        "text": text,
    }
    if text:
        popen_kwargs["encoding"] = "utf-8"
        popen_kwargs["errors"] = "replace"
    proc = subprocess.Popen(cmd, **popen_kwargs)
    try:
        out, err = proc.communicate(input=input, timeout=timeout)
    except BaseException:
        if sys.platform == "win32":
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                )
            except Exception:
                pass
        try:
            proc.kill()
        except Exception:
            pass
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass
        try:
            proc.wait(timeout=2)
        except Exception:
            pass
        raise
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


class CLIFailoverRouter:
    """Routes AI turns across unmodified local CLIs: claude -> codex -> gemini with resetsAt recovery."""

    def __init__(
        self,
        *,
        db: DeskDB,
        runner: Callable[..., Any] | None = None,
        timeout_sec: int = 45,
        clock_fn: Callable[[], float] | None = None,
        mcp_config_path: str | None = None,
        demo: bool = False,
        resolve_binaries: bool | None = None,
        is_windows: bool | None = None,
    ) -> None:
        self.db = db
        self.runner = runner or _default_subprocess_runner
        self._resolve_binaries = (runner is None) if resolve_binaries is None else bool(resolve_binaries)
        self._is_windows = (sys.platform == "win32") if is_windows is None else bool(is_windows)
        self.timeout_sec = timeout_sec
        self.clock_fn = clock_fn or time.time
        if mcp_config_path:
            self.mcp_config_path: str | None = mcp_config_path
        elif getattr(db, "db_path", None) and db.db_path != ":memory:":
            default_cfg = os.path.join(
                os.path.dirname(os.path.abspath(db.db_path)),
                "mcp_servers.json",
            )
            self.mcp_config_path = write_mcp_config_file(
                default_cfg,
                db_path=db.db_path,
                demo=demo,
            )
        else:
            self.mcp_config_path = None

        self._lock = threading.RLock()
        self._cooldown_until: dict[str, float] = {}
        self._cooldown_iso: dict[str, str | None] = {}
        self._last_provider: str = "claude"
        self._last_state: str = "CLAUDE_PRIMARY"
        self._last_failover_notice: str | None = None

    @staticmethod
    def _chain_for(preferred_cli: str) -> list[str]:
        pref = (preferred_cli or "claude").strip().lower()
        if pref not in VALID_CLIS:
            pref = "claude"
        chain = [pref]
        for candidate in VALID_CLIS:
            if candidate not in chain:
                chain.append(candidate)
        return chain

    def _build_command(
        self,
        provider: str,
        *,
        session_id: str | None,
        prompt: str,
    ) -> list[str]:
        exe = provider
        if self._resolve_binaries:
            resolved = resolve_cli_binary(provider, is_windows=self._is_windows)
            if resolved:
                exe = resolved

        if provider == "claude":
            cmd = [exe, "-p", "--verbose", "--output-format", "stream-json"]
            if session_id:
                cmd.extend(["--resume", session_id])
            if self.mcp_config_path:
                cmd.extend(["--strict-mcp-config", "--mcp-config", self.mcp_config_path])
        elif provider == "codex":
            # Read prompt from stdin (`-`) and skip git-repo trust check so Windows launches cleanly
            cmd = [exe, "exec", "--skip-git-repo-check", "--json", "-"]
        elif provider == "gemini":
            # Pass prompt via stdin (`input=handoff_prompt`) to avoid Windows 8,191-char CLI arg overflow
            cmd = [exe, "-p", ""]
        else:
            raise ValueError(f"Unsupported CLI provider: {provider}")

        if self._is_windows and exe.lower().endswith((".cmd", ".bat")):
            # Leading unquoted `call` prevents cmd.exe /c from stripping quotes on spaced paths + quoted args
            return ["cmd.exe", "/d", "/c", "call", *cmd]
        return cmd

    def get_health_snapshot(self) -> dict[str, Any]:
        now = self.clock_fn()
        with self._lock:
            providers = {}
            for name in VALID_CLIS:
                until = self._cooldown_until.get(name)
                cooling = bool(until is not None and now < until)
                providers[name] = {
                    "status": "cooldown_429" if cooling else "ready",
                    "resets_at": self._cooldown_iso.get(name) if cooling else None,
                }
            return {
                "active_provider": self._last_provider,
                "state": self._last_state,
                "failover_notice": self._last_failover_notice,
                "mcp_config_path": self.mcp_config_path,
                "providers": providers,
                "quota_events": self.db.list_quota_events(limit=15),
            }

    def run_turn(
        self,
        *,
        bot_id: str,
        playbook_md: str,
        recent_turns: list[dict[str, Any]],
        user_prompt: str,
        preferred_cli: str = "claude",
        session_memory: dict[str, Any] | str | None = None,
        response_schema: str | None = None,
    ) -> dict[str, Any]:
        chain = self._chain_for(preferred_cli)
        effective_memory = session_memory
        if effective_memory is None and bot_id == "nifty":
            ticks = self.db.list_today_tick_snapshots()
            stats = self.db.get_today_trade_stats()
            if ticks or stats["trade_count"] > 0 or stats["net_pts"] != 0.0:
                effective_memory = build_intraday_session_memory(
                    tick_snapshots=ticks,
                    messages=recent_turns,
                    daily_pnl_pts=stats["net_pts"],
                    trades_today=stats["trade_count"],
                )

        handoff_prompt = _build_handoff_prompt(
            playbook_md=playbook_md,
            recent_turns=recent_turns,
            user_prompt=user_prompt,
            session_memory=effective_memory,
            response_schema=response_schema,
        )
        now = self.clock_fn()
        bot = self.db.get_bot(bot_id)
        stored_session_id = bot.get("cli_session_id") if bot else None

        failover_reasons: list[str] = []
        last_resets_at: str | None = None

        for provider in chain:
            with self._lock:
                cooldown_until = self._cooldown_until.get(provider)
                cooldown_iso = self._cooldown_iso.get(provider)

            # Stay on fallback before resets_at without hammering rate-limited provider
            if cooldown_until is not None and now < cooldown_until:
                last_resets_at = cooldown_iso
                failover_reasons.append(
                    f"{provider} in cooldown until {cooldown_iso or 'reset'}"
                )
                continue

            # If recovering after resets_at, probe with a fresh session seeded by full-day memory + recent turns
            recovering = cooldown_until is not None and now >= cooldown_until
            use_session_id = None if recovering else (stored_session_id if provider == "claude" else None)
            cmd = self._build_command(provider, session_id=use_session_id, prompt=handoff_prompt)

            try:
                proc = self.runner(
                    cmd,
                    input=handoff_prompt,
                    text=True,
                    capture_output=True,
                    timeout=self.timeout_sec,
                )
            except subprocess.TimeoutExpired:
                self.db.record_quota_event(provider, "timeout")
                failover_reasons.append(f"{provider} timed out (> {self.timeout_sec}s)")
                continue
            except FileNotFoundError:
                self.db.record_quota_event(provider, "missing_binary")
                failover_reasons.append(f"{provider} CLI not found")
                continue
            except Exception as exc:
                self.db.record_quota_event(provider, "error")
                failover_reasons.append(f"{provider} error: {exc}")
                continue

            stdout = getattr(proc, "stdout", "") or ""
            stderr = getattr(proc, "stderr", "") or ""
            returncode = int(getattr(proc, "returncode", 1))

            claude_parsed = _parse_claude_output(stdout) if provider == "claude" else None
            combined_err = f"{stderr}\n{stdout}".lower()
            is_rate_limit = bool(
                (claude_parsed and claude_parsed["rate_limited"])
                or (
                    returncode != 0
                    and (
                        "429" in combined_err
                        or "rate limit" in combined_err
                        or "too many requests" in combined_err
                    )
                )
            )

            if returncode != 0 or is_rate_limit:
                resets_at = claude_parsed["resets_at"] if claude_parsed else None
                if is_rate_limit:
                    self.db.record_quota_event(provider, "rejected_429", resets_at=resets_at)
                    reset_epoch = _parse_iso_epoch(resets_at)
                    with self._lock:
                        self._cooldown_until[provider] = (
                            reset_epoch if reset_epoch is not None else (now + 300.0)
                        )
                        self._cooldown_iso[provider] = resets_at
                    last_resets_at = resets_at
                    failover_reasons.append(
                        f"{provider} hit 429 rate limit"
                        + (f" (resetsAt {resets_at})" if resets_at else "")
                    )
                else:
                    self.db.record_quota_event(provider, "error")
                    err_snippet = re.sub(r"\s+", " ", (stderr or stdout or "").strip())[:200]
                    detail = f" ({err_snippet})" if err_snippet else ""
                    failover_reasons.append(f"{provider} exited {returncode}{detail}")
                continue

            # Provider succeeded
            with self._lock:
                self._cooldown_until.pop(provider, None)
                self._cooldown_iso.pop(provider, None)

            new_session_id = None
            if provider == "claude" and claude_parsed is not None:
                raw_text = claude_parsed["result_text"]
                new_session_id = claude_parsed["session_id"]
                if new_session_id:
                    self.db.update_bot_session_id(bot_id, new_session_id)
            else:
                raw_text = _parse_codex_or_gemini_output(stdout)

            parsed_obj = _try_parse_json_object(raw_text)
            if parsed_obj is None:
                parsed_obj = {"text": raw_text}

            state = PROVIDER_STATES.get(provider, "CLAUDE_PRIMARY")
            failover_notice: str | None = None
            if failover_reasons:
                failover_notice = (
                    f"Auto-failover active: {provider.upper()} handling turn "
                    f"({'; '.join(failover_reasons)})"
                )

            with self._lock:
                self._last_provider = provider
                self._last_state = state
                self._last_failover_notice = failover_notice

            return {
                "provider_used": provider,
                "state": state,
                "failover_notice": failover_notice,
                "resets_at": last_resets_at,
                "session_id": new_session_id or stored_session_id,
                "raw_text": raw_text,
                "parsed": parsed_obj,
            }

        raise RuntimeError(
            "All local CLI providers failed: " + ("; ".join(failover_reasons) or "unknown error")
        )
