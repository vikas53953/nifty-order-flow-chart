# Local Multi-Bot AI Trading Desk — Locked Specification & DoD (Phase 2)

Version: 2.0 · Date: 2026-12-13 (IST) · Scope: Phase 2 (Locked Component Specs + Red-Proof Acceptance Tests before Phase 3 Build)

Approved Blueprint: `~/memory/chief_f6de5a/files/nifty/trading_desk_master_architecture.html` (Phase 0 + Phase 1 approved by Vikas).

Fact Labels:
- **CONFIRMED** = verified directly in code, repo files, or test output.
- **REPORTED** = stated by a prior session or user decision.
- **UNVERIFIED** = not yet built or awaiting Phase 3 / Windows 11 PC verification.

---

## 1. Mission & Core Principle (Pure AI-First)

Build Vikas's private, local Multi-Bot AI Trading Desk on Windows 11 (`http://127.0.0.1:8787`, standalone Edge/Chrome `--app` window + normal browser).

1. **Zero if-else trade rules.** Python never decides `DO LONG`, `DO SHORT`, or `DO WAIT`.
2. **Zero Python wake-gate rules.** Every 3-minute raw market tick goes straight to the local AI brain.
3. **Automatic local CLI failover.** Primary `claude` CLI -> fallback `codex` CLI -> overflow `gemini` CLI, using Vikas's unmodified local CLIs.
4. **Editable playbook.** The AI reads `desk/playbooks/nifty.md` + rolling session memory on every turn (targeting the Dec 9-11 benchmark: **CONFIRMED** 8 trades, `+211.4` net pts).
5. **Read-only hard guardrail.** Zero broker login, zero broker keys, and zero order placement/modify/cancel code anywhere in `desk/`.

---

## 2. Hard Boundaries (Must Hold on Every PR)

| # | Boundary | Requirement |
|---|---|---|
| 1 | **Pure AI-First** | Python fetches raw 3m data only. Every 3m tick reaches the AI router with zero wake-gate suppression. |
| 2 | **Read-Only Safety** | Zero broker execution keys or order APIs (`place_order`, `modify_order`, `cancel_order`) anywhere under `desk/`. |
| 3 | **Non-Blocking Banners** | Daily P&L `<= -60.0 pts` or stale feed shows a hard warning banner without censoring AI reasoning. |
| 4 | **Loopback Only** | Server binds strictly to `127.0.0.1:8787` (never `0.0.0.0`). Requires per-boot random bearer token + trusted `Host`/`Origin`/`Sec-Fetch-Site` checks. |
| 5 | **Unmodified CLIs** | Spawns standard `claude`, `codex`, and `gemini` CLI binaries via subprocess pipes. |
| 6 | **Display-Only Global Pulse** | Nasdaq futures, India VIX, and USD/INR have `veto_weight = 0`. |
| 7 | **Backward Compatibility** | All 43 existing `engine/` tests and all 36 Sprint 1 Vitest tests stay 100% green. |

---

## 3. Locked Folder & Module Tree (Phase 3 Build Target)

