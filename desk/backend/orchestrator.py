"""Multi-bot registry, Chief of Staff orchestrator, + New Bot CRUD, and 2-message / Order-Flow Card emitter."""
from __future__ import annotations

import json
import os
import re
from typing import Any

from desk.backend.cli_router import (
    CLIFailoverRouter,
    RECENT_TURNS_WINDOW,
    VALID_CLIS,
    build_intraday_session_memory,
    infer_active_trade_from_messages,
)
from desk.backend.db import DeskDB
from desk.backend.security import evaluate_safety_banners
from desk.backend.sse_hub import SSEHub
from desk.mcp_servers import mcp_journal, mcp_news_web
from desk.windows.toast_notifier import send_toast

PROTECTED_BOT_IDS = frozenset({"cos", "nifty"})
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")

_REPO_PLAYBOOKS_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "playbooks"
)


def _load_default_nifty_playbook() -> str:
    bundled = os.path.join(_REPO_PLAYBOOKS_DIR, "nifty.md")
    if os.path.isfile(bundled):
        with open(bundled, encoding="utf-8") as fh:
            return fh.read()
    return (
        "# Nifty Bot — Editable Trading Playbook (v4 Pure AI-First)\n\n"
        "- Read the NIFTY futures chart (never spot) for bias, VWAP, and levels.\n"
        "- Weekly options expire Tuesday; new weekly cycle opens Wednesday.\n"
        "- Hard risk guidance: -60 pt daily loss lock, max 4 trades/day, min 1:1.5 R:R, 2SD no-chase.\n"
        "- Book 50% at T1, move runner to breakeven; on TREND_UP/TREND_DOWN days trail 15m low/high until 15:15 IST.\n"
        "- Exit/BE after 15-20m wall stall before 14:30 IST; 14:24 IST absorption exit (lifted on Tuesday expiry gamma-blast).\n"
        "- Respond with JSON: action_call, order_flow_read, setup_changed, card, tools_used, active_trade.\n"
    )


DEFAULT_BOT_SPECS: list[dict[str, Any]] = [
    {
        "id": "cos",
        "name": "Chief of Staff",
        "role": "Orchestrator",
        "preferred_cli": "claude",
        "active_loop_sec": 0,
        "mcp_servers": ["mcp_market_data", "mcp_news_web", "mcp_journal"],
        "rel_md": "chief_of_staff.md",
        "default_md": (
            "# Chief of Staff — Desk Orchestrator\n\n"
            "- You are Vikas's Chief of Staff on his private read-only Local AI Trading Desk.\n"
            "- Dynamically answer questions directly or delegate to Nifty Bot, Bank Nifty/Sensex, Global & Macro Bot, or Risk & Journal Coach.\n"
            "- Always record consulted bots and MCP tools in `tool_calls`.\n"
            "- Use short, warm plain English (ASD/aviation style): one clear verdict first, zero fluff.\n"
        ),
    },
    {
        "id": "nifty",
        "name": "Nifty Bot",
        "role": "3m Live Futures & Options",
        "preferred_cli": "claude",
        "active_loop_sec": 180,
        "mcp_servers": ["mcp_market_data", "mcp_journal"],
        "rel_md": "nifty.md",
        "default_md": _load_default_nifty_playbook(),
    },
    {
        "id": "bnf",
        "name": "Bank Nifty / Sensex",
        "role": "Banking & Cross-Index",
        "preferred_cli": "codex",
        "active_loop_sec": 0,
        "mcp_servers": ["mcp_market_data"],
        "rel_md": os.path.join("bots", "bnf.md"),
        "default_md": (
            "# Bank Nifty / Sensex Specialist Bot\n\n"
            "- Track HDFCBANK, ICICIBANK, SBIN, KOTAKBANK, AXISBANK vs intraday VWAP.\n"
            "- Confirm or flag divergence against Nifty Bot's futures bias.\n"
        ),
    },
    {
        "id": "macro",
        "name": "Global & Macro Bot",
        "role": "Nasdaq, VIX, RBI & News",
        "preferred_cli": "gemini",
        "active_loop_sec": 0,
        "mcp_servers": ["mcp_news_web"],
        "rel_md": os.path.join("bots", "macro.md"),
        "default_md": (
            "# Global & Macro Specialist Bot\n\n"
            "- Scan live RBI, SEBI, India VIX, Nasdaq futures, and USD/INR headlines.\n"
            "- Global Pulse is display-only (`veto_weight = 0`); report clearly without vetoing Nifty order flow.\n"
        ),
    },
    {
        "id": "coach",
        "name": "Risk & Journal Coach",
        "role": "P&L Audit & Tilt Guard",
        "preferred_cli": "claude",
        "active_loop_sec": 0,
        "mcp_servers": ["mcp_journal"],
        "rel_md": os.path.join("bots", "coach.md"),
        "default_md": (
            "# Risk & Journal Coach Bot\n\n"
            "- Compare live session discipline against the Dec 9-11 benchmark (8 trades, +211.4 net pts).\n"
            "- Flag tilt, chasing near walls, or daily loss approaching -60 pts as clear read-only coaching.\n"
        ),
    },
]

