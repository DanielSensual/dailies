"""Acceptance tests for `dailies reels` (brief B3)."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import helpers  # noqa: E402
from dailies import db, reels  # noqa: E402

REEL_LEN = 8.0


def is_red(p):
    return p[0] > 180 and p[1] < 80 and p[2] < 80


def is_lime(p):
    return p[1] > 180 and p[0] < 80 and p[2] < 80


def is_blue(p):
    return p[2] > 180 and p[0] < 80 and p[1] < 80


class ReelsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = helpers.tmpdir("reels")
        self.root = os.path.join(self.tmp, "footage")
        self.work = os.path.join(self.tmp, "work")
        self.conn = db.connect(self.work)
        self.ids: dict[str, int] = {}
        # (relpath, seconds, colour, portrait)
        for rel, seconds, colour, portrait in (
            ("x/a.mp4", 4.0, "red", False),
            ("x/b.mp4", 2.5, "lime", False),
            ("x/c.mp4", 10.0, "blue", False),
            ("x/d.mp4", 3.0, "white", True),
            ("y/e.mp4", 3.0, "yellow", False),
        ):
            self.add(rel, seconds, colour, portrait)

    def tearDown(self) -> None:
        self.conn.close()
        helpers.rmtree(self.tmp)

    def add(self, rel: str, seconds: float, colour: str, portrait: bool = False, conn=None, work=None) -> int:
        conn = conn or self.conn
        work = work or self.work
        clip_id = helpers.add_fake_clip(conn, self.root, rel, seconds, portrait=portrait)
        proxy = helpers.make_mezz(os.path.join(work, "mezz", "000", "%06d.mp4" % clip_id), seconds, colour, portrait)
        helpers.add_mezz_row(conn, clip_id, proxy)
        self.ids[rel] = clip_id
        return clip_id

    def reel_rows(self, conn=None) -> list[dict]:
        return [dict(r) for r in (conn or self.conn).execute("SELECT * FROM reels ORDER BY id")]

    def items(self, reel_id: int, conn=None) -> list[dict]:
        return [dict(r) for r in (conn or self.conn).execute(
            "SELECT * FROM reel_items WHERE reel_id=? ORDER BY seq", (reel_id,))]

    def test_plan_packs_clips_into_reels(self) -> None:
        self.assertEqual(reels.plan(self.work, reel_len=REEL_LEN), 5)
        rows = self.reel_rows()
        self.assertEqual([r["id"] for r in rows], [1, 2, 3, 4, 5])
        self.assertEqual([r["duration"] for r in rows], [6.5, 5.0, 5.0, 3.0, 3.0])
        self.assertEqual([r["n_items"] for r in rows], [2, 1, 1, 1, 1])
        self.assertEqual([r["orientation"] for r in rows],
                         ["landscape", "landscape", "landscape", "portrait", "landscape"])
        self.assertEqual(rows[0]["group_dir"], os.path.join(os.path.abspath(self.root), "x"))
        self.assertEqual(rows[4]["group_dir"], os.path.join(os.path.abspath(self.root), "y"))
        self.assertTrue(all(r["path"] is None for r in rows))

        a, b, c = self.ids["x/a.mp4"], self.ids["x/b.mp4"], self.ids["x/c.mp4"]
        r1 = self.items(1)
        self.assertEqual([(i["seq"], i["clip_id"], i["reel_start"], i["reel_end"], i["src_start"], i["src_end"])
                          for i in r1], [(0, a, 0.0, 4.0, 0.0, 4.0), (1, b, 4.0, 6.5, 0.0, 2.5)])
        # the 10 s clip is longer than a reel, so it is split into two equal halves
        r2, r3 = self.items(2), self.items(3)
        self.assertEqual([(i["clip_id"], i["reel_start"], i["reel_end"], i["src_start"], i["src_end"]) for i in r2],
                         [(c, 0.0, 5.0, 0.0, 5.0)])
        self.assertEqual([(i["clip_id"], i["reel_start"], i["reel_end"], i["src_start"], i["src_end"]) for i in r3],
                         [(c, 0.0, 5.0, 5.0, 10.0)])
        # planning again adds nothing
        self.assertEqual(reels.plan(self.work, reel_len=REEL_LEN), 0)
        self.assertEqual(len(self.reel_rows()), 5)

    def test_build_renders_every_reel(self) -> None:
        summary = reels.build(self.work, reel_len=REEL_LEN, jobs=2)
        self.assertEqual((summary["planned"], summary["built"], summary["failed"]), (5, 5, 0))
        for r in self.reel_rows():
            expected = os.path.join(os.path.abspath(self.work), "reels", "%05d.mp4" % r["id"])
            self.assertEqual(r["path"], expected)
            self.assertIsNone(r["error"])
            self.assertEqual(r["size"], os.path.getsize(expected))
            self.assertTrue(r["built_at"])
            v = helpers.video_stream(expected)
            size = (288, 512) if r["orientation"] == "portrait" else (512, 288)
            self.assertEqual((int(v["width"]), int(v["height"])), size)
            self.assertEqual((v["codec_name"], v["pix_fmt"], v["r_frame_rate"]), ("h264", "yuv420p", "2/1"))
            a = helpers.audio_stream(expected)
            self.assertEqual((a["codec_name"], int(a["sample_rate"]), int(a["channels"])), ("aac", 16000, 1))
            self.assertAlmostEqual(helpers.duration(expected), r["duration"], delta=0.1)

        reel1 = os.path.join(self.work, "reels", "00001.mp4")
        self.assertTrue(is_red(helpers.pixel(reel1, 0.0, 256, 144)))
        self.assertTrue(is_red(helpers.pixel(reel1, 3.5, 256, 144)))
        self.assertTrue(is_lime(helpers.pixel(reel1, 4.0, 256, 144)))
        self.assertTrue(is_lime(helpers.pixel(reel1, 6.0, 256, 144)))
        self.assertTrue(is_blue(helpers.pixel(os.path.join(self.work, "reels", "00002.mp4"), 0.0, 256, 144)))
        self.assertTrue(is_blue(helpers.pixel(os.path.join(self.work, "reels", "00003.mp4"), 4.5, 256, 144)))

        # the burned-in clock sits in a black box in the top-left corner, even on a white portrait clip
        reel4 = os.path.join(self.work, "reels", "00004.mp4")
        self.assertLess(sum(helpers.pixel(reel4, 1.0, 3, 3)), 120)
        self.assertGreater(sum(helpers.pixel(reel4, 1.0, 144, 256)), 600)

    def test_build_is_resumable(self) -> None:
        reels.build(self.work, reel_len=REEL_LEN, jobs=2)
        again = reels.build(self.work, reel_len=REEL_LEN, jobs=2)
        self.assertEqual((again["planned"], again["built"], again["failed"], again["skipped"]), (0, 0, 0, 5))
        forced = reels.build(self.work, reel_len=REEL_LEN, jobs=2, force=True)
        self.assertEqual(forced["built"], 5)

    def test_new_clips_get_new_reels_and_old_reels_never_change(self) -> None:
        reels.build(self.work, reel_len=REEL_LEN, jobs=2)
        before_rows = self.reel_rows()
        before_items = [self.items(r["id"]) for r in before_rows]
        new_id = self.add("x/f.mp4", 2.0, "red")
        summary = reels.build(self.work, reel_len=REEL_LEN, jobs=2)
        self.assertEqual((summary["planned"], summary["built"], summary["skipped"]), (1, 1, 5))
        rows = self.reel_rows()
        self.assertEqual(len(rows), 6)
        self.assertEqual(rows[:5], before_rows)
        self.assertEqual([self.items(r["id"]) for r in rows[:5]], before_items)
        self.assertEqual([i["clip_id"] for i in self.items(6)], [new_id])

    def test_locate_maps_reel_time_to_source_time(self) -> None:
        reels.plan(self.work, reel_len=REEL_LEN)
        a, b, c = self.ids["x/a.mp4"], self.ids["x/b.mp4"], self.ids["x/c.mp4"]
        hit = reels.locate(self.conn, 1, 0.0)
        self.assertEqual((hit["clip_id"], hit["seq"]), (a, 0))
        self.assertAlmostEqual(hit["src_time"], 0.0)
        hit = reels.locate(self.conn, 1, 5.2)
        self.assertEqual((hit["clip_id"], hit["seq"]), (b, 1))
        self.assertAlmostEqual(hit["src_time"], 1.2)
        self.assertEqual((hit["reel_start"], hit["reel_end"]), (4.0, 6.5))
        hit = reels.locate(self.conn, 3, 2.0)
        self.assertEqual(hit["clip_id"], c)
        self.assertAlmostEqual(hit["src_time"], 7.0)
        # up to one second past the end clamps to the end of the last item
        hit = reels.locate(self.conn, 1, 6.9)
        self.assertEqual(hit["clip_id"], b)
        self.assertAlmostEqual(hit["src_time"], 2.5)
        self.assertIsNone(reels.locate(self.conn, 1, 9.0))
        self.assertIsNone(reels.locate(self.conn, 1, -1.0))
        self.assertIsNone(reels.locate(self.conn, 99, 1.0))

    def test_max_items_and_natural_order(self) -> None:
        work = os.path.join(self.tmp, "work2")
        conn = db.connect(work)
        try:
            ids = {}
            for name in ("c10.mp4", "c2.mp4", "c1.mp4", "c3.mp4", "c20.mp4"):
                ids[name] = self.add("z/" + name, 1.0, "red", conn=conn, work=work)
            self.assertEqual(reels.plan(work, reel_len=60.0, max_items=2), 3)
            rows = self.reel_rows(conn)
            self.assertEqual([r["n_items"] for r in rows], [2, 2, 1])
            order = [i["clip_id"] for r in rows for i in self.items(r["id"], conn)]
            self.assertEqual(order, [ids[n] for n in ("c1.mp4", "c2.mp4", "c3.mp4", "c10.mp4", "c20.mp4")])
        finally:
            conn.close()

    def test_skipped_and_failed_clips_are_left_out(self) -> None:
        self.conn.execute("UPDATE clips SET skip_reason='duplicate' WHERE id=?", (self.ids["x/b.mp4"],))
        self.conn.execute("UPDATE mezz SET error='boom', path=NULL WHERE clip_id=?", (self.ids["y/e.mp4"],))
        self.conn.commit()
        reels.plan(self.work, reel_len=REEL_LEN)
        used = {r[0] for r in self.conn.execute("SELECT DISTINCT clip_id FROM reel_items")}
        self.assertEqual(used, {self.ids["x/a.mp4"], self.ids["x/c.mp4"], self.ids["x/d.mp4"]})

    def test_missing_proxy_fails_only_that_reel(self) -> None:
        reels.plan(self.work, reel_len=REEL_LEN)
        os.remove(os.path.join(self.work, "mezz", "000", "%06d.mp4" % self.ids["y/e.mp4"]))
        summary = reels.build(self.work, reel_len=REEL_LEN, jobs=2)
        self.assertEqual((summary["built"], summary["failed"]), (4, 1))
        bad = self.reel_rows()[4]
        self.assertTrue(bad["error"])
        self.assertIsNone(bad["path"])

    def test_a_long_reel_is_checked_on_its_picture(self) -> None:
        # Found on the real archive: three reels came out with the picture exactly on plan (95.000 s,
        # 190 frames) and the sound 0.13 s longer, and the old check on the file's overall duration
        # rejected them. The burned-in clock lives on the picture, so the picture must match the plan
        # to 0.1 s; the sound may run a little long.
        work = os.path.join(self.tmp, "work95")
        conn = db.connect(work)
        try:
            for i in range(5):
                self.add("z/p%d.mp4" % i, 19.0, "red", conn=conn, work=work)
            summary = reels.build(work, reel_len=200.0, jobs=1)
            self.assertEqual((summary["built"], summary["failed"]), (1, 0))
            row = dict(conn.execute("SELECT * FROM reels").fetchone())
            self.assertIsNone(row["error"])
            self.assertAlmostEqual(row["duration"], 95.0)
            self.assertAlmostEqual(float(helpers.video_stream(row["path"])["duration"]), 95.0, delta=0.1)
        finally:
            conn.close()

    def test_picture_and_sound_checks(self) -> None:
        self.assertTrue(reels.duration_ok(95.0, 95.132, 95.0))     # padded audio is fine
        self.assertTrue(reels.duration_ok(95.05, None, 95.0))      # no audio stream at all
        self.assertFalse(reels.duration_ok(95.2, 95.2, 95.0))      # the picture itself is off
        self.assertFalse(reels.duration_ok(95.0, 96.0, 95.0))      # the sound is a second off
        self.assertFalse(reels.duration_ok(None, 95.0, 95.0))      # no picture

    def test_cli(self) -> None:
        proc = subprocess.run(
            [sys.executable, "-m", "dailies", "reels", "--work", self.work, "--reel-len", "8", "--jobs", "2"],
            cwd=helpers.REPO, capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("5 planned, 5 built, 0 failed", proc.stdout)
        self.assertEqual(len(self.reel_rows()), 5)


if __name__ == "__main__":
    unittest.main()
