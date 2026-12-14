"""SQLite (WAL mode) persistence + atomic append-only live_metrics_log.jsonl."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
import math
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))
VALID_TRADE_DIRS = frozenset({"LONG", "SHORT"})
VALID_TRADE_MODES = frozenset({"paper", "live"})


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def ist_today_str() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d")


class DeskDB:
    """Thread-safe SQLite WAL store for bots, messages, tick_snapshots, and provider_quota_events."""

    def __init__(self, db_path: str, jsonl_path: str | None = None) -> None:
        self.db_path = db_path
        self.jsonl_path = jsonl_path
        self._lock = threading.RLock()

        db_dir = os.path.dirname(os.path.abspath(db_path))
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)
        if jsonl_path:
            jsonl_dir = os.path.dirname(os.path.abspath(jsonl_path))
            if jsonl_dir:
                os.makedirs(jsonl_dir, exist_ok=True)

        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS bots (
                  id TEXT PRIMARY KEY,
                  name TEXT NOT NULL,
                  persona_md_path TEXT NOT NULL,
                  preferred_cli TEXT DEFAULT 'claude',
                  mcp_servers_json TEXT NOT NULL,
                  cli_session_id TEXT,
                  active_loop_sec INTEGER DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS messages (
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

                CREATE TABLE IF NOT EXISTS tick_snapshots (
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

                CREATE TABLE IF NOT EXISTS provider_quota_events (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  provider TEXT NOT NULL,
                  status TEXT NOT NULL,
                  resets_at TEXT,
                  recorded_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS desk_state (
                  key TEXT PRIMARY KEY,
                  value_json TEXT,
                  updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS trades (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  date TEXT NOT NULL,
                  dir TEXT NOT NULL,
                  pts REAL NOT NULL,
                  mode TEXT NOT NULL DEFAULT 'paper',
                  contract TEXT,
                  entry_price REAL,
                  exit_price REAL,
                  note TEXT NOT NULL DEFAULT '',
                  created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_messages_bot_id_id ON messages(bot_id, id);
                CREATE INDEX IF NOT EXISTS idx_trades_date_id ON trades(date, id);
                """
            )

    @staticmethod
    def _row_to_bot(row: sqlite3.Row) -> dict[str, Any]:
        mcp_raw = row["mcp_servers_json"] or "[]"
        try:
            mcp_servers = json.loads(mcp_raw)
        except Exception:
            mcp_servers = []
        return {
            "id": row["id"],
            "name": row["name"],
            "persona_md_path": row["persona_md_path"],
            "preferred_cli": row["preferred_cli"],
            "mcp_servers": mcp_servers,
            "mcp_servers_json": mcp_raw,
            "cli_session_id": row["cli_session_id"],
            "active_loop_sec": row["active_loop_sec"],
        }

    @staticmethod
    def _row_to_message(row: sqlite3.Row) -> dict[str, Any]:
        tools_raw = row["tool_calls_json"]
        try:
            tool_calls = json.loads(tools_raw) if tools_raw else []
        except Exception:
            tool_calls = []
        card_raw = row["card_json"]
        try:
            card_obj = json.loads(card_raw) if card_raw else None
        except Exception:
            card_obj = None
        return {
            "id": row["id"],
            "bot_id": row["bot_id"],
            "role": row["role"],
            "msg_kind": row["msg_kind"],
            "provider_used": row["provider_used"],
            "tool_calls": tool_calls,
            "tool_calls_json": tools_raw,
            "content_md": row["content_md"],
            "card_json": card_obj,
            "created_at": row["created_at"],
        }

    def ensure_bot(
        self,
        *,
        bot_id: str,
        name: str,
        persona_md_path: str,
        preferred_cli: str = "claude",
        mcp_servers: list[str] | None = None,
        active_loop_sec: int = 0,
    ) -> dict[str, Any]:
        mcp_json = json.dumps(mcp_servers or [])
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO bots
                  (id, name, persona_md_path, preferred_cli, mcp_servers_json, cli_session_id, active_loop_sec)
                VALUES (?, ?, ?, ?, ?, NULL, ?)
                """,
                (bot_id, name, persona_md_path, preferred_cli, mcp_json, int(active_loop_sec)),
            )
            row = conn.execute("SELECT * FROM bots WHERE id = ?", (bot_id,)).fetchone()
            return self._row_to_bot(row)

    def create_bot(
        self,
        *,
        bot_id: str,
        name: str,
        persona_md_path: str,
        preferred_cli: str = "claude",
        mcp_servers: list[str] | None = None,
        active_loop_sec: int = 0,
    ) -> dict[str, Any]:
        mcp_json = json.dumps(mcp_servers or [])
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO bots
                  (id, name, persona_md_path, preferred_cli, mcp_servers_json, cli_session_id, active_loop_sec)
                VALUES (?, ?, ?, ?, ?, NULL, ?)
                """,
                (bot_id, name, persona_md_path, preferred_cli, mcp_json, int(active_loop_sec)),
            )
            row = conn.execute("SELECT * FROM bots WHERE id = ?", (bot_id,)).fetchone()
            return self._row_to_bot(row)

    def list_bots(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM bots ORDER BY rowid ASC").fetchall()
            return [self._row_to_bot(r) for r in rows]

    def get_bot(self, bot_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM bots WHERE id = ?", (bot_id,)).fetchone()
            return self._row_to_bot(row) if row else None

    def delete_bot(self, bot_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM bots WHERE id = ?", (bot_id,))
            return cur.rowcount > 0

    def update_bot_session_id(self, bot_id: str, cli_session_id: str | None) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE bots SET cli_session_id = ? WHERE id = ?",
                (cli_session_id, bot_id),
            )

    def add_message(
        self,
        *,
        bot_id: str,
        role: str,
        msg_kind: str,
        content_md: str,
        provider_used: str | None = None,
        tool_calls: list[str] | None = None,
        card_json: dict[str, Any] | None = None,
        created_at: str | None = None,
    ) -> dict[str, Any]:
        ts = created_at or utc_now_iso()
        tools_str = json.dumps(tool_calls or [])
        card_str = json.dumps(card_json) if card_json is not None else None
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO messages
                  (bot_id, role, msg_kind, provider_used, tool_calls_json, content_md, card_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (bot_id, role, msg_kind, provider_used, tools_str, content_md, card_str, ts),
            )
            row = conn.execute("SELECT * FROM messages WHERE id = ?", (cur.lastrowid,)).fetchone()
            return self._row_to_message(row)

    def get_messages(
        self,
        bot_id: str,
        *,
        limit: int = 200,
        since_id: int | None = None,
    ) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if since_id is not None:
                rows = conn.execute(
                    """
                    SELECT * FROM messages
                    WHERE bot_id = ? AND id > ?
                    ORDER BY id ASC
                    LIMIT ?
                    """,
                    (bot_id, int(since_id), int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM (
                      SELECT * FROM messages
                      WHERE bot_id = ?
                      ORDER BY id DESC
                      LIMIT ?
                    ) sub
                    ORDER BY id ASC
                    """,
                    (bot_id, int(limit)),
                ).fetchall()
            return [self._row_to_message(r) for r in rows]

    def get_recent_turns(self, bot_id: str, limit: int = 6) -> list[dict[str, Any]]:
        return self.get_messages(bot_id, limit=limit)

    def record_tick_snapshot(self, snapshot: dict[str, Any]) -> int:
        ce = snapshot.get("ce") or {}
        pe = snapshot.get("pe") or {}
        raw_str = json.dumps(snapshot, default=str)
        with self._lock:
            with self._connect() as conn:
                cur = conn.execute(
                    """
                    INSERT INTO tick_snapshots
                      (ts_ist, fut_ltp, spot_ltp, vwap, call_wall, put_wall,
                       ce_contract, ce_ltp, pe_contract, pe_ltp, raw_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(snapshot.get("ts_ist", "")),
                        snapshot.get("fut_ltp"),
                        snapshot.get("spot_ltp"),
                        snapshot.get("vwap"),
                        snapshot.get("call_wall"),
                        snapshot.get("put_wall"),
                        ce.get("contract"),
                        ce.get("ltp"),
                        pe.get("contract"),
                        pe.get("ltp"),
                        raw_str,
                    ),
                )
                row_id = int(cur.lastrowid)

            if self.jsonl_path:
                with open(self.jsonl_path, "a", encoding="utf-8") as fh:
                    fh.write(raw_str + "\n")
                    fh.flush()
            return row_id

    def get_latest_tick_snapshot(self) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT raw_json FROM tick_snapshots ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if not row:
                return None
            return json.loads(row["raw_json"])

    def list_tick_snapshots(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, raw_json FROM tick_snapshots ORDER BY id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
            out = []
            for r in rows:
                snap = json.loads(r["raw_json"])
                snap["_id"] = r["id"]
                out.append(snap)
            return out

    def list_today_tick_snapshots(
        self,
        date_prefix: str | None = None,
        *,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        """Return intraday tick snapshots in chronological order (filtered by YYYY-MM-DD prefix if given)."""
        with self._lock, self._connect() as conn:
            if date_prefix:
                rows = conn.execute(
                    """
                    SELECT id, raw_json FROM tick_snapshots
                    WHERE ts_ist LIKE ?
                    ORDER BY id ASC
                    LIMIT ?
                    """,
                    (f"{date_prefix}%", int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, raw_json FROM (
                      SELECT id, raw_json FROM tick_snapshots
                      ORDER BY id DESC
                      LIMIT ?
                    ) sub
                    ORDER BY id ASC
                    """,
                    (int(limit),),
                ).fetchall()
            out = []
            for r in rows:
                snap = json.loads(r["raw_json"])
                snap["_id"] = r["id"]
                out.append(snap)
            return out

    def record_quota_event(
        self,
        provider: str,
        status: str,
        *,
        resets_at: str | None = None,
        recorded_at: str | None = None,
    ) -> int:
        ts = recorded_at or utc_now_iso()
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO provider_quota_events (provider, status, resets_at, recorded_at)
                VALUES (?, ?, ?, ?)
                """,
                (provider, status, resets_at, ts),
            )
            return int(cur.lastrowid)

    def list_quota_events(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM provider_quota_events ORDER BY id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_state(self, key: str) -> tuple[bool, Any]:
        """Return (found, decoded_value) from desk_state."""
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT value_json FROM desk_state WHERE key = ?",
                (key,),
            ).fetchone()
            if row is None:
                return False, None
            raw = row["value_json"]
            return True, (json.loads(raw) if raw is not None else None)

    def set_state(self, key: str, value: Any) -> None:
        """Persist a JSON-serializable state value (including None) in desk_state."""
        encoded = json.dumps(value) if value is not None else None
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO desk_state (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                  value_json = excluded.value_json,
                  updated_at = excluded.updated_at
                """,
                (key, encoded, utc_now_iso()),
            )

    @staticmethod
    def _validate_finite_float(value: Any, field_name: str) -> float:
        try:
            num = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{field_name} must be a number.") from exc
        if not math.isfinite(num):
            raise ValueError(f"{field_name} must be a finite number.")
        return num

    def add_trade(
        self,
        *,
        direction: str,
        pts: float,
        mode: str = "paper",
        date: str | None = None,
        contract: str | None = None,
        entry_price: float | None = None,
        exit_price: float | None = None,
        note: str = "",
        created_at: str | None = None,
    ) -> dict[str, Any]:
        """Log a manual paper or live trade into SQLite `trades` (strictly read-only desk journal)."""
        clean_dir = str(direction or "").strip().upper()
        if clean_dir not in VALID_TRADE_DIRS:
            raise ValueError("dir must be 'LONG' or 'SHORT'.")

        clean_mode = str(mode or "paper").strip().lower()
        if clean_mode not in VALID_TRADE_MODES:
            raise ValueError("mode must be 'paper' or 'live'.")

        clean_pts = round(self._validate_finite_float(pts, "pts"), 2)
        clean_entry = (
            round(self._validate_finite_float(entry_price, "entry_price"), 2)
            if entry_price is not None and entry_price != ""
            else None
        )
        clean_exit = (
            round(self._validate_finite_float(exit_price, "exit_price"), 2)
            if exit_price is not None and exit_price != ""
            else None
        )

        clean_date = (str(date).strip() if date else ist_today_str())
        try:
            datetime.strptime(clean_date, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError("date must be formatted as YYYY-MM-DD.") from exc

        clean_contract = str(contract).strip() if contract else None
        clean_note = str(note or "").strip()
        ts = created_at or utc_now_iso()

        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO trades
                  (date, dir, pts, mode, contract, entry_price, exit_price, note, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    clean_date,
                    clean_dir,
                    clean_pts,
                    clean_mode,
                    clean_contract,
                    clean_entry,
                    clean_exit,
                    clean_note,
                    ts,
                ),
            )
            row = conn.execute("SELECT * FROM trades WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)

    def list_trades(
        self,
        *,
        date: str | None = None,
        mode: str | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if date:
            clauses.append("date = ?")
            params.append(str(date).strip())
        if mode:
            clauses.append("mode = ?")
            params.append(str(mode).strip().lower())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(int(limit))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM trades {where} ORDER BY id ASC LIMIT ?",
                params,
            ).fetchall()
            return [dict(r) for r in rows]

    def delete_trade(self, trade_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM trades WHERE id = ?", (int(trade_id),))
            return cur.rowcount > 0

    def get_today_trade_stats(self, date_ist: str | None = None) -> dict[str, Any]:
        today_str = date_ist or ist_today_str()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                  COUNT(*) AS trade_count,
                  COALESCE(SUM(pts), 0.0) AS net_pts,
                  COALESCE(SUM(CASE WHEN pts > 0 THEN 1 ELSE 0 END), 0) AS wins,
                  COALESCE(SUM(CASE WHEN pts <= 0 THEN 1 ELSE 0 END), 0) AS losses
                FROM trades
                WHERE date = ?
                """,
                (today_str,),
            ).fetchone()
            return {
                "date": today_str,
                "trade_count": int(row["trade_count"] or 0),
                "net_pts": round(float(row["net_pts"] or 0.0), 2),
                "wins": int(row["wins"] or 0),
                "losses": int(row["losses"] or 0),
            }