REQUIRED_CARD_FIELDS = (
    "setup",
    "action",
    "groww_option",
    "absorption",
    "exhaustion",
    "delta_flip",
    "trapped_traders",
    "flow",
    "day_bias",
    "plan",
    "context",
    "direction",
)


def _slugify_name(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    slug = slug[:40]
    if not slug or not slug[0].isalnum():
        slug = "bot-" + slug
    return slug


class DeskOrchestrator:
    """Manages default + custom bots, editable Markdown playbooks, 3m ticks, and interactive Q&A."""

    def __init__(
        self,
        *,
        db: DeskDB,
        router: CLIFailoverRouter,
        playbooks_dir: str,
        sse_hub: SSEHub | None = None,
        daily_pnl_pts: float = 0.0,
        demo: bool = False,
    ) -> None:
        self.db = db
        self.router = router
        self.playbooks_dir = os.path.abspath(playbooks_dir)
        self.sse_hub = sse_hub
        self.daily_pnl_pts = float(daily_pnl_pts)
        self.demo = bool(demo)
        self._last_setup_signature: str | None = None
        self._active_trade: dict[str, Any] | None = None

        os.makedirs(os.path.join(self.playbooks_dir, "bots"), exist_ok=True)
        self._seed_defaults()
        found_state, saved_trade = self.db.get_state("nifty_active_trade")
        if found_state:
            self._active_trade = dict(saved_trade) if isinstance(saved_trade, dict) else None
        else:
            self._active_trade = infer_active_trade_from_messages(
                self.db.get_messages("nifty", limit=200)
            )

    def _seed_defaults(self) -> None:
        for spec in DEFAULT_BOT_SPECS:
            md_path = os.path.join(self.playbooks_dir, spec["rel_md"])
            os.makedirs(os.path.dirname(md_path), exist_ok=True)
            if not os.path.isfile(md_path):
                with open(md_path, "w", encoding="utf-8") as fh:
                    fh.write(spec["default_md"])
            self.db.ensure_bot(
                bot_id=spec["id"],
                name=spec["name"],
                persona_md_path=md_path,
                preferred_cli=spec["preferred_cli"],
                mcp_servers=spec["mcp_servers"],
                active_loop_sec=spec["active_loop_sec"],
            )

    def list_bots(self) -> list[dict[str, Any]]:
        role_map = {s["id"]: s["role"] for s in DEFAULT_BOT_SPECS}
        bots = self.db.list_bots()
        for bot in bots:
            bot["role"] = role_map.get(bot["id"], "Custom Specialist")
            bot["is_default"] = bot["id"] in role_map
        return bots

    def create_custom_bot(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ValueError("Request payload must be a JSON object.")

        name = str(payload.get("name", "")).strip()
        if not name:
            raise ValueError("Bot name cannot be blank.")

        preferred_cli = str(payload.get("preferred_cli", "claude")).strip().lower()
        if preferred_cli not in VALID_CLIS:
            raise ValueError(f"preferred_cli must be one of {', '.join(VALID_CLIS)}.")

        raw_id = payload.get("id")
        if raw_id is not None:
            bot_id = str(raw_id).strip()
            if not SLUG_RE.fullmatch(bot_id):
                raise ValueError("Bot id/slug contains unsafe or invalid characters.")
        else:
            base = _slugify_name(name)
            bot_id = base
            suffix = 2
            while self.db.get_bot(bot_id) is not None:
                bot_id = f"{base}-{suffix}"
                suffix += 1

        if self.db.get_bot(bot_id) is not None:
            raise ValueError(f"Bot id {bot_id!r} already exists.")

        role = str(payload.get("role", "Custom Specialist")).strip() or "Custom Specialist"
        mcp_servers = payload.get("mcp_servers")
        if mcp_servers is None:
            mcp_servers = ["mcp_market_data"]
        if not isinstance(mcp_servers, list) or not all(isinstance(s, str) for s in mcp_servers):
            raise ValueError("mcp_servers must be a list of server names.")

        active_loop_sec = int(payload.get("active_loop_sec", 0) or 0)
        if active_loop_sec < 0:
            raise ValueError("active_loop_sec must be >= 0.")

        bots_dir = os.path.realpath(os.path.join(self.playbooks_dir, "bots"))
        md_path = os.path.realpath(os.path.join(bots_dir, f"{bot_id}.md"))
        if not md_path.startswith(bots_dir + os.sep):
            raise ValueError("Unsafe persona path rejected.")

        persona_md = str(payload.get("persona_md", "")).strip()
        if not persona_md:
            persona_md = (
                f"# {name}\n\n"
                f"- Role: {role}\n"
                f"- Preferred CLI: {preferred_cli}\n"
                f"- MCP Servers: {', '.join(mcp_servers)}\n"
                "- Read-only desk specialist: never suggest automated broker execution.\n"
            )

        with open(md_path, "w", encoding="utf-8") as fh:
            fh.write(persona_md)

        bot = self.db.create_bot(
            bot_id=bot_id,
            name=name,
            persona_md_path=md_path,
            preferred_cli=preferred_cli,
            mcp_servers=mcp_servers,
            active_loop_sec=active_loop_sec,
        )
        bot["role"] = role
        bot["is_default"] = False
        return bot

    def delete_custom_bot(self, bot_id: str) -> None:
        if bot_id in PROTECTED_BOT_IDS:
            raise ValueError(f"Default bot {bot_id!r} cannot be deleted.")
        bot = self.db.get_bot(bot_id)
        if bot is None:
            raise KeyError(f"Bot {bot_id!r} not found.")
        self.db.delete_bot(bot_id)

    def get_playbook(self, bot_id: str) -> dict[str, Any]:
        bot = self.db.get_bot(bot_id)
        if bot is None:
            raise KeyError(f"Bot {bot_id!r} not found.")
        md_path = bot["persona_md_path"]
        content = ""
        if os.path.isfile(md_path):
            with open(md_path, encoding="utf-8") as fh:
                content = fh.read()
        return {"bot_id": bot_id, "path": md_path, "content": content}

    def save_playbook(self, bot_id: str, content: str) -> dict[str, Any]:
        bot = self.db.get_bot(bot_id)
        if bot is None:
            raise KeyError(f"Bot {bot_id!r} not found.")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Playbook content cannot be empty.")
        md_path = bot["persona_md_path"]
        os.makedirs(os.path.dirname(os.path.abspath(md_path)), exist_ok=True)
        with open(md_path, "w", encoding="utf-8") as fh:
            fh.write(content)
        return {"ok": True, "bot_id": bot_id, "path": md_path, "bytes": len(content.encode("utf-8"))}

    def handle_nifty_tick(
        self,
        raw_snapshot: dict[str, Any],
        *,
        daily_pnl_pts: float | None = None,
        trades_today: int | None = None,
    ) -> dict[str, Any]:
        """Process one raw 3m snapshot via the AI router and emit Message 1 + Message 2."""
        if daily_pnl_pts is None:
            pnl = round(
                self.daily_pnl_pts + mcp_journal.get_today_pnl_pts(db_path=self.db.db_path),
                2,
            )
        else:
            pnl = float(daily_pnl_pts)
        today_trades = (
            mcp_journal.get_today_trade_count(db_path=self.db.db_path)
            if trades_today is None
            else int(trades_today)
        )
        banners = evaluate_safety_banners(
            daily_pnl_pts=pnl,
            feed_fresh=bool(raw_snapshot.get("feed_fresh", True)),
            trades_today=today_trades,
        )
        if self.sse_hub is not None:
            for b in banners:
                self.sse_hub.publish("safety_banner", b)

        bot = self.db.get_bot("nifty")
        if bot is None:
            raise RuntimeError("Default 'nifty' bot is missing from registry.")

        playbook_md = self.get_playbook("nifty")["content"]
        recent_turns = self.db.get_recent_turns("nifty", limit=RECENT_TURNS_WINDOW)
        ts_ist = str(raw_snapshot.get("ts_ist") or "")
        date_prefix = ts_ist[:10] if len(ts_ist) >= 10 and ts_ist[4:5] == "-" else None
        today_ticks = self.db.list_today_tick_snapshots(date_prefix=date_prefix)
        if not today_ticks or (
            today_ticks[-1].get("ts_ist") != raw_snapshot.get("ts_ist")
            or today_ticks[-1].get("fut_ltp") != raw_snapshot.get("fut_ltp")
        ):
            today_ticks = list(today_ticks) + [raw_snapshot]

        session_memory = build_intraday_session_memory(
            tick_snapshots=today_ticks,
            messages=self.db.get_messages("nifty", limit=200),
            daily_pnl_pts=pnl,
            trades_today=today_trades,
            active_trade=self._active_trade,
        )
        turn = self.router.run_turn(
            bot_id="nifty",
            playbook_md=playbook_md,
            recent_turns=recent_turns,
            user_prompt=json.dumps(raw_snapshot, default=str),
            preferred_cli=bot["preferred_cli"],
            session_memory=session_memory,
            response_schema="nifty_tick",
        )

        if turn["failover_notice"] and self.sse_hub is not None:
            self.sse_hub.publish(
                "failover_notice",
                {
                    "provider_used": turn["provider_used"],
                    "state": turn["state"],
                    "notice": turn["failover_notice"],
                    "resets_at": turn["resets_at"],
                },
            )

        parsed = turn["parsed"] if isinstance(turn["parsed"], dict) else {}
        ce = raw_snapshot.get("ce") or {}
        pe = raw_snapshot.get("pe") or {}
        default_opt = (
            f"{ce.get('contract', 'NIFTY CE')} @ Rs {ce.get('ltp', 0)} / "
            f"{pe.get('contract', 'NIFTY PE')} @ Rs {pe.get('ltp', 0)}"
        )
        action_call = str(
            parsed.get("action_call")
            or parsed.get("text")
            or f"DO WAIT — {raw_snapshot.get('symbol', 'NIFTYFUT')} @ {raw_snapshot.get('fut_ltp')} | Groww Watch: {default_opt}"
        ).strip()
        tape_read = str(
            parsed.get("order_flow_read")
            or parsed.get("tape_read")
            or parsed.get("text")
            or f"3m tape update at {raw_snapshot.get('ts_ist', '')}: VWAP {raw_snapshot.get('vwap')}."
        ).strip()
        raw_tools = parsed.get("tools_used") if isinstance(parsed.get("tools_used"), list) else parsed.get("tool_calls")
        tool_calls = list(raw_tools) if isinstance(raw_tools, list) else ["mcp:groww_raw_tick"]

        trade_state_changed = False
        if "active_trade" in parsed:
            at_val = parsed.get("active_trade")
            self._active_trade = dict(at_val) if isinstance(at_val, dict) else None
            trade_state_changed = True
        else:
            inferred = infer_active_trade_from_messages(
                [{"role": "assistant", "msg_kind": "action_call", "content_md": action_call}]
            )
            if action_call.upper().startswith("DO EXIT"):
                self._active_trade = None
                trade_state_changed = True
            elif inferred is not None:
                self._active_trade = inferred
                trade_state_changed = True

        setup_changed = bool(parsed.get("setup_changed"))
        raw_card = parsed.get("card")
        card_to_attach: dict[str, Any] | None = None
        if setup_changed and isinstance(raw_card, dict):
            card_to_attach = dict(raw_card)
            # Ensure all required visual Order-Flow Card keys and honest data source type are present
            for field in REQUIRED_CARD_FIELDS:
                card_to_attach.setdefault(field, "")
            card_to_attach.setdefault(
                "data_source_type",
                raw_snapshot.get("order_flow_data_type", "snapshot_proxy"),
            )

        if parsed.get("setup_signature"):
            self._last_setup_signature = str(parsed["setup_signature"])

        msg1 = self.db.add_message(
            bot_id="nifty",
            role="assistant",
            msg_kind="action_call",
            content_md=action_call,
            provider_used=turn["provider_used"],
            tool_calls=[],
            card_json=None,
        )
        msg2 = self.db.add_message(
            bot_id="nifty",
            role="assistant",
            msg_kind="tape_card",
            content_md=tape_read,
            provider_used=turn["provider_used"],
            tool_calls=tool_calls,
            card_json=card_to_attach,
        )
        if trade_state_changed:
            self.db.set_state("nifty_active_trade", self._active_trade)

        if self.sse_hub is not None:
            self.sse_hub.publish("message_created", {"bot_id": "nifty", "message": msg1})
            self.sse_hub.publish("message_created", {"bot_id": "nifty", "message": msg2})
            if tool_calls:
                self.sse_hub.publish("tool_call", {"bot_id": "nifty", "tool_calls": tool_calls})

        if setup_changed:
            send_toast(title="Nifty Bot — Setup Change", message=action_call[:160])

        return {
            "messages": [msg1, msg2],
            "provider_used": turn["provider_used"],
            "state": turn["state"],
            "failover_notice": turn["failover_notice"],
            "safety_banners": banners,
            "raw_snapshot": raw_snapshot,
        }

    def handle_chat(self, bot_id: str, message: str) -> dict[str, Any]:
        """Interactive Q&A with Chief of Staff or any specialist/custom bot."""
        bot = self.db.get_bot(bot_id)
        if bot is None:
            raise KeyError(f"Bot {bot_id!r} not found.")
        cleaned = (message or "").strip() if isinstance(message, str) else ""
        if not cleaned:
            raise ValueError("Message cannot be empty.")

        user_msg = self.db.add_message(
            bot_id=bot_id,
            role="user",
            msg_kind="chat",
            content_md=cleaned,
        )
        if self.sse_hub is not None:
            self.sse_hub.publish("message_created", {"bot_id": bot_id, "message": user_msg})

        playbook_md = self.get_playbook(bot_id)["content"]
        recent_turns = self.db.get_recent_turns(bot_id, limit=RECENT_TURNS_WINDOW)
        prompt = cleaned
        consulted_tools: list[str] = []
        if bot_id == "cos":
            context_blocks: list[str] = [f"User question: {cleaned}"]
            latest_tick = self.db.get_latest_tick_snapshot()
            if latest_tick:
                context_blocks.append(f"Latest raw desk tick: {json.dumps(latest_tick, default=str)}")

            # Consult relevant specialist bots so Chief of Staff synthesizes real specialist output
            low = cleaned.lower()
            specialists_to_consult: list[tuple[str, str]] = []
            if any(k in low for k in ("brief", "status", "desk", "nifty", "trade", "long", "short", "wall")):
                specialists_to_consult.append(("nifty", "bot:nifty_bot"))
            if any(k in low for k in ("brief", "news", "rbi", "macro", "global", "vix", "shock")):
                specialists_to_consult.append(("macro", "bot:macro_bot"))
            if any(k in low for k in ("bank", "bnf", "sensex", "hdfc", "icici")):
                specialists_to_consult.append(("bnf", "bot:bnf_bot"))
            if any(k in low for k in ("risk", "journal", "pnl", "p&l", "loss", "coach", "tilt")):
                specialists_to_consult.append(("coach", "bot:coach_bot"))

            for spec_id, pill_name in specialists_to_consult:
                spec_bot = self.db.get_bot(spec_id)
                if not spec_bot:
                    continue
                try:
                    spec_pb = self.get_playbook(spec_id)["content"]
                    spec_turns = self.db.get_recent_turns(spec_id, limit=4)
                    spec_res = self.router.run_turn(
                        bot_id=spec_id,
                        playbook_md=spec_pb,
                        recent_turns=spec_turns,
                        user_prompt=f"Chief of Staff consultation: {cleaned}",
                        preferred_cli=spec_bot["preferred_cli"],
                    )
                    spec_parsed = spec_res["parsed"] if isinstance(spec_res["parsed"], dict) else {}
                    spec_text = str(spec_parsed.get("text") or spec_res["raw_text"] or "").strip()
                    if spec_text:
                        context_blocks.append(f"[{spec_bot['name']}]: {spec_text}")
                        consulted_tools.append(pill_name)
                except Exception:
                    pass

            # Attach read-only MCP summaries (Global Pulse & Journal with live P&L offset)
            pulse = mcp_news_web.get_global_pulse(demo=self.demo)
            journal_sum = mcp_journal.get_journal_summary(db_path=self.db.db_path, include_benchmark=True)
            journal_sum["starting_pnl_offset_pts"] = self.daily_pnl_pts
            journal_sum["effective_daily_pnl_pts"] = round(
                self.daily_pnl_pts + float(journal_sum.get("today_net_pts", 0.0)),
                2,
            )
            context_blocks.append(f"Global Pulse (display-only): {json.dumps(pulse, default=str)}")
            context_blocks.append(f"Journal summary: {json.dumps(journal_sum, default=str)}")
            prompt = "\n\n".join(context_blocks)

        turn = self.router.run_turn(
            bot_id=bot_id,
            playbook_md=playbook_md,
            recent_turns=recent_turns,
            user_prompt=prompt,
            preferred_cli=bot["preferred_cli"],
            response_schema="chat",
        )

        if turn["failover_notice"] and self.sse_hub is not None:
            self.sse_hub.publish(
                "failover_notice",
                {
                    "provider_used": turn["provider_used"],
                    "state": turn["state"],
                    "notice": turn["failover_notice"],
                    "resets_at": turn["resets_at"],
                },
            )

        parsed = turn["parsed"] if isinstance(turn["parsed"], dict) else {}
        reply_text = str(
            parsed.get("text")
            or parsed.get("action_call")
            or turn["raw_text"]
            or "No response from local CLI."
        ).strip()
        parsed_tools = (
            parsed.get("tools_used")
            if isinstance(parsed.get("tools_used"), list)
            else parsed.get("tool_calls")
        )
        tool_calls: list[str] = list(consulted_tools)
        if isinstance(parsed_tools, list):
            for t in parsed_tools:
                if t not in tool_calls:
                    tool_calls.append(t)
        if not tool_calls:
            tool_calls = [f"playbook:{os.path.basename(bot['persona_md_path'])}"]

        bot_msg = self.db.add_message(
            bot_id=bot_id,
            role="assistant",
            msg_kind="chat",
            content_md=reply_text,
            provider_used=turn["provider_used"],
            tool_calls=tool_calls,
            card_json=parsed.get("card") if isinstance(parsed.get("card"), dict) else None,
        )

        if self.sse_hub is not None:
            if tool_calls:
                self.sse_hub.publish("tool_call", {"bot_id": bot_id, "tool_calls": tool_calls})
            self.sse_hub.publish("message_created", {"bot_id": bot_id, "message": bot_msg})

        return {
            "user_message": user_msg,
            "bot_message": bot_msg,
            "provider_used": turn["provider_used"],
            "state": turn["state"],
            "failover_notice": turn["failover_notice"],
        }
