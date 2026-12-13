# NiftyBot Definition of Done (DoD) and Architecture

Version: 1.0 · Date: 2026-12-13 (IST) · Scope: Step 1 (Architecture + Acceptance Criteria + Locked Red-Proof Tests)

Labels:
- **CONFIRMED** = directly verified in code or test output.
- **REPORTED** = stated by a prior session or user feedback.
- **UNVERIFIED** = not yet built or awaiting Step 2 / PC verification.

---

## 1. Why We Are Building NiftyBot

Right now, `engine/web_ui.py` renders a static dashboard of 9 edge cards and tables. Vikas wants an **interactive Nifty order-flow agent ("NiftyBot")** — like a focused Grok chat window — that:
1. Talks to him every 3 minutes in a live chat stream (exact action call + short order-flow read + visual card only when the setup changes).
2. Lets him ask follow-up Nifty questions right inside the same chat window using his existing local CLI subscription (`claude`, `codex`, or `gemini`) grounded in live v4 engine state.
3. Tucks the 9 v4 edge cards, Groww CE/PE card, manual trade controls, and trade journal into a clean, collapsible side drawer.
4. Opens both in a normal browser (`http://127.0.0.1:8765`) **and** as a standalone Windows Desktop App window via Edge/Chrome `--app` mode.

---

## 2. Hard Boundaries (Must Hold on Every PR)

1. **Read-only execution safety**: No broker login, no order placement, modification, or cancellation code.
2. **Zero external Python dependencies**: Pure Python 3.10+ stdlib (`http.server`, `subprocess`, `json`, `unittest`).
3. **Zero AI cost on quiet ticks**: Local CLI (`claude` / `codex` / `gemini`) is invoked ONLY on setup changes or when Vikas sends a chat question — never on repeated quiet `DO WAIT` ticks.
4. **Loopback security preserved**: `127.0.0.1` only; untrusted `Host`, cross-origin `Origin`, and `Sec-Fetch-Site: cross-site` requests return HTTP 403 on all `/api/*` endpoints including `/api/chat`.
5. **Backward compatibility**: All 32 existing `engine/` tests (`test_app.py`, `test_live_engine.py`) and all 36 Sprint 1 Vitest tests remain 100% green.

---

## 3. Architecture Overview

```
+------------------------------------------------------------------------+
| COMPACT LIVE HEADER                                                    |
| [NiftyBot v4] NIFTY26DECFUT 26,018.5 | [DO LONG] | AI: claude          |
| [Refresh Live] [Demo Tick] [Test Alert] [Drawer: 9 Edges & Journal]    |
+---------------------------------------------------+--------------------+
| PRIMARY PANE: LIVE BOT CHAT STREAM                | COLLAPSIBLE DRAWER |
|                                                   | (closed by default)|
|  [09:24 AM IST] NiftyBot (Message 1 — Action)     | - All 9 v4 Edges   |
|  DO LONG | Entry 26,018.5 | SL 25,988.5 | T1 ...  | - Groww CE/PE Card |
|  Groww: NIFTY 15 Dec 25900 Call @ 148.5 (Lot ...) | - Manual Trade     |
|                                                   |   Controls         |
|  [09:24 AM IST] NiftyBot (Message 2 — Read)       | - Trade Journal    |
|  Day: TREND_UP | VWAP +46.1 | Breadth 8/10 ...    |   & KPIs           |
|  +---------------------------------------------+  |                    |
|  | VISUAL ORDER-FLOW CARD (setup change only)  |  |                    |
|  | Absorption | Exhaustion | Delta Flip | Flow |  |                    |
|  | Trapped Traders | Day Bias | Plan | Context |  |                    |
|  +---------------------------------------------+  |                    |
|                                                   |                    |
|  [09:25 AM IST] Vikas                             |                    |
|  Why did we skip the 26100 wall?                  |                    |
|                                                   |                    |
|  [09:25 AM IST] NiftyBot (CLI Q&A Reply)          |                    |
|  Call writers are covering at 26,100 (-820 3m)... |                    |
+---------------------------------------------------+--------------------+
| CHAT COMPOSER: [Ask NiftyBot about live tape, walls, trade...] [Send]  |
+------------------------------------------------------------------------+
```

### Module Responsibilities (Step 2 Build Plan)

