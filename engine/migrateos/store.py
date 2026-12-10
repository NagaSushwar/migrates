"""Local state store.

SQLite in WAL mode: one file, crash-safe transactions, no server to install.
All writes go through `tx()` so a stage either saves everything or nothing.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

SCHEMA = (Path(__file__).parent / "schema.sql").read_text()


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def canonical_json(value: Any) -> str:
    """Stable JSON: same value -> same text -> same hash."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def content_hash(value: Any) -> str:
    data = value if isinstance(value, bytes) else canonical_json(value).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        # One connection shared by a run's worker threads; every use holds the lock, so statements and
        # transactions never interleave. (SQLite itself is not the bottleneck: Notion's rate limit is.)
        self.conn = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
        self.lock = threading.RLock()
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.executescript(SCHEMA)
        self._upgrade()

    def _upgrade(self) -> None:
        """Add columns introduced after a database was first created."""
        added = {"ledger": [("item_type", "TEXT NOT NULL DEFAULT 'property'"), ("severity", "TEXT"),
                            ("expected", "INTEGER NOT NULL DEFAULT 0"),
                            ("needs_review", "INTEGER NOT NULL DEFAULT 0"), ("verified_at", "TEXT")],
                 "ai_calls": [("model", "TEXT")],
                 "jobs": [("label", "TEXT"), ("result_json", "TEXT"), ("options_json", "TEXT"),
                          ("metrics_json", "TEXT")],
                 # ai_allowed: AI may receive prepared excerpts; local_only: nothing leaves this machine
                 "migrations": [("data_policy", "TEXT NOT NULL DEFAULT 'ai_allowed'")]}
        for table, cols in added.items():
            have = {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")}
            for name, decl in cols:
                if name not in have:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")

    def close(self) -> None:
        self.conn.close()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            else:
                self.conn.execute("COMMIT")

    def one(self, sql: str, *args: Any) -> Optional[sqlite3.Row]:
        with self.lock:
            return self.conn.execute(sql, args).fetchone()

    def all(self, sql: str, *args: Any) -> list:
        with self.lock:
            return self.conn.execute(sql, args).fetchall()

    def policy(self, mid: str) -> str:
        row = self.one("SELECT data_policy FROM migrations WHERE id = ?", mid)
        return (row["data_policy"] if row else None) or "ai_allowed"

    def set_policy(self, mid: str, policy: str) -> None:
        if policy not in ("ai_allowed", "local_only"):
            raise ValueError("Data policy must be ai_allowed or local_only")
        with self.tx() as c:
            c.execute("UPDATE migrations SET data_policy = ?, updated_at = ? WHERE id = ?", (policy, now(), mid))

    # ---- migrations -------------------------------------------------------

    def create_migration(self, mid: str, name: str, source_kind: str, source_ref: str) -> None:
        ts = now()
        with self.tx() as c:
            c.execute(
                "INSERT INTO migrations (id, name, source_kind, source_ref, state, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, 'draft', ?, ?)"
                " ON CONFLICT(id) DO UPDATE SET source_kind=excluded.source_kind,"
                " source_ref=excluded.source_ref, updated_at=excluded.updated_at",
                (mid, name, source_kind, source_ref, ts, ts),
            )

    def migration(self, mid: str) -> sqlite3.Row:
        row = self.one("SELECT * FROM migrations WHERE id = ?", mid)
        if row is None:
            raise KeyError(f"No migration named {mid!r}")
        return row

    def set_state(self, mid: str, state: str) -> None:
        with self.tx() as c:
            c.execute("UPDATE migrations SET state = ?, updated_at = ? WHERE id = ?", (state, now(), mid))