```text
desk/
├── SPEC.md                          # This locked specification & DoD (Phase 2)
├── test_desk_locked.py              # Locked red-proof acceptance tests DSK-01..DSK-16 (Phase 2)
├── windows/
│   ├── Start-TradingDesk.bat        # Starts 127.0.0.1:8787 daemon + Edge/Chrome --app window
│   ├── Stop-TradingDesk.bat         # Cleanly stops daemon + child MCP processes
│   └── toast_notifier.py            # Windows Toast notifications (safe no-op on Linux)
├── backend/
│   ├── __init__.py
│   ├── main.py                      # Local HTTP/FastAPI server (127.0.0.1:8787) + desktop launcher
│   ├── scheduler.py                 # 3-min raw-data loop (09:15-15:30 IST, ZERO trade/wake rules)
│   ├── cli_router.py                # Claude -> Codex -> Gemini failover + resetsAt recovery
│   ├── orchestrator.py              # Chief of Staff + Specialist bots + 2-message/card formatter
│   ├── sse_hub.py                   # Server-Sent Events (/api/stream) real-time publisher
│   ├── db.py                        # SQLite (WAL mode) + append-only live_metrics_log.jsonl
│   └── security.py                  # Loopback bind guard, per-boot bearer token, read-only banners
├── mcp_servers/
│   ├── __init__.py
│   ├── mcp_market_data.py           # Raw Groww futures/OC, Yahoo Spot, VWAP/SD, Top-10 breadth
│   ├── mcp_news_web.py              # Live financial news + display-only Global Pulse
│   └── mcp_journal.py               # SQLite trade journal + Dec 9-11 (+211.4 pts) queries
├── playbooks/
│   ├── nifty.md                     # Vikas's editable Nifty playbook (read on every AI turn)
│   ├── chief_of_staff.md            # Orchestrator persona & 2-message alert format rules
│   └── bots/                        # Editable Markdown personas for Specialist & Custom bots
└── frontend/
    └── index.html                   # 3-column Multi-Bot Desk UI (SSE, Drawer, +New Bot modal)
```

---

## 4. Locked Component Specifications

### 4.1 Layer 1 — Raw 3-Minute Sensor Fetcher (`scheduler.py`, `mcp_market_data.py`)
- Runs every 180 seconds during NSE hours (`09:15`–`15:30 IST`) or on demand (`POST /api/tick`).
- Fetches raw market snapshot:
  - `ts_ist`, `feed_fresh`, `symbol` (NIFTY futures, never spot for chart bias), `fut_ltp`, `spot_ltp`, `basis`
  - `vwap`, `sd_bands`, `dpoc`, `prior_levels`
  - Groww option chain: `atm_pcr`, `call_wall`, `put_wall`, 1-strike ITM `ce` and `pe` (`contract`, `ltp`, `lot_cost`, `delta`, `iv`, `theta`)
  - `top10_breadth` (heavyweight count green/red)
- Contains **zero** trade rules and **zero** wake-gate filters. Every tick is persisted (`tick_snapshots` + `live_metrics_log.jsonl`) and sent directly to the AI router.

### 4.2 Layer 2 — Local CLI Failover Router (`cli_router.py`)
| State | Trigger | Runtime Command & Behavior | Context & UI |
|---|---|---|---|
| `CLAUDE_PRIMARY` | Default on every 3m tick and chat | `claude -p --output-format stream-json --resume <id> --strict-mcp-config`; parses `rate_limit_event` every turn | Persists `cli_session_id` + last 6 turns in SQLite |
| `CODEX_FALLBACK` | Claude returns `rejected` / `429` / timeout `> 45s` / error / missing binary | `codex exec --json` with compact handoff prompt (`nifty.md` + last 6 turns + raw tick JSON) | Logs `provider_quota_events`; emits `failover_notice` badge with Claude `resetsAt` |
| `GEMINI_OVERFLOW` | Both Claude and Codex return `429` / error | `gemini -p` with same compact handoff prompt + MCP tools | Zero dropped 3m bars; logs quota event + `failover_notice` |
| `AUTO_RECOVERY` | Clock passes Claude `resets_at` | Next tick probes Claude Primary with a fresh session seeded from last 6 SQLite turns | Returns seamlessly to `CLAUDE_PRIMARY` with zero user action |

### 4.3 Layer 3 — Chief of Staff, Specialist Bots & `+ New Bot` Registry (`orchestrator.py`)
- Ships with 5 default bots:
  1. `cos` — **Chief of Staff** (Orchestrator, `claude`, `active_loop_sec=0`)
  2. `nifty` — **Nifty Bot** (3m Live Futures & Options, `claude`, `active_loop_sec=180`)
  3. `bnf` — **Bank Nifty / Sensex** (Banking & Cross-Index, `codex`, `active_loop_sec=0`)
  4. `macro` — **Global & Macro Bot** (Nasdaq, VIX, RBI & News, `gemini`, `active_loop_sec=0`)
  5. `coach` — **Risk & Journal Coach** (P&L Audit & Tilt Guard, `claude`, `active_loop_sec=0`)