| File | Responsibility |
|---|---|
| `engine/web_ui.py` | Chat-first UI shell (`#chat-feed`, `#chat-input`, `#chat-send`, `#drawer-toggle`, `#side-drawer`), `GET /api/chat` & `POST /api/chat`, 2-message tick emission, visual order-flow card builder, JSONL chat history persistence (`chat_history_file`). |
| `engine/claude_bridge.py` | Add `answer_user_question(question, payload, action_call, recent_messages=..., config=..., runner=...)` routing to `claude --print`, `codex exec -`, or `gemini --prompt`, with deterministic v4 fallback. |
| `engine/nifty_watch.py` | Add `--app` CLI flag and `launch_desktop_app(url, ...)` launching Edge (`msedge`) or Chrome (`chrome` / `google-chrome`) with `--app=<url>`, falling back to `webbrowser.open(url)`. |
| `start-engine.bat` | Add `start-engine.bat app` mode (standalone Windows desktop app window) alongside default GUI, `demo`, `cli`, and `once`. |

---

## 4. API and Data Contracts

### 4.1 `GET /api/chat`
- Query params: optional `limit` (default `200`, capped) and `since_id` (returns only messages after that message ID).
- Response (`200 OK`):
  ```json
  {
    "ok": true,
    "messages": [
      {
        "id": "msg-0001",
        "ts_ist": "09:24:00 AM IST",
        "role": "assistant",
        "kind": "action_call",
        "text": "[09:24 AM IST] DO LONG | Entry 26,018.5 | SL 25,988.5 | T1 26,066.5 | NIFTY 15 Dec 25900 Call @ 148.5 ...",
        "setup_changed": true,
        "card": null,
        "meta": {"action": "DO LONG", "signature": "DO LONG|LONG|v4_sfp"}
      }
    ],
    "total": 1
  }
  ```

### 4.2 `POST /api/chat`
- Request body: `{"message": "Where is the nearest put wall?", "provider": "claude"}` (`provider` optional; defaults to `ctx.bridge_cfg.provider`).
- Validation: empty or whitespace-only `message` returns `400 Bad Request`.
- Response (`200 OK`):
  ```json
  {
    "ok": true,
    "user_message": {"id": "msg-0003", "role": "user", "kind": "user_question", "text": "..."},
    "bot_message": {
      "id": "msg-0004",
      "role": "assistant",
      "kind": "bot_reply",
      "text": "...",
      "meta": {"provider": "claude", "used_ai": true, "fallback_reason": null}
    }
  }
  ```

### 4.3 3-Minute Tick Emission Rules
On every `ctx.refresh()` / `POST /api/tick`, NiftyBot appends **2 separate assistant messages**:
1. **Message 1 (`kind: "action_call"`)**: 1-line action call (`DO LONG` / `DO SHORT` / `DO HOLD` / `SCALE OUT` / `MOVE STOP TO BE` / `DO EXIT` / `DO CHECK` / `DO WAIT`) + Groww 1-strike ITM CE/PE strike.
2. **Message 2 (`kind: "order_flow_read"`)**: Short plain-English order-flow read.
   - When `setup_changed == True`: `card` is populated with structured order-flow card fields (`action`, `groww_option`, `absorption`, `exhaustion`, `delta_flip`, `trapped_traders`, `flow`, `day_bias`, `plan`, `context`, `direction`).
   - When `setup_changed == False` (including repeated `DO WAIT` ticks): `card` is `null` (text-only update, never silent, zero card spam).

### 4.4 Chat History Persistence
- `DashboardContext` accepts `chat_history_file` (default `engine/chat_history.jsonl`).
- Every emitted bot message and user/reply Q&A message is appended atomically as a JSON line.
- On startup, existing messages are reloaded in chronological order so browser refresh or server restart preserves the session conversation.

---

## 5. Acceptance Criteria and Locked Test Matrix (`engine/test_niftybot_locked.py`)

