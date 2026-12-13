# Nifty v4 Local Engine (Windows CLI + GUI)

Run the verified Nifty Futures v4 order-flow engine on your Windows PC.
Zero external Python packages. Zero AI cost on quiet ticks.

## Quick Start (1 command)

1. Install Python 3.10 or newer (check **Add Python to PATH**).
2. Double-click `start-engine.bat` in the repo root (or run it in Command Prompt).
3. Your browser opens `http://127.0.0.1:8765` with the live v4 dashboard and 3-minute watcher.

Other start modes:

- `start-engine.bat` — Local browser GUI + 3-minute watcher.
- `start-engine.bat cli` — Fast 1-line terminal watcher only.
- `start-engine.bat once` — Run one live tick and exit.
- `start-engine.bat demo` — Open the GUI with offline demo data (works outside market hours).

## What Runs Inside `engine/`

1. **`live_engine.py`** — Verified v4 engine with all 9 edges, Groww futures/options, Yahoo Top-10 breadth, persistent trade state, and risk guardrails (`-60 pts` max daily loss, max 4 trades/day, min `1:1.5` R:R).
2. **`nifty_watch.py`** — 3-minute watcher CLI. Prints a 1-line action call (`DO LONG`, `DO SHORT`, `DO HOLD`, `SCALE OUT`, `MOVE STOP TO BE`, `DO EXIT`, or `DO WAIT`), exact Groww 1-strike ITM CE/PE option, and a short order-flow read.
3. **`claude_bridge.py`** — Calls your local `claude` CLI (`claude --print`, signed into your Claude subscription) **only** when a setup triggers or changes. If `claude` is missing or times out, it falls back cleanly to deterministic v4 output.
4. **`web_ui.py`** — Local dashboard at `http://127.0.0.1:8765` showing the Live Action Banner, all 9 v4 edge cards, Groww CE/PE card, order-flow read, trade journal, and manual Open / Scale T1 / Close trade buttons.
5. **`alerts.py`** — Instant Windows desktop toast popups via PowerShell, plus optional phone pings via `ntfy.sh` or Telegram.
6. **`journal.py`** — Auto-logs closed trades to `trade_journal.csv` and `trade_journal_report.html`.

## Optional Settings (Environment Variables)

- **AI provider**: `NIFTY_AI_PROVIDER=claude` (default). Other options: `codex`, `gemini`, `anthropic_api`, `openai_api`, or `none`.
- **Disable desktop popups**: `NIFTY_DESKTOP_ALERTS=0`.
- **Phone pings via ntfy.sh**: set `NIFTY_NTFY_TOPIC=your-private-topic` and subscribe in the ntfy phone app.
- **Phone pings via Telegram**: set `NIFTY_TELEGRAM_BOT_TOKEN` and `NIFTY_TELEGRAM_CHAT_ID`.

## Run Tests

```bash
python -m unittest discover -s engine -v
```
