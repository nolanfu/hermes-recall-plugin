"""SQLite storage for reasoning snapshots: ``<hermes home>/plugin-data/reasoning_recall/reasoning_recall.db``.

The plugin keeps its own file instead of adding columns to ``state.db``, so compression,
``/new`` and session retention never touch the snapshots, and core upgrades never conflict.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

PLUGIN_NAME = "reasoning_recall"
DB_FILENAME = "reasoning_recall.db"
SCHEMA_VERSION = 2

_SCHEMA = """
CREATE TABLE IF NOT EXISTS turns (
  turn_id        TEXT PRIMARY KEY,
  hermes_turn_id TEXT,
  session_id     TEXT,
  session_key    TEXT,
  platform       TEXT,
  chat_id        TEXT,
  thread_id      TEXT,
  inbound_msg_id TEXT,
  inbound_text   TEXT,
  actor_id       TEXT,
  actor_name     TEXT,
  model          TEXT,
  created_at     REAL,
  final_text     TEXT,
  final_uid      TEXT,
  trace_json     TEXT,
  rationale      TEXT,
  reasoning_kind TEXT,
  status         TEXT,
  reply_hash     TEXT,
  notes_text     TEXT
);
CREATE INDEX IF NOT EXISTS turns_chat_time ON turns(platform, chat_id, created_at);
CREATE INDEX IF NOT EXISTS turns_inbound ON turns(platform, chat_id, inbound_msg_id);
CREATE INDEX IF NOT EXISTS turns_session_status ON turns(session_key, status, created_at);
CREATE TABLE IF NOT EXISTS sent_messages (
  platform   TEXT,
  chat_id    TEXT,
  message_id TEXT,
  turn_id    TEXT REFERENCES turns(turn_id) ON DELETE CASCADE,
  part       INTEGER,
  PRIMARY KEY (platform, chat_id, message_id)
);
CREATE INDEX IF NOT EXISTS sent_messages_turn ON sent_messages(turn_id);
CREATE TABLE IF NOT EXISTS notes (
  turn_id     TEXT REFERENCES turns(turn_id) ON DELETE CASCADE,
  idx         INTEGER,
  session_id  TEXT,
  session_key TEXT,
  platform    TEXT,
  chat_id     TEXT,
  thread_id   TEXT,
  text        TEXT,
  created_at  REAL,
  reply_hash  TEXT,
  PRIMARY KEY (turn_id, idx)
);
CREATE INDEX IF NOT EXISTS notes_chat_time ON notes(platform, chat_id, created_at);
"""

# Indexes on columns added in schema 2; created after the migration adds the columns.
_INDEXES_V2 = """
CREATE INDEX IF NOT EXISTS turns_reply_hash ON turns(session_key, reply_hash);
CREATE INDEX IF NOT EXISTS turns_chat_reply_hash ON turns(platform, chat_id, reply_hash);
"""

# External-content FTS over the reply, the rationale, the inbound text (so silent turns are
# searchable by the message they skipped) and the turn's private notes. Triggers keep it in sync
# with ``turns``.
_FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS turns_fts USING fts5(
  final_text, rationale, inbound_text, notes_text, content='turns', content_rowid='rowid'
);
CREATE TRIGGER IF NOT EXISTS turns_ai AFTER INSERT ON turns BEGIN
  INSERT INTO turns_fts(rowid, final_text, rationale, inbound_text, notes_text)
  VALUES (new.rowid, new.final_text, new.rationale, new.inbound_text, new.notes_text);
END;
CREATE TRIGGER IF NOT EXISTS turns_ad AFTER DELETE ON turns BEGIN
  INSERT INTO turns_fts(turns_fts, rowid, final_text, rationale, inbound_text, notes_text)
  VALUES ('delete', old.rowid, old.final_text, old.rationale, old.inbound_text, old.notes_text);
END;
CREATE TRIGGER IF NOT EXISTS turns_au AFTER UPDATE OF final_text, rationale, inbound_text, notes_text ON turns BEGIN
  INSERT INTO turns_fts(turns_fts, rowid, final_text, rationale, inbound_text, notes_text)
  VALUES ('delete', old.rowid, old.final_text, old.rationale, old.inbound_text, old.notes_text);
  INSERT INTO turns_fts(rowid, final_text, rationale, inbound_text, notes_text)
  VALUES (new.rowid, new.final_text, new.rationale, new.inbound_text, new.notes_text);
END;
"""

TURN_COLUMNS = (
    "turn_id", "hermes_turn_id", "session_id", "session_key", "platform", "chat_id", "thread_id",
    "inbound_msg_id", "inbound_text", "actor_id", "actor_name", "model", "created_at",
    "final_text", "final_uid", "trace_json", "rationale", "reasoning_kind", "status",
    "reply_hash", "notes_text",
)

NOTE_COLUMNS = (
    "turn_id", "idx", "session_id", "session_key", "platform", "chat_id", "thread_id", "text",
    "created_at", "reply_hash",
)


