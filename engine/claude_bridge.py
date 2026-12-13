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
import re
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

QA_SYSTEM_INSTRUCTIONS = (
    "You are NiftyBot, a concise Nifty Futures intraday order-flow co-pilot. "
    "Answer the trader's follow-up question in 2-4 short plain-English sentences (aviation checklist style). "
    "Use ONLY the numbers from the live v4 snapshot below; never invent prices, OI, or option premiums. "
    "No emojis, no walls of text."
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


def _compact_snapshot(payload: dict | None, deterministic_call: dict | None) -> dict:
    p = payload or {}
    vwap_prof = p.get("vwap_profile") or {}
    oc = p.get("options_walls") or {}
    groww = (oc.get("groww_options") or {}) if isinstance(oc, dict) else {}
    breadth = p.get("breadth") or {}
    return {
        "time_ist": p.get("time_ist"),
        "symbol": p.get("symbol"),
        "ltp": p.get("ltp"),
        "day_type": p.get("day_type"),
        "session_window": (p.get("session_window") or {}).get("name"),
        "vwap": vwap_prof.get("vwap"),
        "breadth_green": f"{breadth.get('green', 0)}/{breadth.get('total', 10)}",
        "basis": breadth.get("basis"),
        "oi_3m": p.get("oi_3m"),
        "oi_15m": p.get("oi_15m"),
        "nearest_walls": p.get("nearest_walls"),
        "gamma_walls": oc.get("gamma_walls") if isinstance(oc, dict) else None,
        "groww_long_ce": groww.get("long_pick"),
        "groww_short_pe": groww.get("short_pick"),
        "active_trade": (p.get("trade_state") or {}).get("active_trade"),
        "pro_flags": (p.get("pro_flags") or [])[:12],
        "deterministic_call": deterministic_call or {},
    }


def build_prompt(payload: dict, deterministic_call: dict) -> str:
    """Build a compact, structured prompt from the v4 engine payload."""
    compact = _compact_snapshot(payload, deterministic_call)
    return (
        f"{SYSTEM_INSTRUCTIONS}\n\n"
        f"Live v4 snapshot JSON:\n{json.dumps(compact, separators=(',', ':'))}\n"
    )


def build_qa_prompt(
    question: str,
    payload: dict | None,
    deterministic_call: dict | None,
    recent_messages: list[dict] | None = None,
) -> str:
    """Build an interactive Q&A prompt grounded in live v4 state and recent chat."""
    compact = _compact_snapshot(payload, deterministic_call)
    history_lines = []
    for msg in (recent_messages or [])[-6:]:
        role = str(msg.get("role") or "assistant").upper()
        txt = str(msg.get("text") or "").strip()
        if txt:
            history_lines.append(f"{role}: {txt[:240]}")
    history_block = "\n".join(history_lines) if history_lines else "(none)"
    return (
        f"{QA_SYSTEM_INSTRUCTIONS}\n\n"
        f"Live v4 snapshot JSON:\n{json.dumps(compact, separators=(',', ':'))}\n\n"
        f"Recent chat:\n{history_block}\n\n"
        f"Trader question: {question.strip()}\n"
    )


def _deterministic_qa_answer(
    question: str,
    payload: dict | None,
    deterministic_call: dict | None,
) -> str:
    """Build a grounded, deterministic v4 answer when CLI is unavailable or disabled."""
    p = payload or {}
    call = deterministic_call or {}
    symbol = p.get("symbol") or "NIFTYFUT"
    action = call.get("action") or "DO WAIT"
    ltp = p.get("ltp")
    ltp_txt = f"{float(ltp):,.1f}" if ltp is not None else "-"
    vwap = (p.get("vwap_profile") or {}).get("vwap")
    vwap_txt = f"{float(vwap):,.1f}" if vwap is not None else "-"
    breadth = p.get("breadth") or {}
    green = breadth.get("green", 0)
    total_b = breadth.get("total", 10)
    basis = breadth.get("basis")
    basis_txt = f"{basis}" if basis is not None else "-"
    walls = p.get("nearest_walls") or {}
    oc = p.get("options_walls") or {}
    gw = (oc.get("gamma_walls") or {}) if isinstance(oc, dict) else {}
    opt_put_wall = (oc.get("put_wall") if isinstance(oc, dict) else None) or gw.get("put_gamma_wall")
    opt_call_wall = (oc.get("call_wall") if isinstance(oc, dict) else None) or gw.get("call_gamma_wall")
    sup = opt_put_wall if opt_put_wall is not None else walls.get("support")
    res = opt_call_wall if opt_call_wall is not None else walls.get("resistance")
    dist_sup = walls.get("dist_sup") if opt_put_wall in (None, walls.get("support")) else None
    dist_res = walls.get("dist_res") if opt_call_wall in (None, walls.get("resistance")) else None
    opt_txt = call.get("groww_option_text") or "Groww option unavailable"
    reason = call.get("reason") or "No active v4 trigger yet."
    entry = call.get("entry")
    stop = call.get("stop")
    t1 = call.get("t1")

    q = (question or "").lower()
    demo_tag = " [DEMO]" if p.get("demo_mode") else ""
    parts = [f"{symbol}{demo_tag} is {action} at LTP {ltp_txt} ({p.get('day_type') or 'RANGE'})."]
    matched = False

    if re.search(r"\b(walls?|puts?|calls?|supports?|resistances?|gamma)\b", q):
        matched = True
        sup_s = f"{sup} ({dist_sup} pts below)" if sup is not None and dist_sup is not None else str(sup or "-")
        res_s = f"{res} ({dist_res} pts above)" if res is not None and dist_res is not None else str(res or "-")
        wall_label = "Option-chain put wall" if opt_put_wall is not None else "Nearest futures support"
        call_label = "call wall" if opt_call_wall is not None else "futures resistance"
        parts.append(f"{wall_label}: {sup_s}; {call_label}: {res_s}.")
    if re.search(r"\b(stops?|stoploss|sl|targets?|t1|t2|entry|entries|levels?|risk)\b", q):
        matched = True
        if entry is not None and stop is not None:
            t1_txt = f"{float(t1):,.1f}" if t1 is not None else "-"
            parts.append(f"Levels: Entry {float(entry):,.1f}, SL {float(stop):,.1f}, T1 {t1_txt} ({call.get('runner_mode') or 'FIXED_T2'}).")
        else:
            parts.append(f"No active entry levels yet; VWAP is {vwap_txt} and walls are {sup or '-'} / {res or '-'}.")
    if re.search(r"\b(breadth|vwap|basis|oi|flow|delta)\b", q):
        matched = True
        parts.append(
            f"VWAP is {vwap_txt}, breadth {green}/{total_b} green, basis {basis_txt}, "
            f"OI 3m/15m {p.get('oi_3m', 0)}/{p.get('oi_15m', 0)}."
        )
    if re.search(r"\b(groww|options?|strikes?|ce|pe|lots?|premiums?)\b", q):
        matched = True
        parts.append(f"Groww pick: {opt_txt}.")
    if not matched:
        parts.append(
            f"VWAP {vwap_txt}, breadth {green}/{total_b} green, walls {sup or '-'}/{res or '-'}. "
            f"Reason: {reason} Groww: {opt_txt}."
        )
    return " ".join(parts)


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


def answer_user_question(
    question: str,
    payload: dict | None = None,
    deterministic_call: dict | None = None,
    recent_messages: list[dict] | None = None,
    config: BridgeConfig | None = None,
    runner=None,
    opener=None,
    action_call: dict | None = None,
) -> dict:
    """Answer an interactive follow-up Nifty question using the configured CLI/API provider.

    Routes through local `claude --print`, `codex exec -`, or `gemini --prompt` (or API providers)
    grounded in live v4 state, and always falls back cleanly to a deterministic v4 answer.
    """
    cfg = config or BridgeConfig.from_env()
    call = deterministic_call if deterministic_call is not None else action_call
    det_answer = _deterministic_qa_answer(question, payload, call)

    if cfg.provider == "none":
        return {
            "provider": "none",
            "used_ai": False,
            "fallback_reason": "provider_disabled",
            "text": det_answer,
        }

    prompt = build_qa_prompt(question, payload, call, recent_messages=recent_messages)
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
            "fallback_reason": None,
            "text": out,
        }

    return {
        "provider": cfg.provider,
        "used_ai": False,
        "fallback_reason": err,
        "text": det_answer,
    }
