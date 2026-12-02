"""The catalog: schema and connection for `catalog.sqlite`.

This file is the source of truth for the schema. Every stage reads and
writes the catalog through :func:`connect`; :data:`SCHEMA` creates the
tables, indexes and the full-text `search` table idempotently, so an
older catalog opens unchanged and gains whatever it is missing.
"""

from __future__ import annotations

import datetime
import os
import sqlite3

SCHEMA = """
-- clips: one row per video file found by scan, with ffprobe metadata.
CREATE TABLE IF NOT EXISTS clips (
    id           INTEGER PRIMARY KEY,
    path         TEXT    NOT NULL UNIQUE,
    root         TEXT    NOT NULL,
    relpath      TEXT    NOT NULL,
    size         INTEGER NOT NULL,
    mtime        REAL    NOT NULL,
    content_key  TEXT,
    dup_of       INTEGER REFERENCES clips (id),
    duration     REAL,
    width        INTEGER,
    height       INTEGER,
    rotation     INTEGER NOT NULL DEFAULT 0,
    fps          REAL,
    vcodec       TEXT,
    acodec       TEXT,
    has_audio    INTEGER NOT NULL DEFAULT 0,
    created      TEXT,
    make         TEXT,
    model        TEXT,
    kind         TEXT    NOT NULL DEFAULT 'unknown',
    skip_reason  TEXT,
    probed_at    TEXT
);
-- mezz: one small proxy (mezzanine) built per clip, or its build error.
CREATE TABLE IF NOT EXISTS mezz (
    clip_id  INTEGER PRIMARY KEY REFERENCES clips (id),
    path     TEXT,
    width    INTEGER,
    height   INTEGER,
    fps      REAL,
    duration REAL,
    size     INTEGER,
    method   TEXT,
    seconds  REAL,
    error    TEXT,
    built_at TEXT
);
-- reels: one ~3-minute watch reel packed from mezzanines.
CREATE TABLE IF NOT EXISTS reels (
    id          INTEGER PRIMARY KEY,
    orientation TEXT  NOT NULL,
    group_dir   TEXT  NOT NULL,
    duration    REAL  NOT NULL,
    n_items     INTEGER NOT NULL,
    path        TEXT,
    size        INTEGER,
    error       TEXT,
    built_at    TEXT
);
-- reel_items: ordered membership of a reel, with reel and source time ranges.
CREATE TABLE IF NOT EXISTS reel_items (
    reel_id    INTEGER NOT NULL REFERENCES reels (id),
    seq        INTEGER NOT NULL,
    clip_id    INTEGER NOT NULL REFERENCES clips (id),
    reel_start REAL    NOT NULL,
    reel_end   REAL    NOT NULL,
    src_start  REAL    NOT NULL,
    src_end    REAL    NOT NULL,
    PRIMARY KEY (reel_id, seq)
);
-- ledger: every cent spent or reserved, written only by the governor.
CREATE TABLE IF NOT EXISTS ledger (
    id                 INTEGER PRIMARY KEY,
    ts                 TEXT  NOT NULL,
    stage              TEXT  NOT NULL,
    ref                TEXT,
    model              TEXT  NOT NULL,
    status             TEXT  NOT NULL,
    est_input_tokens   INTEGER,
    max_output_tokens  INTEGER,
    reserved_usd       REAL  NOT NULL DEFAULT 0,
    input_tokens       INTEGER NOT NULL DEFAULT 0,
    cached_tokens      INTEGER NOT NULL DEFAULT 0,
    output_tokens      INTEGER NOT NULL DEFAULT 0,
    reasoning_tokens   INTEGER NOT NULL DEFAULT 0,
    cost_usd           REAL  NOT NULL DEFAULT 0,
    response_id        TEXT,
    latency            REAL,
    error              TEXT,
    note               TEXT
);
-- uploads: remote storage id for an uploaded reel.
CREATE TABLE IF NOT EXISTS uploads (
    reel_id     INTEGER PRIMARY KEY REFERENCES reels (id),
    file_id     TEXT    NOT NULL,
    bytes       INTEGER,
    uploaded_at TEXT
);
-- watches: watch status and raw response for one reel.
CREATE TABLE IF NOT EXISTS watches (
    reel_id        INTEGER PRIMARY KEY REFERENCES reels (id),
    status         TEXT    NOT NULL,
    ledger_id      INTEGER,
    prompt_version TEXT,
    raw            TEXT,
    error          TEXT,
    watched_at     TEXT
);
-- logs: the structured per-clip log Ember wrote about a reel.
CREATE TABLE IF NOT EXISTS logs (
    reel_id     INTEGER NOT NULL REFERENCES reels (id),
    seq         INTEGER NOT NULL,
    clip_id     INTEGER NOT NULL REFERENCES clips (id),
    kind        TEXT,
    summary     TEXT,
    setting     TEXT,
    people      TEXT,
    speech      TEXT,
    language    TEXT,
    quality     TEXT,
    sounds      TEXT,
    screen_text TEXT,
    tags        TEXT,
    PRIMARY KEY (reel_id, seq)
);
-- moments: notable moments at a reel/src time, kept for search and labels.
CREATE TABLE IF NOT EXISTS moments (
    id        INTEGER PRIMARY KEY,
    reel_id   INTEGER NOT NULL REFERENCES reels (id),
    seq       INTEGER NOT NULL,
    clip_id   INTEGER NOT NULL REFERENCES clips (id),
    kind      TEXT    NOT NULL,
    reel_time REAL    NOT NULL,
    src_time  REAL    NOT NULL,
    text      TEXT    NOT NULL
);
-- passes: additional named analysis passes over a reel.
CREATE TABLE IF NOT EXISTS passes (
    reel_id   INTEGER NOT NULL REFERENCES reels (id),
    name      TEXT    NOT NULL,
    status    TEXT    NOT NULL,
    ledger_id INTEGER,
    found     INTEGER NOT NULL DEFAULT 0,
    stored    INTEGER NOT NULL DEFAULT 0,
    raw       TEXT,
    error     TEXT,
    at        TEXT,
    PRIMARY KEY (reel_id, name)
);
-- answers: stored Q&A results with their cost.
CREATE TABLE IF NOT EXISTS answers (
    id         INTEGER PRIMARY KEY,
    question   TEXT  NOT NULL,
    mode       TEXT  NOT NULL,
    result     TEXT  NOT NULL,
    cost_usd   REAL  NOT NULL DEFAULT 0,
    created_at TEXT
);
-- scope_rules: the owner's include/exclude rules for what Ember may watch.
CREATE TABLE IF NOT EXISTS scope_rules (
    id       INTEGER PRIMARY KEY,
    action   TEXT  NOT NULL,
    pattern  TEXT  NOT NULL,
    note     TEXT,
    added_at TEXT  NOT NULL
);
-- labels: hand-checked sample verdicts on Ember's logged claims.
CREATE TABLE IF NOT EXISTS labels (
    id         INTEGER PRIMARY KEY,
    sample     TEXT    NOT NULL,
    claim      TEXT    NOT NULL,
    clip_id    INTEGER NOT NULL REFERENCES clips (id),
    reel_id    INTEGER,
    seq        INTEGER,
    moment_id  INTEGER,
    src_time   REAL,
    text       TEXT    NOT NULL,
    verdict    TEXT,
    note       TEXT,
    marked_at  TEXT
);
CREATE INDEX IF NOT EXISTS clips_content_key ON clips (content_key);
CREATE INDEX IF NOT EXISTS labels_sample ON labels (sample);
CREATE INDEX IF NOT EXISTS logs_clip ON logs (clip_id);
CREATE INDEX IF NOT EXISTS moments_clip ON moments (clip_id);
CREATE INDEX IF NOT EXISTS moments_reel ON moments (reel_id);
CREATE INDEX IF NOT EXISTS reel_items_clip ON reel_items (clip_id);
CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(
    body,
    kind     UNINDEXED,
    clip_id  UNINDEXED,
    reel_id  UNINDEXED,
    seq      UNINDEXED,
    src_time UNINDEXED,
    tokenize = 'porter unicode61'
);
"""


def now() -> str:
    """The current UTC time as `YYYY-MM-DDTHH:MM:SSZ`."""
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def db_path(work: str) -> str:
    """`<work>/catalog.sqlite`."""
    return os.path.join(work, "catalog.sqlite")


def connect(work: str) -> sqlite3.Connection:
    """Open the catalog in `work`, creating it and the schema if needed.

    Several processes write to it at once, so the connection uses a
    60-second busy timeout, `row_factory = sqlite3.Row`, WAL journal
    mode and foreign keys ON; the schema is applied and committed
    before returning.
    """
    os.makedirs(work, exist_ok=True)
    conn = sqlite3.connect(db_path(work), timeout=60)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    conn.commit()
    return conn
