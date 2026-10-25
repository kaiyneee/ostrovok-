"""JSON session persistence adapters. Serialization is owned by the application."""

import json
import sqlite3
from pathlib import Path
from typing import Protocol


class SessionStore(Protocol):
    def load(self, session_id: str) -> dict | None: ...
    def save(self, session_id: str, state: dict) -> None: ...
    def record(self, session_id: str, kind: str, elapsed_ms: int, tool_calls: int, success: bool) -> None: ...
    def metrics(self, session_id: str) -> dict: ...


class SQLiteSessionStore:
    def __init__(self, path: str):
        self.path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, state TEXT NOT NULL)")
            db.execute("""CREATE TABLE IF NOT EXISTS events (
                session_id TEXT NOT NULL, kind TEXT NOT NULL, elapsed_ms INTEGER NOT NULL,
                tool_calls INTEGER NOT NULL, success INTEGER NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")

    def _connect(self):
        return sqlite3.connect(self.path, timeout=10)

    def load(self, session_id: str) -> dict | None:
        with self._connect() as db:
            row = db.execute("SELECT state FROM sessions WHERE id = ?", (session_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def save(self, session_id: str, state: dict) -> None:
        with self._connect() as db:
            db.execute("INSERT INTO sessions (id, state) VALUES (?, ?) "
                       "ON CONFLICT(id) DO UPDATE SET state = excluded.state",
                       (session_id, json.dumps(state, ensure_ascii=False)))

    def record(self, session_id: str, kind: str, elapsed_ms: int, tool_calls: int, success: bool) -> None:
        with self._connect() as db:
            db.execute("INSERT INTO events (session_id, kind, elapsed_ms, tool_calls, success) VALUES (?, ?, ?, ?, ?)",
                       (session_id, kind, elapsed_ms, tool_calls, int(success)))

    def metrics(self, session_id: str) -> dict:
        with self._connect() as db:
            rows = db.execute("SELECT kind, elapsed_ms, tool_calls, success FROM events WHERE session_id = ? ORDER BY rowid",
                              (session_id,)).fetchall()
        return aggregate_metrics(rows)


def aggregate_metrics(rows):
    chats = [row for row in rows if row[0] == "chat"]
    first_recommendation = next((index for index, row in enumerate(rows) if row[0] == "recommendation"), None)
    return {
        "messages": len(chats),
        "tool_calls": sum(row[2] for row in chats),
        "average_response_ms": round(sum(row[1] for row in chats) / len(chats)) if chats else None,
        "failed_turns": sum(not row[3] for row in chats),
        "first_recommendation_ms": sum(row[1] for row in rows[:first_recommendation]) if first_recommendation is not None else None,
        "demo_purchases": sum(row[0] == "purchase" for row in rows),
        "scope": "Эта сессия; время включает обработку сообщений, без пауз пользователя",
    }


class PostgreSQLSessionStore:
    """Same session port for hosts with ephemeral local filesystems."""
    def __init__(self, url: str):
        import psycopg
        self._open = lambda: psycopg.connect(url, connect_timeout=10)
        with self._open() as db:
            db.execute("CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, state TEXT NOT NULL)")
            db.execute("""CREATE TABLE IF NOT EXISTS events (
                id BIGSERIAL PRIMARY KEY, session_id TEXT NOT NULL, kind TEXT NOT NULL,
                elapsed_ms INTEGER NOT NULL, tool_calls INTEGER NOT NULL, success INTEGER NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP)""")

    def load(self, session_id: str) -> dict | None:
        with self._open() as db:
            row = db.execute("SELECT state FROM sessions WHERE id = %s", (session_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def save(self, session_id: str, state: dict) -> None:
        with self._open() as db:
            db.execute("INSERT INTO sessions (id, state) VALUES (%s, %s) "
                       "ON CONFLICT(id) DO UPDATE SET state = excluded.state",
                       (session_id, json.dumps(state, ensure_ascii=False)))

    def record(self, session_id: str, kind: str, elapsed_ms: int, tool_calls: int, success: bool) -> None:
        with self._open() as db:
            db.execute("INSERT INTO events (session_id, kind, elapsed_ms, tool_calls, success) VALUES (%s, %s, %s, %s, %s)",
                       (session_id, kind, elapsed_ms, tool_calls, int(success)))

    def metrics(self, session_id: str) -> dict:
        with self._open() as db:
            rows = db.execute("SELECT kind, elapsed_ms, tool_calls, success FROM events WHERE session_id = %s ORDER BY id",
                              (session_id,)).fetchall()
        return aggregate_metrics(rows)