- Chief of Staff dynamically answers or delegates to specialist bots and records consulted bots/MCP tools in `tool_calls_json`.
- **2-Message Live Stream (Nifty Bot):**
  - **Message 1 (`msg_kind: "action_call"`)**: Action call ONLY (`DO LONG`, `DO SHORT`, `DO HOLD`, `SCALE OUT`, `MOVE STOP TO BE`, `DO EXIT`, or `DO WAIT` with Entry/SL/T1/R:R) + exact Groww 1-strike ITM CE/PE contract, live premium, and lot cost.
  - **Message 2 (`msg_kind: "tape_card"`)**: Supporting tape read + `tool_calls_json` pills + `provider_used`.
  - **Visual Order-Flow Card (`card_json`)**: Attached on Message 2 **ONLY** when setup changes. Required fields: `setup`, `action`, `groww_option`, `absorption`, `exhaustion`, `delta_flip`, `trapped_traders`, `flow`, `day_bias`, `plan`, `context`, `direction`. On unchanged ticks (including repeated `DO WAIT`), both text messages still post visibly with `card_json: null`.
- **`+ New Bot` Registry:** `POST /api/bots` creates a custom bot in SQLite `bots` + `desk/playbooks/bots/<slug>.md` with zero code edits. Rejects blank name, invalid CLI, or unsafe slug with `400`.

### 4.4 Layer 4 — Multi-Bot Desk UI, Collapsible Right Drawer & Windows Launcher
- **3-Column UI (`GET /`):**
  - Top bar: `Vikas AI Trading Desk`, `READ-ONLY` badge, active CLI health, NIFTY futures LTP, Day P&L, safety banners.
  - Left sidebar: Multi-Bot switcher, `+ New Bot` modal, CLI Failover Health panel.
  - Center pane: 2-message live stream, Order-Flow Card, live tool-call pills, chat composer.
  - Collapsible Right Desk Drawer with 5 tabs: `Live Tape`, `Groww CE/PE`, `Playbook` (editable `nifty.md`), `Journal` (Dec 9-11 benchmark + today), `Failover`.
- **SSE Real-Time Stream (`GET /api/stream`):** `text/event-stream` pushing `tick_snapshot`, `message_created`, `tool_call`, `failover_notice`, and `safety_banner` events with zero polling.
- **Windows Launcher (`desk/windows/`):**
  - `Start-TradingDesk.bat` starts `127.0.0.1:8787` and launches `msedge --app=http://127.0.0.1:8787/?token=<boot_token>` (falls back to Chrome `--app`, then default browser).
  - `Stop-TradingDesk.bat` cleanly stops daemon + child MCP processes.
  - `toast_notifier.py` sends native Windows Toast notifications (safe no-op on Linux).

---

## 5. Locked SQLite (WAL) & JSONL Schema (`desk/backend/db.py`)

SQLite opens with `PRAGMA journal_mode=WAL;` and creates these 4 tables:

```sql
CREATE TABLE bots (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  persona_md_path TEXT NOT NULL,
  preferred_cli TEXT DEFAULT 'claude',
  mcp_servers_json TEXT NOT NULL,
  cli_session_id TEXT,
  active_loop_sec INTEGER DEFAULT 0
);

CREATE TABLE messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  bot_id TEXT NOT NULL,
  role TEXT NOT NULL,
  msg_kind TEXT NOT NULL,
  provider_used TEXT,
  tool_calls_json TEXT,
  content_md TEXT NOT NULL,
  card_json TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE tick_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts_ist TEXT NOT NULL,
  fut_ltp REAL,
  spot_ltp REAL,
  vwap REAL,
  call_wall INTEGER,
  put_wall INTEGER,
  ce_contract TEXT,
  ce_ltp REAL,
  pe_contract TEXT,
  pe_ltp REAL,
  raw_json TEXT NOT NULL
);

CREATE TABLE provider_quota_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  provider TEXT NOT NULL,
  status TEXT NOT NULL,
  resets_at TEXT,
  recorded_at TEXT NOT NULL
);
```

