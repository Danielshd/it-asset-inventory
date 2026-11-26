"""SQLite schema and connection. Plain SQL, so every query is easy to read and review."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS assets (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_tag     TEXT NOT NULL UNIQUE,
    serial        TEXT NOT NULL UNIQUE,
    model         TEXT NOT NULL,
    category      TEXT NOT NULL CHECK (category IN ('laptop', 'monitor', 'phone', 'tablet', 'accessory')),
    status        TEXT NOT NULL CHECK (status IN ('in_stock', 'assigned', 'repair', 'retired')),
    assigned_to   TEXT,
    purchase_date TEXT,
    warranty_end  TEXT,
    notes         TEXT NOT NULL DEFAULT '',
    updated_at    TEXT NOT NULL,
    -- an asset is assigned to someone exactly when its status is 'assigned'
    CHECK ((status = 'assigned') = (assigned_to IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS idx_assets_assigned_to ON assets (assigned_to);

CREATE TABLE IF NOT EXISTS history (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id INTEGER NOT NULL REFERENCES assets (id),
    at       TEXT NOT NULL,
    actor    TEXT NOT NULL,
    action   TEXT NOT NULL,
    detail   TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_history_asset ON history (asset_id);
"""


class Database:
    def __init__(self, path: str):
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._lock = threading.Lock()
        with self.transaction() as tx:
            tx.executescript(SCHEMA)

    @contextmanager
    def transaction(self):
        """All statements inside succeed together or are rolled back together."""
        with self._lock, self._conn:
            yield self._conn

    def query(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()
