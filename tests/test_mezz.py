"""Acceptance tests for `dailies mezz` (brief B2)."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import helpers  # noqa: E402
from dailies import db, mezz  # noqa: E402


class MezzTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = helpers.tmpdir("mezz")
        self.root = os.path.join(self.tmp, "footage")
        self.work = os.path.join(self.tmp, "work")
        # keyframe every 0.5 s, like a camera original
        self.land = helpers.make_clip(os.path.join(self.root, "land.mp4"), seconds=4, size="1280x720", gop=15)
        # one keyframe for the whole clip, like a web export
        self.longgop = helpers.make_clip(os.path.join(self.root, "longgop.mp4"), seconds=6, size="1280x720", gop=300)
        # portrait, no audio track
        self.port = helpers.make_clip(os.path.join(self.root, "port.mp4"), seconds=3, size="720x1280", audio=False, gop=15)
        self.conn = db.connect(self.work)
        self.ids = {name: helpers.add_clip_row(self.conn, path, self.root)
                    for name, path in (("land", self.land), ("longgop", self.longgop), ("port", self.port))}

    def tearDown(self) -> None:
        self.conn.close()
        helpers.rmtree(self.tmp)

    def row(self, name: str) -> dict:
        r = self.conn.execute("SELECT * FROM mezz WHERE clip_id=?", (self.ids[name],)).fetchone()
        self.assertIsNotNone(r, f"no mezz row for {name}")
        return dict(r)

    def check_proxy(self, name: str, source: str, size: tuple[int, int], method: str) -> None:
        r = self.row(name)
        self.assertIsNone(r["error"])
        clip_id = self.ids[name]
        expected = os.path.join(os.path.abspath(self.work), "mezz", "%03d" % (clip_id // 1000), "%06d.mp4" % clip_id)
        self.assertEqual(r["path"], expected)
        self.assertTrue(os.path.isfile(expected))
        v = helpers.video_stream(expected)
        self.assertEqual((int(v["width"]), int(v["height"])), size)
        self.assertEqual(v["codec_name"], "h264")
        self.assertEqual(v["pix_fmt"], "yuv420p")
        self.assertEqual(v["r_frame_rate"], "2/1")
        flags = helpers.keyframe_flags(expected)
        self.assertTrue(flags and all(flags), "every proxy frame must be a keyframe")
        a = helpers.audio_stream(expected)
        self.assertIsNotNone(a, "proxy must always have an audio track")
        self.assertEqual((a["codec_name"], int(a["sample_rate"]), int(a["channels"])), ("aac", 16000, 1))
        self.assertAlmostEqual(helpers.duration(expected), helpers.duration(source), delta=0.25)
        self.assertEqual(r["method"], method)
        self.assertEqual((r["width"], r["height"]), size)
        self.assertAlmostEqual(r["fps"], 2.0, places=3)
        self.assertAlmostEqual(r["duration"], helpers.duration(expected), delta=0.05)
        self.assertEqual(r["size"], os.path.getsize(expected))
        self.assertGreater(r["seconds"], 0)
        self.assertTrue(r["built_at"])

    def test_keyframe_interval(self) -> None:
        self.assertAlmostEqual(mezz.keyframe_interval(self.land), 0.5, delta=0.1)
        long_interval = mezz.keyframe_interval(self.longgop)
        self.assertTrue(long_interval is None or long_interval > 1.2)

    def test_build_proxies(self) -> None:
        summary = mezz.build(self.work, jobs=2)
        self.assertEqual((summary["built"], summary["failed"]), (3, 0))
        self.check_proxy("land", self.land, (512, 288), "keyframes")
        self.check_proxy("longgop", self.longgop, (512, 288), "full")
        self.check_proxy("port", self.port, (288, 512), "keyframes")

    def test_resume_and_force(self) -> None:
        mezz.build(self.work, jobs=2)
        again = mezz.build(self.work, jobs=2)
        self.assertEqual((again["built"], again["failed"]), (0, 0))
        forced = mezz.build(self.work, jobs=2, force=True)
        self.assertEqual(forced["built"], 3)

    def test_limit(self) -> None:
        first = mezz.build(self.work, jobs=1, limit=2)
        self.assertEqual(first["built"], 2)
        rest = mezz.build(self.work, jobs=1)
        self.assertEqual(rest["built"], 1)

    def test_bad_clip_does_not_stop_the_run(self) -> None:
        os.remove(self.longgop)
        summary = mezz.build(self.work, jobs=2)
        self.assertEqual((summary["built"], summary["failed"]), (2, 1))
        bad = self.row("longgop")
        self.assertTrue(bad["error"])
        self.assertIsNone(bad["path"])
        self.check_proxy("land", self.land, (512, 288), "keyframes")
        # a failed clip is retried on the next run
        retry = mezz.build(self.work, jobs=2)
        self.assertEqual((retry["built"], retry["failed"]), (0, 1))

    def test_skipped_clips_get_no_proxy(self) -> None:
        self.conn.execute("UPDATE clips SET skip_reason='duplicate' WHERE id=?", (self.ids["port"],))
        self.conn.commit()
        summary = mezz.build(self.work, jobs=2)
        self.assertEqual(summary["built"], 2)
        r = self.conn.execute("SELECT * FROM mezz WHERE clip_id=?", (self.ids["port"],)).fetchone()
        self.assertIsNone(r)

    def test_unreadable_audio_falls_back_to_silence(self) -> None:
        # The catalog says this clip has audio but the file has none. It stands in for real camera files whose
        # audio track yields no packets: the proxy must still be built, with a silent track.
        self.conn.execute("UPDATE clips SET has_audio=1 WHERE id=?", (self.ids["port"],))
        self.conn.commit()
        summary = mezz.build(self.work, jobs=2)
        self.assertEqual((summary["built"], summary["failed"]), (3, 0))
        self.check_proxy("port", self.port, (288, 512), "keyframes")

    def test_duration_tolerance(self) -> None:
        # a 2 fps proxy can run up to half a second longer than its source
        self.assertTrue(mezz.duration_ok(27.5, 27.101))
        self.assertTrue(mezz.duration_ok(3.0, 3.0))
        self.assertTrue(mezz.duration_ok(1000.0, 1009.0))   # 1% on long clips
        self.assertFalse(mezz.duration_ok(10.0, 10.7))
        self.assertFalse(mezz.duration_ok(4.0, 8.0))

    def test_cli(self) -> None:
        proc = subprocess.run([sys.executable, "-m", "dailies", "mezz", "--work", self.work, "--jobs", "2"],
                              cwd=helpers.REPO, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("3 built", proc.stdout)
        self.check_proxy("land", self.land, (512, 288), "keyframes")


if __name__ == "__main__":
    unittest.main()
