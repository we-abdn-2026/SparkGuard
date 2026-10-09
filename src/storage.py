"""Append-only local evidence, scoped to a monitoring session."""

import json
import sqlite3
from pathlib import Path
from typing import Any


class EvidenceStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY, session TEXT NOT NULL,
                    kind TEXT NOT NULL, created REAL NOT NULL, payload TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS events_session ON events(session, id);
            """)

    def connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=10)

    def append(self, session: str, kind: str, created: float, payload: dict[str, Any], *,
               connection: sqlite3.Connection | None = None) -> int:
        return self.append_many(session, [(kind, created, payload)], connection=connection)[0]

    def append_many(self, session: str, events: list[tuple[str, float, dict[str, Any]]], *,
                    connection: sqlite3.Connection | None = None) -> list[int]:
        """Publish related evidence together, or leave the journal unchanged."""
        encoded = [(kind, created, json.dumps(payload, ensure_ascii=False, allow_nan=False))
                   for kind, created, payload in events]
        def insert(db):
            ids = []
            for kind, created, payload in encoded:
                cursor = db.execute(
                    "INSERT INTO events(session,kind,created,payload) VALUES (?,?,?,?)",
                    (session, kind, created, payload),
                )
                ids.append(int(cursor.lastrowid))
            return ids
        if connection is not None:
            return insert(connection)
        with self.connect() as db:
            return insert(db)

    def events(self, session: str, limit: int = 1000, kind: str | None = None) -> list[dict[str, Any]]:
        filter_sql = " AND kind=?" if kind is not None else ""
        parameters = (session, kind) if kind is not None else (session,)
        with self.connect() as db:
            rows = db.execute(
                "SELECT id,kind,created,payload FROM events WHERE session=?" + filter_sql + " ORDER BY id DESC LIMIT ?",
                (*parameters, max(1, min(limit, 10000))),
            ).fetchall()
        return [{"id": row[0], "kind": row[1], "created": row[2],
                 "payload": json.loads(row[3])} for row in reversed(rows)]

    def count(self, session: str) -> int:
        with self.connect() as db:
            return db.execute("SELECT COUNT(*) FROM events WHERE session=?", (session,)).fetchone()[0]

    def event(self, session: str, event_id: int) -> dict[str, Any]:
        with self.connect() as db:
            row = db.execute("SELECT id,kind,created,payload FROM events WHERE session=? AND id=?",
                             (session, event_id)).fetchone()
        if row is None:
            raise ValueError("Evidence event does not exist in this session")
        return {"id": row[0], "kind": row[1], "created": row[2], "payload": json.loads(row[3])}

    def sessions(self, limit: int = 30) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT session, MIN(created), MAX(created), COUNT(*) FROM events "
                "GROUP BY session ORDER BY MAX(created) DESC LIMIT ?",
                (max(1, min(limit, 100)),),
            ).fetchall()
        return [{"session": row[0], "started": row[1], "last_event": row[2], "count": row[3]} for row in rows]
