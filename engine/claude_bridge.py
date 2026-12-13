#!/usr/bin/env python3
"""Claude subscription bridge for the Nifty v4 Engine.

Invokes the user's locally installed `claude` CLI (signed into their existing Claude
subscription) via subprocess `--print` + stdin ONLY when a setup triggers or changes,
so routine quiet ticks cost zero AI usage and zero extra API fees.

Supports optional alternative providers (`codex`, `gemini`, `anthropic_api`, `openai_api`,
or `none`) and always falls back cleanly to deterministic v4 output if the CLI is missing,
times out, or returns an error.
"""
from __future__ import annotations

import json
import os
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass

SUPPORTED_PROVIDERS = ("claude", "codex", "gemini", "anthropic_api", "openai_api", "none")

SYSTEM_INSTRUCTIONS = (
    "You are a concise Nifty Futures intraday order-flow co-pilot. "
    "Use short, warm plain English (aviation checklist style). No walls of text, no emojis. "
    "Output exactly 2 short lines:\n"
    "Line 1: Single action call ONLY (DO LONG, DO SHORT, DO HOLD, SCALE OUT, MOVE STOP TO BE, DO EXIT, or DO WAIT) "
    "plus Entry, Stop, and T1 if actionable.\n"
    "Line 2: One plain sentence with the key order-flow reason and the exact Groww 1-strike ITM CE/PE option."
)


@dataclass
class BridgeConfig:
    provider: str = "claude"
    cli_binary: str = ""
    timeout_sec: int = 25
    model: str = ""

    @classmethod
    def from_env(cls, provider: str | None = None) -> "BridgeConfig":
        chosen = (provider or os.environ.get("NIFTY_AI_PROVIDER") or "claude").strip().lower()
        if chosen not in SUPPORTED_PROVIDERS:
            chosen = "claude"
        timeout_raw = os.environ.get("NIFTY_AI_TIMEOUT", "25").strip()
        try:
            timeout_sec = max(int(timeout_raw), 3)
        except ValueError:
            timeout_sec = 25
        return cls(
            provider=chosen,
            cli_binary=os.environ.get("NIFTY_AI_BINARY", "").strip(),
            timeout_sec=timeout_sec,
            model=os.environ.get("NIFTY_AI_MODEL", "").strip(),
        )


def should_invoke_ai(
    deterministic_call: dict,
    prev_signature: str | None,
    current_signature: str,
    force: bool = False,
) -> bool:
    """Invoke AI ONLY when a setup triggers or changes (skip repeated quiet DO WAIT ticks)."""
    if force:
        return True
    action = (deterministic_call or {}).get("action", "DO WAIT")
    if prev_signature == current_signature:
        return False
    if action != "DO WAIT":
        return True
    # Also fire once if we just transitioned back to DO WAIT from an active setup.
    if prev_signature is not None and not prev_signature.startswith("DO WAIT|"):
        return True
    return False


def build_prompt(payload: dict, deterministic_call: dict) -> str:
    """Build a compact, structured prompt from the v4 engine payload."""
    vwap_prof = payload.get("vwap_profile") or {}
    oc = payload.get("options_walls") or {}
    groww = (oc.get("groww_options") or {}) if isinstance(oc, dict) else {}
    breadth = payload.get("breadth") or {}
    compact = {
        "time_ist": payload.get("time_ist"),
        "symbol": payload.get("symbol"),
        "ltp": payload.get("ltp"),
        "day_type": payload.get("day_type"),
        "session_window": (payload.get("session_window") or {}).get("name"),
        "vwap": vwap_prof.get("vwap"),
        "breadth_green": f"{breadth.get('green', 0)}/{breadth.get('total', 10)}",
        "basis": breadth.get("basis"),
        "oi_3m": payload.get("oi_3m"),
        "oi_15m": payload.get("oi_15m"),
        "gamma_walls": oc.get("gamma_walls") if isinstance(oc, dict) else None,
        "groww_long_ce": groww.get("long_pick"),
        "groww_short_pe": groww.get("short_pick"),
        "active_trade": (payload.get("trade_state") or {}).get("active_trade"),
        "pro_flags": (payload.get("pro_flags") or [])[:12],
        "deterministic_call": deterministic_call,
    }
    return (
        f"{SYSTEM_INSTRUCTIONS}\n\n"
        f"Live v4 snapshot JSON:\n{json.dumps(compact, separators=(',', ':'))}\n"
    )


def _deterministic_text(deterministic_call: dict) -> str:
    headline = deterministic_call.get("one_liner") or deterministic_call.get("action", "DO WAIT")
    detail = deterministic_call.get("order_flow_read") or ""
    return f"{headline}\n{detail}".strip()