| AC ID | Plain-English Acceptance Criterion | Locked Test | Status at Lock Time |
|---|---|---|---|
| **AC-01** | `GET /api/chat` returns chronological chat feed and supports `since_id` + `limit` filtering. | `TestChatFeedAPIContract.test_get_chat_returns_chronological_feed_and_supports_since_id` | **CONFIRMED** (red proof) |
| **AC-02** | `POST /api/chat` stores user question, answers from live v4 state, and returns both `user_message` and `bot_message`. | `TestChatFeedAPIContract.test_post_chat_user_message_appends_user_and_bot_reply` | **CONFIRMED** (red proof) |
| **AC-03** | `/api/chat` rejects empty messages (`400`) and blocks untrusted `Host` / cross-origin `Origin` (`403`). | `TestChatFeedAPIContract.test_post_chat_rejects_empty_message_and_blocks_cross_origin` | **CONFIRMED** (red proof) |
| **AC-04** | Each 3-minute tick emits **2 separate bot messages**: Message 1 (`action_call` with Groww CE/PE strike) then Message 2 (`order_flow_read`). | `TestThreeMinuteBotEmission.test_tick_emits_two_separate_bot_messages_action_then_read` | **CONFIRMED** (red proof) |
| **AC-05** | Setup change attaches a complete visual order-flow `card` on Message 2; unchanged next tick still posts 2 text messages with `card: null`. | `TestThreeMinuteBotEmission.test_setup_change_attaches_visual_order_flow_card_and_unchanged_tick_omits_card` | **CONFIRMED** (red proof) |
| **AC-06** | Repeated quiet `DO WAIT` ticks still post 2 visible messages (never silent), omit `card`, and make zero AI CLI calls. | `TestThreeMinuteBotEmission.test_quiet_do_wait_tick_still_posts_two_visible_chat_messages_without_card` | **CONFIRMED** (red proof) |
| **AC-07** | Interactive Q&A routes through `claude --print`, `codex exec -`, or `gemini --prompt` with live v4 snapshot context. | `TestCLIProviderQARouting.test_answer_user_question_routes_claude_codex_gemini_with_live_v4_context` | **CONFIRMED** (red proof) |
| **AC-08** | Missing CLI, timeout, non-zero exit, or `provider="none"` falls back cleanly to a grounded deterministic v4 answer without crashing. | `TestCLIProviderQARouting.test_answer_user_question_falls_back_deterministically_on_cli_failure_or_none` | **CONFIRMED** (red proof) |
| **AC-09** | Chat history persists to `chat_history_file` on disk and reloads in order after server restart. | `TestChatHistoryPersistence.test_chat_history_persists_to_disk_and_reloads_across_restart` | **CONFIRMED** (red proof) |
| **AC-10** | `--app` flag and `launch_desktop_app()` open Edge/Chrome in standalone `--app=<url>` window mode (falling back to browser), and `start-engine.bat` supports `app` mode. | `TestDesktopAppLauncher.test_desktop_app_launcher_uses_edge_or_chrome_app_mode_and_falls_back` | **CONFIRMED** (red proof) |
| **AC-11** | Web UI shell (`GET /`) is chat-first (`#chat-feed`, `#chat-input`, `#chat-send`) with a compact header and collapsible `#side-drawer` holding the 9 edges, Groww card, trade controls, and journal. | `TestNiftyBotUIShellContract.test_html_shell_is_chat_first_with_composer_and_collapsible_drawer` | **CONFIRMED** (red proof) |

---

## 6. Definition of Done Rules (Pipeline Gate)

| # | Rule | Exit Proof | Status |
|---|---|---|---|
| 1 | **Architecture & DoD written first** | `engine/NIFTYBOT_DOD.md` reviewed and approved before Step 2 build. | **CONFIRMED** |
| 2 | **Locked tests fail first (red proof)** | All 11 tests in `engine/test_niftybot_locked.py` execute and fail against pre-build code (`NIFTYBOT_STRICT=1 python3 -m unittest engine/test_niftybot_locked.py -v`). | **CONFIRMED** |
| 3 | **Existing suite stays green** | `python3 -m unittest discover -s engine -v` (32 existing tests pass, 11 locked tests marked `expectedFailure` until Step 2) and Sprint 1 Vitest (36 tests pass). | **CONFIRMED** |
| 4 | **Step 2 build turns all locked tests green** | Remove `@locked_red_proof` / `expectedFailure` in Step 2; all 11 locked tests + 32 existing tests pass. | **UNVERIFIED** (Step 2) |
| 5 | **Independent verification + evidence** | Live browser/UI test recording + screenshots attached on Step 2 PR. | **UNVERIFIED** (Step 2) |
| 6 | **Vikas's Windows PC check passes** | All 6 steps in Section 7 pass on Vikas's PC. | **UNVERIFIED** (after Step 2) |

---

## 7. Vikas's Windows PC Test Script (Runs After Step 2 Build)

| # | Action | Required Result |
|---|---|---|
| 1 | Run `start-engine.bat app` (or `start-engine.bat demo`). | Opens a standalone desktop app window (no browser tabs/address bar) showing **NiftyBot** chat stream. |
| 2 | Click **Demo Tick** (or wait for the 3-minute tick). | Two separate bot chat bubbles appear: Bubble 1 = 1-line action call + Groww CE/PE strike; Bubble 2 = short order-flow read + visual order-flow card. |
| 3 | Click **Demo Tick** a second time (unchanged setup). | Two new text bubbles appear (never silent), with **no duplicate visual card**. |
| 4 | Type `"Why is this a DO LONG and where is the nearest wall?"` and click **Send**. | User bubble appears immediately; NiftyBot replies using local `claude` CLI (or deterministic v4 fallback) with live levels. |
| 5 | Click the **Drawer** button in the top header. | Side drawer slides open showing All 9 v4 Edges, Groww CE/PE Card, Manual Trade Controls, and Trade Journal. |
| 6 | Close and reopen the window. | Previous chat messages are still visible from persisted local history. |
