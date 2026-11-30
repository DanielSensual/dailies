"""Acceptance tests for `dailies cut` (brief B8)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import helpers  # noqa: E402
from dailies import cut, db  # noqa: E402


def result(rank, clip_id, src_time, *, verified=True, kind="moment", text="", duration=10.0, relpath="", path=""):
    return {"rank": rank, "source": "index", "verified": verified, "kind": kind, "text": text or f"moment {rank}",
            "why": "", "clip_id": clip_id, "path": path, "relpath": relpath, "duration": duration,
            "src_time": src_time, "reel_id": 1, "seq": 0, "reel_time": src_time}


class CutTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = helpers.tmpdir("cut")
        self.root = os.path.join(self.tmp, "footage")
        self.work = os.path.join(self.tmp, "work")
        self.conn = db.connect(self.work)
        self.wide_path = helpers.make_clip(os.path.join(self.root, "wide.mp4"), seconds=10, size="1280x720")
        self.tall_path = helpers.make_clip(os.path.join(self.root, "tall.mp4"), seconds=6, size="720x1280", audio=False)
        self.wide = helpers.add_clip_row(self.conn, self.wide_path, self.root)
        self.tall = helpers.add_clip_row(self.conn, self.tall_path, self.root)
        self.gone = helpers.add_fake_clip(self.conn, self.root, "gone.mp4", 30.0)  # source file does not exist
        # Ember flagged the tall clip as ungraded log footage
        self.conn.execute("INSERT INTO reels (id, orientation, group_dir, duration, n_items) VALUES (1,'landscape',?,16,2)",
                          (self.root,))
        self.conn.execute("INSERT INTO logs (reel_id, seq, clip_id, kind, summary, quality) VALUES (1, 0, ?, 'broll', 'x', ?)",
                          (self.wide, json.dumps(["shaky"])))
        self.conn.execute("INSERT INTO logs (reel_id, seq, clip_id, kind, summary, quality) VALUES (1, 1, ?, 'broll', 'y', ?)",
                          (self.tall, json.dumps(["flat_log", "dark"])))
        self.conn.commit()

    def tearDown(self) -> None:
        self.conn.close()
        helpers.rmtree(self.tmp)

    def answer(self, results: list[dict], question: str = "test question") -> int:
        payload = {"question": question, "mode": "index", "results": results}
        cur = self.conn.execute("INSERT INTO answers (question, mode, result, cost_usd, created_at) VALUES (?,?,?,?,?)",
                                (question, "index", json.dumps(payload), 0.0, db.now()))
        self.conn.commit()
        return int(cur.lastrowid)

    def test_camera_metadata_decides_which_clips_get_the_lut(self) -> None:
        # Sony writes <stem>M01.XML beside each clip; the gamma in it beats Ember's flag either way
        def sidecar(path, gamma):
            with open(os.path.splitext(path)[0] + "M01.XML", "w") as f:
                f.write('<NonRealTimeMeta><AcquisitionRecord><Group name="CameraUnitMetadataSet">'
                        f'<Item name="CaptureGammaEquation" value="{gamma}"/></Group></AcquisitionRecord>'
                        '</NonRealTimeMeta>')
        self.assertIsNone(cut.sony_gamma(self.wide_path))
        sidecar(self.wide_path, "s-log3-cine")   # Ember only said "shaky"
        sidecar(self.tall_path, "rec709")        # Ember said "flat_log"
        self.assertEqual(cut.sony_gamma(self.wide_path), "s-log3-cine")
        aid = self.answer([result(1, self.wide, 2.0), result(2, self.tall, 1.0)])
        flat = {s["clip_id"]: s["flat"] for s in cut.plan_cut(self.conn, aid)}
        self.assertEqual(flat, {self.wide: True, self.tall: False})

    def test_lut_skips_other_makes_without_camera_metadata(self) -> None:
        # a LUT for S-Log3 must not land on, say, a drone's flat profile that Ember flagged
        self.conn.execute("UPDATE clips SET make='DJI' WHERE id=?", (self.tall,))
        self.conn.commit()
        aid = self.answer([result(1, self.tall, 1.0)])
        self.assertEqual([s["flat"] for s in cut.plan_cut(self.conn, aid)], [False])

    def test_plan_pads_clamps_merges_and_skips(self) -> None:
        aid = self.answer([
            result(1, self.wide, 2.0, text="first"),
            result(2, self.tall, 5.5, text="near the end"),          # clamps to the clip's end
            result(3, self.wide, 5.0, text="overlaps the first"),     # 4.0-9.0 overlaps 1.0-6.0 -> merged
            result(4, self.wide, 0.3, verified=None, text="near the start"),   # 0.0-4.3 merges too
            result(5, self.tall, 1.0, verified=False, text="unconfirmed"),     # skipped by default
            result(6, self.gone, 12.0, text="source is missing"),
        ])
        segments = cut.plan_cut(self.conn, aid)
        self.assertEqual([(s["clip_id"], s["start"], s["end"], s["text"], s["rank"]) for s in segments], [
            (self.wide, 0.0, 9.0, "first", 1),
            (self.tall, 4.5, 6.0, "near the end", 2),
            (self.gone, 11.0, 16.0, "source is missing", 6),
        ])
        first = segments[0]
        self.assertEqual((first["path"], first["relpath"], first["has_audio"], first["flat"]),
                         (os.path.abspath(self.wide_path), "wide.mp4", True, False))
        self.assertEqual((segments[1]["has_audio"], segments[1]["flat"]), (False, True))

    def test_plan_options(self) -> None:
        aid = self.answer([
            result(1, self.wide, 2.0),
            result(2, self.tall, 3.0, verified=None),
            result(3, self.tall, 1.0, verified=False),
            result(4, self.wide, 8.0, kind="clip", text="whole clip result"),
        ])
        tight = cut.plan_cut(self.conn, aid, pre=0.5, post=1.5, only_verified=True)
        # a "clip" result starts at its src_time and runs for pre + post seconds
        self.assertEqual([(s["clip_id"], s["start"], s["end"]) for s in tight],
                         [(self.wide, 1.5, 3.5), (self.wide, 8.0, 10.0)])
        capped = cut.plan_cut(self.conn, aid, pre=0.5, post=1.5, max_items=2)
        self.assertEqual([(s["clip_id"], s["start"], s["end"]) for s in capped],
                         [(self.wide, 1.5, 3.5), (self.tall, 2.5, 4.5)])
        self.assertEqual(cut.plan_cut(self.conn, 999), [])

    def test_cut_renders_one_playable_file(self) -> None:
        aid = self.answer([
            result(1, self.wide, 2.0, text="wide moment"),
            result(2, self.tall, 3.0, text="tall moment"),
            result(3, self.gone, 12.0, text="source is missing"),
        ])
        summary = cut.cut(self.work, aid, pre=1.0, post=2.0, size="640x360")
        out = os.path.join(os.path.abspath(self.work), "cuts", "answer-%d.mp4" % aid)
        self.assertEqual(summary["out"], out)
        self.assertEqual((summary["segments"], summary["skipped"]), (2, 1))
        self.assertAlmostEqual(summary["duration"], 6.0, delta=0.3)
        self.assertAlmostEqual(helpers.duration(out), 6.0, delta=0.3)
        v = helpers.video_stream(out)
        self.assertEqual((int(v["width"]), int(v["height"]), v["codec_name"], v["pix_fmt"], v["r_frame_rate"]),
                         (640, 360, "h264", "yuv420p", "24000/1001"))
        a = helpers.audio_stream(out)
        self.assertEqual((a["codec_name"], int(a["sample_rate"]), int(a["channels"])), ("aac", 48000, 2))
        # the portrait clip is pillarboxed, not stretched: black bars left and right during the second segment
        self.assertLess(sum(helpers.pixel(out, 4.5, 20, 180)), 60)
        self.assertGreater(sum(helpers.pixel(out, 4.5, 320, 300)), 60)
        self.assertGreater(sum(helpers.pixel(out, 1.0, 20, 300)), 60)

        with open(out[:-4] + ".json") as f:
            sidecar = json.load(f)
        self.assertEqual((sidecar["answer_id"], sidecar["question"], sidecar["out"]), (aid, "test question", out))
        self.assertEqual([(s["relpath"], s["start"], s["end"], s["text"], s["out_start"]) for s in sidecar["segments"]],
                         [("wide.mp4", 1.0, 4.0, "wide moment", 0.0), ("tall.mp4", 2.0, 5.0, "tall moment", 3.0)])
        self.assertEqual([s["relpath"] for s in sidecar["skipped"]], ["gone.mp4"])

    def test_lut_is_applied_only_to_flat_clips(self) -> None:
        lut = os.path.join(self.tmp, "black.cube")
        with open(lut, "w") as f:  # a LUT that turns every colour black
            f.write("LUT_3D_SIZE 2\n" + "0.0 0.0 0.0\n" * 8)
        aid = self.answer([result(1, self.wide, 2.0), result(2, self.tall, 3.0)])
        out = os.path.join(self.tmp, "graded.mp4")
        summary = cut.cut(self.work, aid, out=out, pre=1.0, post=2.0, size="640x360", lut=lut)
        self.assertEqual(summary["out"], out)
        self.assertGreater(sum(helpers.pixel(out, 1.0, 320, 300)), 60)   # wide clip: untouched
        self.assertLess(sum(helpers.pixel(out, 4.5, 320, 300)), 60)      # tall clip is flat_log: LUT applied

    def test_size_auto_follows_the_majority(self) -> None:
        tall2_path = helpers.make_clip(os.path.join(self.root, "tall2.mp4"), seconds=6, size="360x640")
        tall2 = helpers.add_clip_row(self.conn, tall2_path, self.root)
        portrait = self.answer([result(1, self.tall, 3.0), result(2, tall2, 3.0), result(3, self.wide, 2.0)])
        segments = cut.plan_cut(self.conn, portrait)
        self.assertEqual([s["portrait"] for s in segments], [True, True, False])
        self.assertEqual(cut.auto_size(segments), "1080x1920")
        summary = cut.cut(self.work, portrait, pre=1.0, post=1.0, size="auto")
        self.assertEqual(summary["size"], "1080x1920")
        v = helpers.video_stream(summary["out"])
        self.assertEqual((int(v["width"]), int(v["height"])), (1080, 1920))
        with open(summary["out"][:-4] + ".json") as f:
            self.assertEqual(json.load(f)["size"], "1080x1920")
        # a tie is landscape; an explicit size is used as given
        tie = self.answer([result(1, self.tall, 3.0), result(2, self.wide, 2.0)])
        self.assertEqual(cut.auto_size(cut.plan_cut(self.conn, tie)), "1920x1080")
        self.assertEqual(cut.auto_size([]), "1920x1080")
        fixed = cut.cut(self.work, tie, out=os.path.join(self.tmp, "fixed.mp4"), pre=1.0, post=1.0, size="640x360")
        self.assertEqual(fixed["size"], "640x360")

    def test_label_burns_in_the_source(self) -> None:
        white_path = helpers.make_mezz(os.path.join(self.root, "white.mp4"), 8.0, color="white")
        white = helpers.add_clip_row(self.conn, white_path, self.root)
        aid = self.answer([result(1, white, 3.0)])
        plain = cut.cut(self.work, aid, out=os.path.join(self.tmp, "plain.mp4"), pre=1.0, post=2.0, size="640x360")
        labelled = cut.cut(self.work, aid, out=os.path.join(self.tmp, "label.mp4"), pre=1.0, post=2.0,
                           size="640x360", label=True)
        self.assertGreater(sum(helpers.pixel(plain["out"], 1.0, 16, 340)), 700)       # white frame
        self.assertLess(sum(helpers.pixel(labelled["out"], 1.0, 16, 340)), 500)       # under the label's dark box
        self.assertGreater(sum(helpers.pixel(labelled["out"], 1.0, 320, 100)), 700)   # the rest is untouched
        with open(labelled["out"][:-4] + ".json") as f:
            sidecar = json.load(f)
        self.assertEqual((sidecar["size"], sidecar["label"]), ("640x360", True))
        with open(plain["out"][:-4] + ".json") as f:
            self.assertFalse(json.load(f)["label"])
        self.assertEqual(cut.label_text({"relpath": "trip/DANIEL_0042.MP4", "start": 75.4}), "DANIEL_0042.MP4  01:15")
        self.assertEqual(cut.label_text({"relpath": "long.mov", "start": 3725.0}), "long.mov  1:02:05")

    def test_nothing_to_cut(self) -> None:
        aid = self.answer([result(1, self.gone, 12.0)])
        summary = cut.cut(self.work, aid, size="640x360")
        self.assertEqual((summary["segments"], summary["skipped"], summary["out"]), (0, 1, None))
        self.assertFalse(os.path.exists(os.path.join(self.work, "cuts", "answer-%d.mp4" % aid)))

    def test_cli(self) -> None:
        aid = self.answer([result(1, self.wide, 2.0), result(2, self.tall, 3.0)])
        out = os.path.join(self.tmp, "cli.mp4")
        proc = subprocess.run(
            [sys.executable, "-m", "dailies", "cut", "--work", self.work, "--answer", str(aid), "--out", out,
             "--pre", "1", "--post", "2", "--size", "640x360"],
            cwd=helpers.REPO, capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("cut: 2 segments, 6.0 s", proc.stdout)
        self.assertIn(out, proc.stdout)
        self.assertTrue(os.path.isfile(out))
        missing = subprocess.run([sys.executable, "-m", "dailies", "cut", "--work", self.work, "--answer", "999"],
                                 cwd=helpers.REPO, capture_output=True, text=True)
        self.assertEqual(missing.returncode, 1)


if __name__ == "__main__":
    unittest.main()
