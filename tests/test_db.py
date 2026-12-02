"""Acceptance tests for the catalog module `dailies/db.py` (brief B19). No network."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import helpers  # noqa: E402
from dailies import db  # noqa: E402

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "schema.json")


def describe(conn: sqlite3.Connection) -> dict:
    """The catalog's shape, in the form stored in tests/fixtures/schema.json."""
    out: dict = {"tables": {}, "indexes": {}, "virtual": {}}
    rows = conn.execute("SELECT name, type, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()
    for name, kind, sql in [(r[0], r[1], r[2]) for r in rows]:
        if kind == "table" and sql.upper().startswith("CREATE VIRTUAL"):
            out["virtual"][name] = [c[1] for c in conn.execute(f"PRAGMA table_info({name})")]
        elif kind == "table" and not name.startswith("search_"):
            out["tables"][name] = [[c[1], c[2].upper(), c[3], c[4], c[5]] for c in conn.execute(f"PRAGMA table_info({name})")]
        elif kind == "index":
            out["indexes"][name] = [c[2] for c in conn.execute(f"PRAGMA index_info({name})")]
    return out


class DbTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = helpers.tmpdir("db")
        self.addCleanup(helpers.rmtree, self.tmp)

    def test_schema_matches_the_recorded_catalog(self) -> None:
        """Catalogs written during the recorded run must stay readable: same tables, columns, order, defaults."""
        conn = db.connect(os.path.join(self.tmp, "w"))
        self.addCleanup(conn.close)
        with open(FIXTURE, encoding="utf-8") as fh:
            want = json.load(fh)
        got = json.loads(json.dumps(describe(conn)))
        self.assertEqual(sorted(got["tables"]), sorted(want["tables"]))
        for name in want["tables"]:
            self.assertEqual(got["tables"][name], want["tables"][name], name)
        self.assertEqual(got["indexes"], want["indexes"])
        self.assertEqual(got["virtual"], want["virtual"])

    def test_connect_creates_the_folder_and_is_repeatable(self) -> None:
        work = os.path.join(self.tmp, "a", "b")
        conn = db.connect(work)
        self.assertEqual(db.db_path(work), os.path.join(work, "catalog.sqlite"))
        self.assertTrue(os.path.isfile(db.db_path(work)))
        conn.execute("INSERT INTO scope_rules (action, pattern, added_at) VALUES ('include', '/x', ?)", (db.now(),))
        conn.commit()
        conn.close()
        again = db.connect(work)
        self.addCleanup(again.close)
        self.assertEqual(again.execute("SELECT COUNT(*) FROM scope_rules").fetchone()[0], 1)

    def test_connection_settings(self) -> None:
        conn = db.connect(self.tmp)
        self.addCleanup(conn.close)
        self.assertIs(conn.row_factory, sqlite3.Row)
        self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
        self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        self.assertGreaterEqual(conn.execute("PRAGMA busy_timeout").fetchone()[0], 60000)
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO mezz (clip_id) VALUES (999)")
            conn.commit()

    def test_search_stems_words(self) -> None:
        conn = db.connect(self.tmp)
        self.addCleanup(conn.close)
        conn.execute("INSERT INTO search (body, kind, clip_id, reel_id, seq, src_time) VALUES ('two people dancing', 'moment', 1, 1, 0, 2.0)")
        hit = conn.execute("SELECT clip_id FROM search WHERE search MATCH 'dance'").fetchall()
        self.assertEqual(len(hit), 1)

    def test_now_is_utc_to_the_second(self) -> None:
        self.assertRegex(db.now(), r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        self.assertTrue(re.match(r"^20\d\d", db.now()))

    def test_an_older_catalog_gains_missing_tables(self) -> None:
        """Opening a catalog made before a table existed adds the table and keeps the data."""
        work = os.path.join(self.tmp, "old")
        conn = db.connect(work)
        conn.execute("INSERT INTO answers (question, mode, result) VALUES ('q', 'ask', '{}')")
        conn.execute("DROP TABLE labels")
        conn.commit()
        conn.close()
        again = db.connect(work)
        self.addCleanup(again.close)
        self.assertEqual(again.execute("SELECT COUNT(*) FROM labels").fetchone()[0], 0)
        self.assertEqual(again.execute("SELECT question FROM answers").fetchone()[0], "q")


if __name__ == "__main__":
    unittest.main()
