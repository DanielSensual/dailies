"""Acceptance tests for brief B18: hardware decoding with a software fallback, previews rendered ahead
of the click, a label that fits a portrait canvas. No sockets, no network."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import helpers  # noqa: E402
from dailies import cut, db, serve  # noqa: E402


def preview_name(clip_id: int, t: float, d: float = 8.0) -> str:
    start = max(0.0, t - 1.0)
    return "%06d-%06d-%04d.mp4" % (clip_id, int(round(start * 10)), int(round(d * 10)))


class SpeedTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = helpers.tmpdir("speed")
        self.root = os.path.join(self.tmp, "footage")
        self.work = os.path.join(self.tmp, "work")
        self.conn = db.connect(self.work)
        self.wide_path = helpers.make_clip(os.path.join(self.root, "wide.mp4"), seconds=6, size="640x360")
        self.tall_path = helpers.make_clip(os.path.join(self.root, "tall.mp4"), seconds=4, size="360x640")
        self.private_path = helpers.make_clip(os.path.join(self.root, "client.mp4"), seconds=3, size="640x360")
        self.wide = helpers.add_clip_row(self.conn, self.wide_path, self.root)
        self.tall = helpers.add_clip_row(self.conn, self.tall_path, self.root)
        self.private = helpers.add_clip_row(self.conn, self.private_path, self.root)
        self.gone = helpers.add_fake_clip(self.conn, self.root, "gone.mp4", 10.0)
        self.conn.execute("UPDATE clips SET skip_reason='excluded' WHERE id=?", (self.private,))
        self.conn.commit()
        self.saved_hwaccel = cut.hwaccel_args

    def tearDown(self) -> None:
        cut.hwaccel_args = self.saved_hwaccel
        self.conn.close()
        helpers.rmtree(self.tmp)

    def previews(self) -> list[str]:
        folder = os.path.join(self.work, "previews")
        return sorted(n for n in os.listdir(folder) if n.endswith(".mp4") and ".part" not in n) if os.path.isdir(folder) else []

    def answer(self, results: list[dict]) -> int:
        payload = {"question": "q", "mode": "index", "results": results}
        cur = self.conn.execute("INSERT INTO answers (question, mode, result, cost_usd, created_at) VALUES (?,?,?,?,?)",
                                ("q", "index", json.dumps(payload), 0.0, db.now()))
        self.conn.commit()
        return int(cur.lastrowid)

    # --- cut -----------------------------------------------------------------------------------

    def test_hardware_decoding_is_probed_once(self) -> None:
        first = cut.hwaccel_args()
        self.assertIn(first, ([], ["-hwaccel", "videotoolbox"]))
        self.assertEqual(cut.hwaccel_args(), first)
        listed = subprocess.run(["ffmpeg", "-hide_banner", "-hwaccels"], capture_output=True, text=True).stdout.split()
        if "videotoolbox" in listed:
            self.assertEqual(first, ["-hwaccel", "videotoolbox"])
        else:
            self.assertEqual(first, [])

    def test_label_size_follows_the_shorter_side(self) -> None:
        self.assertEqual(cut.label_fontsize(1080, 1920), 36)
        self.assertEqual(cut.label_fontsize(1920, 1080), 36)
        self.assertEqual(cut.label_fontsize(640, 360), 12)
        self.assertEqual(cut.label_fontsize(100, 100), 10)

    def test_cut_falls_back_to_software_decoding(self) -> None:
        cut.hwaccel_args = lambda: ["-hwaccel", "no_such_accelerator"]
        aid = self.answer([
            {"rank": 1, "source": "index", "verified": True, "kind": "moment", "text": "a", "why": "",
             "clip_id": self.wide, "path": self.wide_path, "relpath": "wide.mp4", "duration": 6.0,
             "src_time": 2.0, "reel_id": 1, "seq": 0, "reel_time": 2.0},
            {"rank": 2, "source": "index", "verified": True, "kind": "moment", "text": "b", "why": "",
             "clip_id": self.tall, "path": self.tall_path, "relpath": "tall.mp4", "duration": 4.0,
             "src_time": 2.0, "reel_id": 1, "seq": 1, "reel_time": 2.0},
        ])
        summary = cut.cut(self.work, aid, pre=1.0, post=1.0, size="640x360", label=True)
        self.assertEqual((summary["segments"], summary["skipped"]), (2, 0))
        self.assertAlmostEqual(helpers.duration(summary["out"]), 4.0, delta=0.3)

    # --- previews --------------------------------------------------------------------------------

    def test_render_preview(self) -> None:
        path = serve.render_preview(self.work, self.wide, 3.0, 2.0)
        self.assertEqual(path, os.path.join(os.path.abspath(self.work), "previews", preview_name(self.wide, 3.0, 2.0)))
        self.assertAlmostEqual(helpers.duration(path), 2.0, delta=0.3)
        v = helpers.video_stream(path)
        self.assertEqual((int(v["height"]), v["codec_name"]), (720, "h264"))
        before = os.path.getmtime(path)
        self.assertEqual(serve.render_preview(self.work, self.wide, 3.0, 2.0), path)   # cached, not rendered again
        self.assertEqual(os.path.getmtime(path), before)
        tall = serve.render_preview(self.work, self.tall, 1.0, 2.0)
        self.assertEqual(int(helpers.video_stream(tall)["width"]), 720)

    def test_render_preview_refuses_excluded_and_missing_clips(self) -> None:
        self.assertIsNone(serve.render_preview(self.work, self.private, 1.0))
        self.assertIsNone(serve.render_preview(self.work, self.gone, 1.0))
        self.assertIsNone(serve.render_preview(self.work, 99999, 1.0))
        self.assertEqual(self.previews(), [])

    def test_render_preview_falls_back_to_software_decoding(self) -> None:
        cut.hwaccel_args = lambda: ["-hwaccel", "no_such_accelerator"]
        path = serve.render_preview(self.work, self.wide, 3.0, 2.0)
        self.assertIsNotNone(path)
        self.assertAlmostEqual(helpers.duration(path), 2.0, delta=0.3)

    def test_warm_previews_renders_an_answer_before_anyone_clicks(self) -> None:
        results = [{"clip_id": self.wide, "src_time": 3.0}, {"clip_id": self.tall, "src_time": 1.0},
                   {"clip_id": self.private, "src_time": 1.0}, {"clip_id": self.wide, "src_time": 3.0},
                   {"text": "no clip"}]
        thread = serve.warm_previews(self.work, results)
        thread.join(120)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.previews(), sorted([preview_name(self.wide, 3.0), preview_name(self.tall, 1.0)]))

    def test_warm_previews_stops_at_the_limit(self) -> None:
        results = [{"clip_id": self.wide, "src_time": 3.0}, {"clip_id": self.tall, "src_time": 1.0}]
        serve.warm_previews(self.work, results, limit=1).join(120)
        self.assertEqual(self.previews(), [preview_name(self.wide, 3.0)])


if __name__ == "__main__":
    unittest.main()