Every raw tick snapshot is also appended atomically to `live_metrics_log.jsonl`.

---

## 6. Locked HTTP & SSE API Contracts

All `/api/*` endpoints require `Authorization: Bearer <boot_token>` (or `?token=<boot_token>` for SSE `EventSource`), trusted loopback `Host` (`127.0.0.1` / `localhost`), and same-origin `Origin` / `Sec-Fetch-Site`.

| Method & Path | Purpose | Status Codes |
|---|---|---|
| `GET /` | Multi-Bot Desk UI HTML shell | `200` |
| `GET /api/health` | Loopback daemon health, active CLI, read-only status | `200`, `401`, `403` |
| `GET /api/bots` | List all default + custom bots | `200`, `401`, `403` |
| `POST /api/bots` | Create custom bot (`name`, `role`, `preferred_cli`, `mcp_servers`, `active_loop_sec`) | `201`/`200`, `400`, `401`, `403` |
| `DELETE /api/bots/{bot_id}` | Remove custom bot (cannot delete default `cos`/`nifty`) | `200`, `400`, `404` |
| `GET /api/bots/{bot_id}/messages` | Chronological bot message feed (`limit`, `since_id`) | `200`, `404` |
| `POST /api/bots/{bot_id}/chat` | Interactive Q&A; returns `user_message` + `bot_message` with `tool_calls_json` | `200`, `400`, `404` |
| `POST /api/tick` | Run one 3m raw sensor fetch -> AI turn -> 2-message emission + SSE broadcast | `200`, `401`, `403` |
| `GET /api/playbook/{bot_id}` | Read editable Markdown playbook (`nifty.md` or bot persona) | `200`, `404` |
| `PUT /api/playbook/{bot_id}` | Save updated Markdown playbook (active on next AI turn) | `200`, `400`, `404` |
| `GET /api/stream` | Real-time Server-Sent Events (`text/event-stream`) | `200`, `401`, `403` |

---

## 7. Locked Acceptance Criteria & Test Matrix (`desk/test_desk_locked.py`)