class Store:
    """One SQLite file. Thread-safe: hooks fire on agent threads, several sessions at once."""

    def __init__(self, conn: sqlite3.Connection, path: Optional[Path] = None) -> None:
        self.conn = conn
        self.path = path
        self.lock = threading.RLock()
        self.fts = False
        self._init_schema()

    def _columns(self, table: str) -> set[str]:
        return {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")}

    def _migrate(self) -> None:
        """Schema 1 -> 2: add ``reply_hash`` and ``notes_text`` to ``turns``, and rebuild the FTS
        table with the new ``notes_text`` column (FTS5 tables can't take ALTER TABLE)."""
        cols = self._columns("turns")
        added = False
        for col in ("reply_hash", "notes_text"):
            if col not in cols:
                self.conn.execute(f"ALTER TABLE turns ADD COLUMN {col} TEXT")
                added = True
        fts_cols = self._columns("turns_fts") if self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'turns_fts'").fetchone() else set()
        if added or (fts_cols and "notes_text" not in fts_cols):
            for trig in ("turns_ai", "turns_ad", "turns_au"):
                self.conn.execute(f"DROP TRIGGER IF EXISTS {trig}")
            self.conn.execute("DROP TABLE IF EXISTS turns_fts")
        self.conn.executescript(_INDEXES_V2)

    def _init_schema(self) -> None:
        with self.lock:
            self.conn.execute("PRAGMA foreign_keys = ON")
            self.conn.executescript(_SCHEMA)
            self._migrate()
            try:
                fresh_fts = not self.conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE name = 'turns_fts'").fetchone()
                self.conn.executescript(_FTS_SCHEMA)
                if fresh_fts:
                    self.conn.execute("INSERT INTO turns_fts(turns_fts) VALUES ('rebuild')")
                self.fts = True
            except sqlite3.OperationalError as exc:  # SQLite built without FTS5
                logger.warning("reasoning_recall: FTS5 unavailable, text search disabled (%s)", exc)
            self.conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            self.conn.commit()

    def insert_turn(self, row: dict[str, Any], notes: Optional[list[dict[str, Any]]] = None) -> None:
        """Insert a turn and its notes in one transaction."""
        values = [row.get(c) for c in TURN_COLUMNS]
        if isinstance(row.get("trace_json"), (list, dict)):
            values[TURN_COLUMNS.index("trace_json")] = json.dumps(row["trace_json"], ensure_ascii=False)
        placeholders = ", ".join("?" for _ in TURN_COLUMNS)
        note_marks = ", ".join("?" for _ in NOTE_COLUMNS)
        with self.lock:
            try:
                self.conn.execute(
                    f"INSERT INTO turns ({', '.join(TURN_COLUMNS)}) VALUES ({placeholders})", values)
                if notes:
                    self.conn.executemany(
                        f"INSERT INTO notes ({', '.join(NOTE_COLUMNS)}) VALUES ({note_marks})",
                        [[n.get(c) for c in NOTE_COLUMNS] for n in notes])
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise

    def notes_for_turns(self, turn_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
        """Notes per turn, in the order they were written."""
        out: dict[str, list[dict[str, Any]]] = {}
        if not turn_ids:
            return out
        marks = ", ".join("?" for _ in turn_ids)
        with self.lock:
            cur = self.conn.execute(
                f"SELECT {', '.join(NOTE_COLUMNS)} FROM notes WHERE turn_id IN ({marks}) "
                "ORDER BY turn_id, idx", list(turn_ids))
            for r in cur.fetchall():
                row = dict(zip(NOTE_COLUMNS, r))
                out.setdefault(row["turn_id"], []).append(row)
        return out

    def get_turn(self, turn_id: str) -> Optional[dict[str, Any]]:
        with self.lock:
            cur = self.conn.execute(
                f"SELECT {', '.join(TURN_COLUMNS)} FROM turns WHERE turn_id = ?", (turn_id,))
            r = cur.fetchone()
        return dict(zip(TURN_COLUMNS, r)) if r else None

    def recent_turns(self, platform: str, chat_id: str, limit: int = 10) -> list[dict[str, Any]]:
        with self.lock:
            cur = self.conn.execute(
                f"SELECT {', '.join(TURN_COLUMNS)} FROM turns WHERE platform = ? AND chat_id = ? "
                "ORDER BY created_at DESC LIMIT ?", (platform, chat_id, int(limit)))
            rows = cur.fetchall()
        return [dict(zip(TURN_COLUMNS, r)) for r in rows]

    def prune(self, retention_days: float, now: Optional[float] = None) -> int:
        """Delete turns older than ``retention_days`` (and their sent_messages and notes rows)."""
        if not retention_days or retention_days <= 0:
            return 0
        cutoff = (now if now is not None else time.time()) - retention_days * 86400
        with self.lock:
            for table in ("sent_messages", "notes"):
                self.conn.execute(
                    f"DELETE FROM {table} WHERE turn_id IN (SELECT turn_id FROM turns WHERE created_at < ?)",
                    (cutoff,))
            n = self.conn.execute("DELETE FROM turns WHERE created_at < ?", (cutoff,)).rowcount
            self.conn.commit()
        return n


def open_store(path: Optional[Path] = None) -> Store:
    """Open a store at ``path``, or at the active profile's plugin-data dir when ``path`` is None."""
    if path is not None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), check_same_thread=False)
        try:
            conn.execute("PRAGMA journal_mode = WAL")
        except sqlite3.DatabaseError:
            pass
        return Store(conn, path)
    from plugins.plugin_storage import plugin_data_dir, plugin_db  # Hermes runtime only
    db_path = plugin_data_dir(PLUGIN_NAME) / DB_FILENAME
    return Store(plugin_db(PLUGIN_NAME, DB_FILENAME), db_path)


class StoreRegistry:
    """One Store per database path. The path follows the active Hermes profile, so a gateway
    serving several profiles writes each profile's turns to that profile's file."""

    def __init__(self) -> None:
        self._stores: dict[str, Store] = {}
        self._lock = threading.Lock()

    def current_path(self) -> Path:
        from plugins.plugin_storage import plugin_data_dir
        return plugin_data_dir(PLUGIN_NAME) / DB_FILENAME

    def get(self, path: Optional[Path] = None) -> Store:
        key_path = Path(path) if path is not None else self.current_path()
        key = str(key_path)
        with self._lock:
            store = self._stores.get(key)
            if store is None:
                store = open_store(path) if path is not None else open_store()
                self._stores[key] = store
            return store
