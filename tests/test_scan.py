"""Acceptance tests for `dailies scan` (brief B1)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import helpers  # noqa: E402
from dailies import db, scan  # noqa: E402

MIN_BYTES = 2000
SCREEN_NAME = "Screen Recording 2026-07-01 at 5.20.33 PM.mov"


def build_tree(root: str) -> None:
    helpers.make_clip(os.path.join(root, "a", "C0001.MP4"), seconds=3, size="640x360", audio=True)
    helpers.make_clip(os.path.join(root, "a", "C0002.MP4"), seconds=2, size="640x360", audio=False)
    os.makedirs(os.path.join(root, "b"), exist_ok=True)
    shutil.copyfile(os.path.join(root, "a", "C0001.MP4"), os.path.join(root, "b", "copy.mp4"))
    helpers.make_clip(os.path.join(root, "b", "tiny.mp4"), seconds=0.4, size="640x360", audio=True)
    helpers.make_clip(os.path.join(root, "b", "vertical.mov"), seconds=2, size="360x640", audio=True)
    helpers.make_clip(os.path.join(root, "b", SCREEN_NAME), seconds=2, size="640x360", audio=False)
    # a landscape-encoded clip that carries 90 degree rotation metadata (like a phone held upright)
    plain = helpers.make_clip(os.path.join(root, "b", "_plain.mp4"), seconds=2, size="640x360", audio=True)
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-display_rotation", "90",
                    "-i", plain, "-c", "copy", os.path.join(root, "b", "rotated.mp4")], check=True)
    os.remove(plain)
    with open(os.path.join(root, "b", "broken.mp4"), "wb") as f:
        f.write(os.urandom(4000))
    # things scan must ignore entirely
    with open(os.path.join(root, "a", "._C0001.MP4"), "wb") as f:
        f.write(os.urandom(5000))
    helpers.make_clip(os.path.join(root, "Tool.app", "Contents", "x.mp4"), seconds=2)
    with open(os.path.join(root, "notes.txt"), "w") as f:
        f.write("not a video\n" * 400)
    with open(os.path.join(root, "a", "stub.mp4"), "wb") as f:
        f.write(b"x" * 100)  # below MIN_BYTES


EXPECTED = {
    "a/C0001.MP4", "a/C0002.MP4", "b/copy.mp4", "b/tiny.mp4", "b/vertical.mov",
    "b/" + SCREEN_NAME, "b/rotated.mp4", "b/broken.mp4",
}


class ScanTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = helpers.tmpdir("scan")
        self.root = os.path.join(self.tmp, "footage")
        self.work = os.path.join(self.tmp, "work")
        build_tree(self.root)

    def tearDown(self) -> None:
        helpers.rmtree(self.tmp)

    def rows(self, work: str | None = None) -> dict:
        conn = db.connect(work or self.work)
        try:
            return {r["relpath"]: dict(r) for r in conn.execute("SELECT * FROM clips")}
        finally:
            conn.close()

    def test_scan_catalogs_every_video_once(self) -> None:
        summary = scan.scan([self.root], self.work, min_bytes=MIN_BYTES)
        rows = self.rows()
        self.assertEqual(set(rows), EXPECTED)
        self.assertEqual(summary["found"], len(EXPECTED))
        self.assertEqual(summary["new"], len(EXPECTED))

        c1 = rows["a/C0001.MP4"]
        self.assertAlmostEqual(c1["duration"], 3.0, delta=0.25)
        self.assertEqual((c1["width"], c1["height"], c1["rotation"]), (640, 360, 0))
        self.assertAlmostEqual(c1["fps"], 30.0, delta=0.5)
        self.assertEqual((c1["vcodec"], c1["acodec"], c1["has_audio"]), ("h264", "aac", 1))
        self.assertIsNone(c1["skip_reason"])
        self.assertIsNone(c1["dup_of"])
        self.assertEqual(c1["kind"], "camera")
        self.assertEqual(c1["path"], os.path.abspath(os.path.join(self.root, "a", "C0001.MP4")))
        self.assertEqual(c1["root"], os.path.abspath(self.root))
        self.assertRegex(c1["content_key"], r"^%d:[0-9a-f]{40}$" % c1["size"])
        self.assertTrue(c1["probed_at"])

        c2 = rows["a/C0002.MP4"]
        self.assertEqual((c2["has_audio"], c2["acodec"]), (0, None))
        self.assertIsNone(c2["skip_reason"])

        copy = rows["b/copy.mp4"]
        self.assertEqual(copy["dup_of"], c1["id"])
        self.assertEqual(copy["skip_reason"], "duplicate")
        self.assertEqual(copy["content_key"], c1["content_key"])

        self.assertEqual(rows["b/tiny.mp4"]["skip_reason"], "too_short")

        v = rows["b/vertical.mov"]
        self.assertEqual((v["width"], v["height"], v["rotation"]), (360, 640, 0))

        r = rows["b/rotated.mp4"]
        self.assertEqual((r["width"], r["height"]), (360, 640))  # display size, after rotation
        self.assertIn(r["rotation"], (90, 270))
        self.assertIsNone(r["skip_reason"])

        self.assertEqual(rows["b/" + SCREEN_NAME]["kind"], "screen")
        self.assertEqual(rows["b/broken.mp4"]["skip_reason"], "unreadable")

        usable = [x for x in rows.values() if x["skip_reason"] is None]
        self.assertEqual(summary["usable"], len(usable))
        self.assertEqual(summary["duplicates"], 1)
        self.assertAlmostEqual(summary["hours"], sum(x["duration"] for x in usable) / 3600.0, places=4)

    def test_rescan_is_idempotent_and_keeps_ids(self) -> None:
        scan.scan([self.root], self.work, min_bytes=MIN_BYTES)
        before = {k: v["id"] for k, v in self.rows().items()}
        summary = scan.scan([self.root], self.work, min_bytes=MIN_BYTES)
        after = {k: v["id"] for k, v in self.rows().items()}
        self.assertEqual(before, after)
        self.assertEqual((summary["new"], summary["updated"]), (0, 0))
        self.assertEqual(summary["unchanged"], len(EXPECTED))

        helpers.make_clip(os.path.join(self.root, "a", "C0003.MP4"), seconds=2, size="640x360")
        summary = scan.scan([self.root], self.work, min_bytes=MIN_BYTES)
        rows = self.rows()
        self.assertEqual(summary["new"], 1)
        self.assertEqual(len(rows), len(EXPECTED) + 1)
        for rel, clip_id in before.items():
            self.assertEqual(rows[rel]["id"], clip_id)

    def test_changed_file_is_reprobed_in_place(self) -> None:
        scan.scan([self.root], self.work, min_bytes=MIN_BYTES)
        old = self.rows()["a/C0002.MP4"]
        helpers.make_clip(os.path.join(self.root, "a", "C0002.MP4"), seconds=5, size="640x360", audio=True)
        summary = scan.scan([self.root], self.work, min_bytes=MIN_BYTES)
        new = self.rows()["a/C0002.MP4"]
        self.assertEqual(summary["updated"], 1)
        self.assertEqual(new["id"], old["id"])
        self.assertAlmostEqual(new["duration"], 5.0, delta=0.25)
        self.assertEqual(new["has_audio"], 1)

    def test_exclude_patterns(self) -> None:
        work = os.path.join(self.tmp, "work-exclude")
        scan.scan([self.root], work, min_bytes=MIN_BYTES, exclude=["b/*"])
        self.assertEqual(set(self.rows(work)), {"a/C0001.MP4", "a/C0002.MP4"})

    def test_skip_marker_and_work_dir_are_not_scanned(self) -> None:
        with open(os.path.join(self.root, "b", ".dailies-skip"), "w") as f:
            f.write("")
        work = os.path.join(self.root, "_dailies")  # work dir inside the scanned root
        os.makedirs(os.path.join(work, "mezz"), exist_ok=True)
        helpers.make_clip(os.path.join(work, "mezz", "000001.mp4"), seconds=2)
        scan.scan([self.root], work, min_bytes=MIN_BYTES)
        self.assertEqual(set(self.rows(work)), {"a/C0001.MP4", "a/C0002.MP4"})

    def test_cli(self) -> None:
        work = os.path.join(self.tmp, "work-cli")
        proc = subprocess.run(
            [sys.executable, "-m", "dailies", "scan", self.root, "--work", work, "--min-size-mb", "0.002"],
            cwd=helpers.REPO, capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(re.search(r"\b8 clips\b", proc.stdout), proc.stdout)
        self.assertEqual(set(self.rows(work)), EXPECTED)


if __name__ == "__main__":
    unittest.main()
