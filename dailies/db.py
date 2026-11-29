"""SQLite catalog for Dailies. This file is the source of truth for the schema."""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS clips (
    id          INTEGER PRIMARY KEY,
    path        TEXT NOT NULL UNIQUE,
    root        TEXT NOT NULL,
    relpath     TEXT NOT NULL,
    size        INTEGER NOT NULL,
    mtime       REAL NOT NULL,
    content_key TEXT,
    dup_of      INTEGER REFERENCES clips(id),
    duration    REAL,
    width       INTEGER,
    height      INTEGER,
    rotation    INTEGER NOT NULL DEFAULT 0,
    fps         REAL,
    vcodec      TEXT,
    acodec      TEXT,
    has_audio   INTEGER NOT NULL DEFAULT 0,
    created     TEXT,
    make        TEXT,
    model       TEXT,
    kind        TEXT NOT NULL DEFAULT 'unknown',
    skip_reason TEXT,
    probed_at   TEXT
);
CREATE INDEX IF NOT EXISTS clips_content_key ON clips(content_key);

CREATE TABLE IF NOT EXISTS mezz (
    clip_id   INTEGER PRIMARY KEY REFERENCES clips(id),
    path      TEXT,
    width     INTEGER,
    height    INTEGER,
    fps       REAL,
    duration  REAL,
    size      INTEGER,
    method    TEXT,
    seconds   REAL,
    error     TEXT,
    built_at  TEXT
);
"""


def now() -> str:
    """UTC timestamp, ISO 8601, second precision."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def db_path(work: str) -> str:
    return os.path.join(work, "catalog.sqlite")


def connect(work: str) -> sqlite3.Connection:
    """Open (creating if needed) the catalog in the work directory."""
    os.makedirs(work, exist_ok=True)
    conn = sqlite3.connect(db_path(work), timeout=60)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    conn.commit()
    return conn