| AC ID | Plain-English Acceptance Criterion | Locked Test Method | Phase 2 Status |
|---|---|---|---|
| **DSK-01** | 3m raw sensor fetch returns all raw fields, applies ZERO if-else trade/wake rules, sends every tick (including quiet) to AI, and logs to SQLite + JSONL. | `TestPureAIFirstScheduler.test_dsk01_raw_3m_fetch_has_zero_trade_or_wake_rules_and_logs_every_tick` | **CONFIRMED** (red proof) |
| **DSK-02** | CLI router runs `claude` primary (`--resume`), fails over on 429/rate_limit/timeout to `codex` then `gemini` with last 6 turns + `nifty.md` + raw tick JSON, logging quota events. | `TestCLIFailoverRouter.test_dsk02_claude_to_codex_to_gemini_failover_with_context_handoff` | **CONFIRMED** (red proof) |
| **DSK-03** | CLI router stays on fallback before `resets_at` and automatically probes & recovers to `CLAUDE_PRIMARY` once clock passes `resets_at`. | `TestCLIFailoverRouter.test_dsk03_auto_recovery_to_claude_primary_after_resets_at` | **CONFIRMED** (red proof) |
| **DSK-04** | Editing `nifty.md` via playbook API immediately guides the next AI turn; rolling session memory (`cli_session_id` + messages) survives server restart. | `TestPlaybookAndMemory.test_dsk04_editable_nifty_playbook_and_rolling_memory_persistence` | **CONFIRMED** (red proof) |
| **DSK-05** | Default 5 bots (`cos`, `nifty`, `bnf`, `macro`, `coach`) load on startup; Chief of Staff delegates to specialist bots and emits `tool_calls_json`. | `TestMultiBotRegistryAndOrchestrator.test_dsk05_chief_of_staff_and_default_specialists_delegate_with_tool_pills` | **CONFIRMED** (red proof) |
| **DSK-06** | `+ New Bot` API creates custom bot in SQLite + `desk/playbooks/bots/<slug>.md`, enables chat, persists across restart, and rejects invalid input (`400`). | `TestMultiBotRegistryAndOrchestrator.test_dsk06_new_bot_crud_persists_markdown_and_validates_inputs` | **CONFIRMED** (red proof) |
| **DSK-07** | Every 3m Nifty tick emits 2 separate messages: Message 1 (`action_call` + Groww 1-strike ITM CE/PE) and Message 2 (`tape_card`); quiet `DO WAIT` is never silent. | `TestLiveStreamAndOrderFlowCard.test_dsk07_tick_emits_two_messages_with_groww_option_and_never_silent` | **CONFIRMED** (red proof) |
| **DSK-08** | Setup change attaches complete visual Order-Flow Card (`card_json`) on Message 2; unchanged next tick posts 2 text messages with `card_json: null`. | `TestLiveStreamAndOrderFlowCard.test_dsk08_setup_change_attaches_order_flow_card_and_unchanged_omits_it` | **CONFIRMED** (red proof) |
| **DSK-09** | Interactive Q&A stores user + bot messages, returns `provider_used` + `tool_calls_json` pills, rejects empty message (`400`) and unknown bot (`404`). | `TestInteractiveQAAndMCPTools.test_dsk09_interactive_qa_returns_live_tool_pills_and_validates_requests` | **CONFIRMED** (red proof) |
| **DSK-10** | On-demand MCP tools (`mcp_market_data`, `mcp_news_web`, `mcp_journal`) return structured read-only data; Global Pulse has `veto_weight: 0`; journal returns Dec 9-11 `+211.4` pts. | `TestInteractiveQAAndMCPTools.test_dsk10_mcp_servers_expose_read_only_market_news_and_journal_tools` | **CONFIRMED** (red proof) |
| **DSK-11** | SQLite database opens in `WAL` mode with exact 4 locked tables (`bots`, `messages`, `tick_snapshots`, `provider_quota_events`) and dual-writes `live_metrics_log.jsonl`. | `TestPersistenceAndSSE.test_dsk11_sqlite_wal_schema_and_jsonl_append` | **CONFIRMED** (red proof) |
| **DSK-12** | `GET /api/stream` serves `text/event-stream` and pushes live `tick_snapshot`, `message_created`, `tool_call`, `failover_notice`, and `safety_banner` SSE events. | `TestPersistenceAndSSE.test_dsk12_sse_stream_pushes_real_time_events` | **CONFIRMED** (red proof) |
| **DSK-13** | Server binds strictly to `127.0.0.1` (rejects `0.0.0.0`), enforces per-boot bearer token (`401`/`403`), and blocks untrusted `Host` / cross-origin `Origin` / `Sec-Fetch-Site: cross-site` (`403`). | `TestSecurityAndReadOnlyGuardrail.test_dsk13_loopback_bind_bearer_token_and_origin_host_guards` | **CONFIRMED** (red proof) |
| **DSK-14** | Zero broker execution code exists anywhere under `desk/`; `-60 pt` daily P&L and stale feed emit non-blocking `safety_banner` warnings without suppressing AI reasoning. | `TestSecurityAndReadOnlyGuardrail.test_dsk14_read_only_zero_broker_execution_and_non_blocking_banners` | **CONFIRMED** (red proof) |
| **DSK-15** | `GET /` serves the 3-column Multi-Bot Desk UI with left bot sidebar, `+ New Bot` modal, 2-message stream, composer, `READ-ONLY` badge, SSE hook, and collapsible Right Drawer (5 tabs). | `TestUIShellAndWindowsLauncher.test_dsk15_ui_shell_has_sidebar_stream_drawer_tabs_and_new_bot_modal` | **CONFIRMED** (red proof) |
| **DSK-16** | `Start-TradingDesk.bat`, `Stop-TradingDesk.bat`, `launch_desktop_app()` (`msedge`/`chrome --app` + browser fallback), and `toast_notifier.py` (Linux-safe) match contract. | `TestUIShellAndWindowsLauncher.test_dsk16_windows_bat_launchers_app_mode_and_toast_notifier` | **CONFIRMED** (red proof) |

