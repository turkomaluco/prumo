from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Optional

MAX_EVENT_ROWS = int(os.getenv("PRUMO_MAX_EVENT_ROWS", "200000"))
MAX_DECISION_ROWS = int(os.getenv("PRUMO_MAX_DECISION_ROWS", "50000"))
PRUNE_EVERY = 500

_SCHEMA = """
  CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL
  );
  CREATE INDEX IF NOT EXISTS idx_events_kind_time ON events(kind, created_at);
  CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    decision TEXT NOT NULL,
    payload_json TEXT NOT NULL
  );
  CREATE TABLE IF NOT EXISTS control_state (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
  );
"""

_initialized: set[str] = set()
_init_lock = threading.Lock()
_write_lock = threading.Lock()
_write_counter = 0


_ACTIVE_BATCH_DB: ContextVar[Optional["_Conn"]] = ContextVar("_ACTIVE_BATCH_DB", default=None)


def _get_batch_db() -> _Conn | None:
    return _ACTIVE_BATCH_DB.get()


@contextmanager
def batch_db_session():
    """Mantém uma única conexão SQLite aberta com transação explícita durante um lote de pesquisa/escritas."""
    existing = _ACTIVE_BATCH_DB.get()
    if existing is not None:
        yield existing
        return
    db = connect()
    db._managed_externally = True  # type: ignore[attr-defined]
    db.isolation_level = None  # desativa o autocommit implícito do sqlite3
    try:
        db.execute("PRAGMA journal_mode=WAL;")
        db.execute("PRAGMA synchronous=NORMAL;")
        db.execute("PRAGMA busy_timeout=5000;")
        db.execute("BEGIN;")
    except sqlite3.Error:
        pass
    token = _ACTIVE_BATCH_DB.set(db)
    try:
        yield db
        if db.in_transaction:
            db.execute("COMMIT;")
    except Exception:
        try:
            if db.in_transaction:
                db.execute("ROLLBACK;")
        except sqlite3.Error:
            pass
        raise
    finally:
        _ACTIVE_BATCH_DB.reset(token)
        try:
            db.close()
        except sqlite3.Error:
            pass


def flush_batch_db() -> None:
    """Confirma a transação ativa do lote e abre a próxima sem fechar a conexão."""
    active = _ACTIVE_BATCH_DB.get()
    if active is not None and active.in_transaction:
        active.execute("COMMIT;")
    if active is not None:
        active.execute("BEGIN;")


class _Conn(sqlite3.Connection):
    """`with connect() as db` confirma/desfaz E FECHA a conexão (o padrão do sqlite3 não fecha)."""

    def __exit__(self, exc_type, exc, tb):  # type: ignore[override]
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            if not getattr(self, "_managed_externally", False):
                self.close()


def data_dir() -> Path:
    if os.getenv("PRUMO_DATA_DIR"):
        root = Path(os.environ["PRUMO_DATA_DIR"]).expanduser()
    elif os.name == "nt":
        root = Path(os.getenv("LOCALAPPDATA", Path.home() / "AppData/Local")) / "Prumo"
    else:
        root = Path(os.getenv("XDG_DATA_HOME", Path.home() / ".local/share")) / "prumo"
    root.mkdir(parents=True, exist_ok=True)
    return root


def connect() -> sqlite3.Connection:
    path = data_dir() / "prumo.sqlite3"
    db = sqlite3.connect(path, timeout=15, factory=_Conn)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=FULL")
    db.execute("PRAGMA busy_timeout=15000")
    db.execute("PRAGMA foreign_keys=ON")
    key = str(path)
    if key not in _initialized:
        with _init_lock:
            if key not in _initialized:
                db.executescript(_SCHEMA)
                _initialized.add(key)
    return db


def _prune(db: sqlite3.Connection) -> None:
    db.execute("DELETE FROM events WHERE id <= (SELECT MAX(id) FROM events) - ?", (MAX_EVENT_ROWS,))
    db.execute("DELETE FROM decisions WHERE id <= (SELECT MAX(id) FROM decisions) - ?", (MAX_DECISION_ROWS,))


def _maybe_prune(db: sqlite3.Connection) -> None:
    global _write_counter
    with _write_lock:
        _write_counter += 1
        should_prune = (_write_counter % PRUNE_EVERY == 0)
    if should_prune:
        _prune(db)


def record_event(kind: str, payload: dict[str, Any]) -> None:
    active = _ACTIVE_BATCH_DB.get()
    if active is not None:
        active.execute("INSERT INTO events(kind,payload_json) VALUES (?,?)", (kind, json.dumps(payload, ensure_ascii=False)))
        _maybe_prune(active)
        return
    with connect() as db:
        db.execute("INSERT INTO events(kind,payload_json) VALUES (?,?)", (kind, json.dumps(payload, ensure_ascii=False)))
        _maybe_prune(db)


def record_decision(payload: dict[str, Any]) -> None:
    with connect() as db:
        db.execute("INSERT INTO decisions(decision,payload_json) VALUES (?,?)", (payload["decision"], json.dumps(payload, ensure_ascii=False)))
        _maybe_prune(db)


def counts() -> dict[str, int]:
    with connect() as db:
        return {
            "events": db.execute("SELECT COUNT(*) FROM events").fetchone()[0],
            "decisions": db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0],
        }


def get_state(key: str, default: Any = None) -> Any:
    active = _ACTIVE_BATCH_DB.get()
    if active is not None:
        row = active.execute("SELECT value_json FROM control_state WHERE key=?", (key,)).fetchone()
        return default if row is None else json.loads(row["value_json"])
    with connect() as db:
        row = db.execute("SELECT value_json FROM control_state WHERE key=?", (key,)).fetchone()
    return default if row is None else json.loads(row["value_json"])


def set_state(key: str, value: Any) -> None:
    active = _ACTIVE_BATCH_DB.get()
    if active is not None:
        active.execute(
            "INSERT INTO control_state(key,value_json) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET "
            "value_json=excluded.value_json, updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')",
            (key, json.dumps(value, ensure_ascii=False)),
        )
        return
    with connect() as db:
        db.execute(
            "INSERT INTO control_state(key,value_json) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET "
            "value_json=excluded.value_json, updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')",
            (key, json.dumps(value, ensure_ascii=False)),
        )
