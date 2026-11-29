"""Acceptance tests for `dailies accuracy` (brief B14). No network."""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import helpers  # noqa: E402
from dailies import accuracy, db, watch  # noqa: E402


def entry(n: int, summary: str, moments=(), quotes=()) -> dict:
    return {"n": n, "kind": "broll", "summary": summary, "setting": "", "people": "", "speech": "none",
            "language": "", "quality": [], "moments": [{"tc": tc, "text": t} for tc, t in moments],
            "quotes": [{"tc": tc, "text": t} for tc, t in quotes], "sounds": [], "text": [], "tags": []}


RAW1 = {"clips": [
    entry(1, "A man casts a line from a pier.",
          moments=[("00:05", "casts the line"), ("00:30", "reels in"), ("01:30", "out of range"), ("xx", "unparseable")],
          quotes=[("00:40", "got one")]),
    entry(2, "A woman laughs at the camera.", moments=[("01:05", "laughs")], quotes=[("01:20", "stop filming")]),
    entry(5, "there is no fifth clip", moments=[("00:10", "ghost")]),
], "hits": []}
SPEECH1 = {"clips": [], "hits": [
    {"n": 1, "tc": "00:40", "text": "got one"},
    {"n": 2, "tc": "01:21", "text": "stop filming please"},
    {"n": 2, "tc": "00:10", "text": "outside clip two"},
    {"n": 9, "tc": "00:10", "text": "no such clip"},
]}
RAW2 = {"clips": [
    entry(1, "A private moment that is out of scope.", moments=[("00:03", "private")]),
    entry(2, "Waves roll onto the beach.", moments=[("00:30", "a big wave breaks")], quotes=[("00:45", "look at that")]),
], "hits": []}


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


class AccuracyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = helpers.tmpdir("acc")
        self.root = os.path.join(self.tmp, "footage")
        self.work = os.path.join(self.tmp, "work")
        self.conn = db.connect(self.work)
        c = self.conn
        self.a = helpers.add_fake_clip(c, self.root, "pier/a.mp4", 60.0)
        self.b = helpers.add_fake_clip(c, self.root, "pier/b.mp4", 30.0)
        self.c = helpers.add_fake_clip(c, self.root, "private/c.mp4", 20.0)
        self.d = helpers.add_fake_clip(c, self.root, "beach/d.mp4", 40.0)
        c.execute("UPDATE clips SET skip_reason='excluded' WHERE id=?", (self.c,))
        for reel_id, duration, n in ((1, 90.0, 2), (2, 60.0, 2), (3, 30.0, 1)):
            c.execute("INSERT INTO reels (id, orientation, group_dir, duration, n_items, path) VALUES (?,?,?,?,?,?)",
                      (reel_id, "landscape", self.root, duration, n, "/nowhere/%05d.mp4" % reel_id))
        for row in ((1, 0, self.a, 0.0, 60.0, 0.0, 60.0), (1, 1, self.b, 60.0, 90.0, 0.0, 30.0),
                    (2, 0, self.c, 0.0, 20.0, 0.0, 20.0), (2, 1, self.d, 20.0, 60.0, 0.0, 40.0),
                    (3, 0, self.d, 0.0, 30.0, 0.0, 30.0)):
            c.execute("INSERT INTO reel_items (reel_id, seq, clip_id, reel_start, reel_end, src_start, src_end)"
                      " VALUES (?,?,?,?,?,?,?)", row)
        c.execute("INSERT INTO watches (reel_id, status, raw, watched_at) VALUES (1, 'ok', ?, ?)", (json.dumps(RAW1), db.now()))
        c.execute("INSERT INTO watches (reel_id, status, raw, watched_at) VALUES (2, 'ok', ?, ?)", (json.dumps(RAW2), db.now()))
        c.execute("INSERT INTO watches (reel_id, status, raw, watched_at) VALUES (3, 'invalid', ?, ?)", ("{not json", db.now()))
        c.execute("INSERT INTO passes (reel_id, name, status, raw, at) VALUES (1, 'speech', 'ok', ?, ?)",
                  (json.dumps(SPEECH1), db.now()))
        c.commit()
        watch.store_log(c, 1, RAW1)
        watch.store_log(c, 2, RAW2)

    def tearDown(self) -> None:
        self.conn.close()
        helpers.rmtree(self.tmp)

    def test_timecode_validation_counts_every_timecode_ember_returned(self) -> None:
        v = accuracy.tc_validation(self.conn)
        self.assertEqual((v["checked"], v["valid"], v["unparseable"], v["out_of_range"], v["bad_clip"]), (15, 10, 1, 2, 2))
        self.assertAlmostEqual(v["share"], 10 / 15)
        self.assertEqual((v["by_pass"]["watch"]["checked"], v["by_pass"]["watch"]["valid"]), (11, 8))
        self.assertEqual((v["by_pass"]["speech"]["checked"], v["by_pass"]["speech"]["valid"]), (4, 2))
        self.assertAlmostEqual(v["by_pass"]["speech"]["share"], 0.5)

    def test_sample_is_stratified_seeded_and_never_shows_excluded_footage(self) -> None:
        got = accuracy.sample(self.conn, 8, name="v1", seed=3)
        self.assertEqual(len(got), 8)
        claims = [g["claim"] for g in got]
        self.assertEqual((claims.count("summary"), claims.count("quote"), claims.count("moment")), (2, 2, 4))
        self.assertNotIn(self.c, [g["clip_id"] for g in got])
        for g in got:
            self.assertEqual(g["sample"], "v1")
            self.assertIsNone(g["verdict"])
            self.assertTrue(g["text"])
            self.assertIn(g["clip_id"], (self.a, self.b, self.d))
            self.assertIn(g["relpath"], ("pier/a.mp4", "pier/b.mp4", "beach/d.mp4"))
            if g["claim"] == "summary":
                self.assertIsNone(g["moment_id"])
                self.assertEqual(g["src_time"], g["item_start"])
            else:
                self.assertIsNotNone(g["moment_id"])
                self.assertTrue(g["item_start"] <= g["src_time"] <= g["item_end"])
        # the four moment claims are exactly the four in-scope moments
        self.assertEqual(sorted(g["text"] for g in got if g["claim"] == "moment"),
                         ["a big wave breaks", "casts the line", "laughs", "reels in"])
        # asking again returns the same sample; the same seed on a new name picks the same claims
        self.assertEqual([g["id"] for g in accuracy.sample(self.conn, 8, name="v1", seed=99)], [g["id"] for g in got])
        twin = accuracy.sample(self.conn, 8, name="v2", seed=3)
        key = lambda g: (g["claim"], g["clip_id"], g["src_time"], g["text"])  # noqa: E731
        self.assertEqual([key(g) for g in twin], [key(g) for g in got])
        self.assertEqual(len(accuracy.labels(self.conn, "v1")), 8)
        self.assertEqual(accuracy.labels(self.conn, "nope"), [])

    def test_a_small_pool_gives_what_it_has(self) -> None:
        got = accuracy.sample(self.conn, 40, name="all", seed=1)
        claims = [g["claim"] for g in got]
        self.assertEqual((claims.count("summary"), claims.count("quote"), claims.count("moment")), (3, 3, 4))

    def test_mark(self) -> None:
        first = accuracy.sample(self.conn, 8, name="v1", seed=3)[0]
        marked = accuracy.mark(self.conn, first["id"], "right", note="checked on the clip")
        self.assertEqual((marked["verdict"], marked["note"]), ("right", "checked on the clip"))
        self.assertTrue(marked["marked_at"])
        cleared = accuracy.mark(self.conn, first["id"], None)
        self.assertIsNone(cleared["verdict"])
        self.assertIsNone(cleared["marked_at"])
        with self.assertRaises(ValueError):
            accuracy.mark(self.conn, first["id"], "maybe")
        self.assertIsNone(accuracy.mark(self.conn, 9999, "right"))

    def test_report(self) -> None:
        got = accuracy.sample(self.conn, 8, name="v1", seed=3)
        by = {"summary": [], "moment": [], "quote": []}
        for g in got:
            by[g["claim"]].append(g["id"])
        verdicts = {"summary": ["right", "wrong"], "moment": ["right", "right", "off_time", "wrong"], "quote": ["right"]}
        for claim, ids in by.items():
            for label_id, verdict in zip(ids, verdicts[claim]):
                accuracy.mark(self.conn, label_id, verdict)
        rep = accuracy.report(self.conn, "v1")
        self.assertEqual((rep["sample"], rep["total"], rep["marked"]), ("v1", 8, 7))
        m = rep["by_claim"]["moment"]
        self.assertEqual((m["marked"], m["right"], m["off_time"], m["wrong"]), (4, 2, 1, 1))
        self.assertAlmostEqual(m["precision"], 0.5)
        self.assertAlmostEqual(m["content_precision"], 0.75)
        lo, hi = wilson(2, 4)
        self.assertAlmostEqual(m["precision_low"], lo, places=4)
        self.assertAlmostEqual(m["precision_high"], hi, places=4)
        q = rep["by_claim"]["quote"]
        self.assertEqual((q["marked"], q["right"]), (1, 1))
        self.assertAlmostEqual(q["precision_high"], 1.0)
        o = rep["overall"]
        self.assertEqual((o["marked"], o["right"], o["off_time"], o["wrong"]), (7, 4, 1, 2))
        self.assertAlmostEqual(o["precision"], 4 / 7)
        self.assertAlmostEqual(o["content_precision"], 5 / 7)
        self.assertEqual(rep["timecodes"], accuracy.tc_validation(self.conn))
        text = accuracy.format_report(rep)
        self.assertIn("precision", text)
        self.assertIn("timecodes", text)

    def test_report_with_nothing_marked(self) -> None:
        accuracy.sample(self.conn, 8, name="v1", seed=3)
        rep = accuracy.report(self.conn, "v1")
        self.assertEqual(rep["marked"], 0)
        for part in list(rep["by_claim"].values()) + [rep["overall"]]:
            self.assertIsNone(part["precision"])
            self.assertIsNone(part["precision_low"])
        self.assertTrue(accuracy.format_report(rep))

    def test_cli(self) -> None:
        def cli(*args):
            return subprocess.run([sys.executable, "-m", "dailies", "accuracy", "--work", self.work, *args],
                                  cwd=helpers.REPO, capture_output=True, text=True)
        p = cli("--sample", "8", "--seed", "3", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        rep = json.loads(p.stdout)
        self.assertEqual((rep["sample"], rep["total"], rep["marked"]), ("v1", 8, 0))
        first = accuracy.labels(self.conn, "v1")[0]
        p = cli("--mark", str(first["id"]), "right")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(accuracy.labels(self.conn, "v1")[0]["verdict"], "right")
        self.assertEqual(cli("--mark", str(first["id"]), "maybe").returncode, 1)
        plain = cli()
        self.assertEqual(plain.returncode, 0, plain.stderr)
        self.assertIn("precision", plain.stdout)


if __name__ == "__main__":
    unittest.main()