---

## 8. Definition of Done (Pipeline Gate)

| # | Gate | Exit Proof | Status |
|---|---|---|---|
| 1 | **Phase 0 + Phase 1 approved** | Vikas approved `trading_desk_master_architecture.html`. | **CONFIRMED** |
| 2 | **Phase 2 locked specs written** | `desk/SPEC.md` covers every approved component and boundary. | **CONFIRMED** |
| 3 | **Phase 2 red proof verified** | `DESK_STRICT=1 python3 -m unittest desk/test_desk_locked.py -v` runs all 16 tests and fails 16/16 before Phase 3 code exists. | **CONFIRMED** |
| 4 | **Existing CI stays 100% green** | `python3 -m unittest desk/test_desk_locked.py -v` (expected failures), 43 `engine/` tests, 36 Sprint 1 Vitest tests, and GitHub CI `verify` all pass. | **CONFIRMED** |
| 5 | **Phase 3 build turns all 16 locked tests green** | Remove `@locked_red_proof` `expectedFailure` wrapper in Phase 3; 16/16 `desk/` tests + 43 `engine/` + 36 Vitest pass. | **UNVERIFIED** (Phase 3) |
| 6 | **Independent browser/UI verification** | Headless Chrome E2E + recording/screenshots attached on Phase 3 PR. | **UNVERIFIED** (Phase 3) |
| 7 | **Vikas's Windows 11 PC verification** | All 7 steps in Section 9 pass on Vikas's PC during a live paper-mode NSE session (`09:15`–`15:30 IST`). | **UNVERIFIED** (after Phase 3) |

---

## 9. Vikas's Windows 11 PC Verification Script (Runs After Phase 3)

| # | Action | Required Result |
|---|---|---|
| 1 | Double-click `desk/windows/Start-TradingDesk.bat`. | Opens frameless Edge/Chrome `--app` window (`Vikas AI Trading Desk`, `READ-ONLY` badge, `127.0.0.1:8787`). |
| 2 | Wait for a 3-minute Nifty Bot tick (or trigger test tick). | Message 1 shows action call + Groww 1-strike ITM CE/PE; Message 2 shows tape read + live tool pills + visual Order-Flow Card on setup change. |
| 3 | Receive next unchanged 3-minute tick. | Two new text messages arrive via SSE with zero duplicate Order-Flow Card spam. |
| 4 | Ask Chief of Staff a live question in chat. | Chief of Staff consults specialist bot(s), displays tool pills, and answers clearly. |
| 5 | Open Right Desk Drawer -> `Playbook` tab, edit one line in `nifty.md`, and save. | Next 3-minute tick reflects the updated rule with zero code edit or restart. |
| 6 | Click `+ New Bot`, create a custom specialist bot, and chat with it. | Bot appears in sidebar, persists to SQLite + Markdown, and survives restart. |
| 7 | Double-click `desk/windows/Stop-TradingDesk.bat`. | Local daemon and child MCP processes exit cleanly. |