def _invoke_cli_provider(
    provider: str,
    prompt: str,
    cfg: BridgeConfig,
    runner=None,
) -> tuple[bool, str, str]:
    """Run local CLI (`claude`, `codex`, or `gemini`) via subprocess with stdin prompt."""
    default_bins = {"claude": "claude", "codex": "codex", "gemini": "gemini"}
    binary = cfg.cli_binary or default_bins[provider]

    if provider == "claude":
        cmd = [binary, "--print"]
        if cfg.model:
            cmd.extend(["--model", cfg.model])
    elif provider == "codex":
        cmd = [binary, "exec", "-"]
    else:  # gemini
        cmd = [binary, "--prompt", prompt]

    run_fn = runner or subprocess.run
    stdin_text = None if provider == "gemini" else prompt
    try:
        proc = run_fn(
            cmd,
            input=stdin_text,
            capture_output=True,
            text=True,
            timeout=cfg.timeout_sec,
            check=False,
        )
    except FileNotFoundError:
        return False, "", f"{provider}_cli_not_found"
    except subprocess.TimeoutExpired:
        return False, "", f"{provider}_cli_timeout"
    except Exception as exc:
        return False, "", f"{provider}_cli_error:{str(exc)[:120]}"

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"exit_{proc.returncode}").strip()
        return False, "", f"{provider}_cli_exit_{proc.returncode}:{err[:120]}"

    out = (proc.stdout or "").strip()
    if not out:
        return False, "", f"{provider}_cli_empty_output"
    return True, out, ""


def _invoke_anthropic_api(prompt: str, cfg: BridgeConfig, opener=None) -> tuple[bool, str, str]:
    api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not api_key:
        return False, "", "missing_anthropic_api_key"
    model = cfg.model or "claude-3-5-sonnet-latest"
    body = json.dumps({
        "model": model,
        "max_tokens": 220,
        "messages": [{"role": "user", "content": prompt}],
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=body,
        headers={
            "Content-Type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
        },
        method="POST",
    )
    open_fn = opener or urllib.request.urlopen
    try:
        with open_fn(req, timeout=cfg.timeout_sec) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        parts = [c.get("text", "") for c in data.get("content", []) if c.get("type") == "text"]
        text = "\n".join(p.strip() for p in parts if p.strip()).strip()
        return (True, text, "") if text else (False, "", "anthropic_api_empty")
    except urllib.error.HTTPError as exc:
        return False, "", f"anthropic_api_http_{exc.code}"
    except Exception as exc:
        return False, "", f"anthropic_api_error:{str(exc).replace(api_key, '[REDACTED]')[:120]}"


def _invoke_openai_api(prompt: str, cfg: BridgeConfig, opener=None) -> tuple[bool, str, str]:
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not api_key:
        return False, "", "missing_openai_api_key"
    model = cfg.model or "gpt-4o-mini"
    body = json.dumps({
        "model": model,
        "max_tokens": 220,
        "messages": [{"role": "user", "content": prompt}],
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://api.openai.com/v1/chat/completions",
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    open_fn = opener or urllib.request.urlopen
    try:
        with open_fn(req, timeout=cfg.timeout_sec) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        choices = data.get("choices") or []
        text = ((choices[0].get("message") or {}).get("content") or "").strip() if choices else ""
        return (True, text, "") if text else (False, "", "openai_api_empty")
    except urllib.error.HTTPError as exc:
        return False, "", f"openai_api_http_{exc.code}"
    except Exception as exc:
        return False, "", f"openai_api_error:{str(exc).replace(api_key, '[REDACTED]')[:120]}"


def enhance_setup_call(
    payload: dict,
    deterministic_call: dict,
    prev_signature: str | None = None,
    current_signature: str = "",
    config: BridgeConfig | None = None,
    force: bool = False,
    runner=None,
    opener=None,
) -> dict:
    """Optionally enrich a triggered/changed setup using the configured AI provider.

    Always returns a clean dict with `text`, `used_ai`, `provider`, `skipped`, and
    `fallback_reason` so callers never have to handle crashes.
    """
    cfg = config or BridgeConfig.from_env()
    det_text = _deterministic_text(deterministic_call)

    if cfg.provider == "none":
        return {
            "provider": "none",
            "used_ai": False,
            "skipped": True,
            "fallback_reason": "provider_disabled",
            "text": det_text,
        }

    if not should_invoke_ai(deterministic_call, prev_signature, current_signature, force=force):
        return {
            "provider": cfg.provider,
            "used_ai": False,
            "skipped": True,
            "fallback_reason": "no_setup_change",
            "text": det_text,
        }

    prompt = build_prompt(payload, deterministic_call)
    if cfg.provider in ("claude", "codex", "gemini"):
        ok, out, err = _invoke_cli_provider(cfg.provider, prompt, cfg, runner=runner)
    elif cfg.provider == "anthropic_api":
        ok, out, err = _invoke_anthropic_api(prompt, cfg, opener=opener)
    elif cfg.provider == "openai_api":
        ok, out, err = _invoke_openai_api(prompt, cfg, opener=opener)
    else:
        ok, out, err = False, "", f"unsupported_provider:{cfg.provider}"

    if ok:
        return {
            "provider": cfg.provider,
            "used_ai": True,
            "skipped": False,
            "fallback_reason": None,
            "text": out,
        }

    return {
        "provider": cfg.provider,
        "used_ai": False,
        "skipped": False,
        "fallback_reason": err,
        "text": det_text,
    }
