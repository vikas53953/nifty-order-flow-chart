"""Unmodified local CLI failover router: claude -> codex -> gemini with resetsAt auto-recovery."""
from __future__ import annotations

import json
import subprocess
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable

from desk.backend.db import DeskDB

VALID_CLIS = ("claude", "codex", "gemini")

PROVIDER_STATES = {
    "claude": "CLAUDE_PRIMARY",
    "codex": "CODEX_FALLBACK",
    "gemini": "GEMINI_OVERFLOW",
}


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


def _build_handoff_prompt(
    *,
    playbook_md: str,
    recent_turns: list[dict[str, Any]],
    user_prompt: str,
) -> str:
    turns_lines: list[str] = []
    for turn in (recent_turns or [])[-6:]:
        role = turn.get("role", "assistant")
        content = turn.get("content_md") or turn.get("content") or ""
        turns_lines.append(f"[{role}] {content}")
    turns_block = "\n".join(turns_lines) if turns_lines else "(no prior turns)"
    return (
        "=== PLAYBOOK (Editable Markdown) ===\n"
        f"{playbook_md.strip()}\n\n"
        "=== ROLLING SESSION MEMORY (Last 6 Turns) ===\n"
        f"{turns_block}\n\n"
        "=== CURRENT INPUT / RAW TICK ===\n"
        f"{user_prompt}\n"
    )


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


def _parse_codex_or_gemini_output(stdout: str) -> str:
    """Extract final text/JSON from Codex --json NDJSON or Gemini -p output."""
    stripped = (stdout or "").strip()
    if not stripped:
        return ""
    direct = _try_parse_json_object(stripped)
    if direct is not None:
        if "result" in direct and isinstance(direct["result"], str):
            return direct["result"]
        return stripped
    # If NDJSON, prefer Codex item.completed agent_message events and skip pure metadata events
    lines = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
    metadata_types = {"turn.completed", "turn.started", "thread.started", "item.started"}
    for ln in reversed(lines):
        obj = _try_parse_json_object(ln)
        if obj is None:
            continue
        etype = obj.get("type")
        if etype in metadata_types:
            continue
        if etype == "item.completed" and isinstance(obj.get("item"), dict):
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
    ) -> None:
        self.db = db
        self.runner = runner or subprocess.run
        self.timeout_sec = timeout_sec
        self.clock_fn = clock_fn or time.time
        self.mcp_config_path = mcp_config_path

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
        if provider == "claude":
            cmd = ["claude", "-p", "--verbose", "--output-format", "stream-json"]
            if session_id:
                cmd.extend(["--resume", session_id])
            if self.mcp_config_path:
                cmd.extend(["--strict-mcp-config", "--mcp-config", self.mcp_config_path])
            return cmd
        if provider == "codex":
            return ["codex", "exec", "--json"]
        if provider == "gemini":
            return ["gemini", "-p", prompt]
        raise ValueError(f"Unsupported CLI provider: {provider}")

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
    ) -> dict[str, Any]:
        chain = self._chain_for(preferred_cli)
        handoff_prompt = _build_handoff_prompt(
            playbook_md=playbook_md,
            recent_turns=recent_turns,
            user_prompt=user_prompt,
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

            # If recovering after resets_at, probe with a fresh session seeded by last 6 SQLite turns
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
                    failover_reasons.append(f"{provider} exited {returncode}")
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
