"""Acceptance tests for `dailies scope` (brief B11). No network."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import helpers  # noqa: E402
from dailies import db, scope, watch  # noqa: E402


def log_entry(n: int, summary: str, moments: list | None = None) -> dict:
    return {"n": n, "kind": "broll", "summary": summary, "setting": "", "people": "", "speech": "none",
            "language": "", "quality": [], "moments": moments or [], "quotes": [], "sounds": [], "text": [],
            "tags": []}


class ScopeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = helpers.tmpdir("scope")
        self.own = os.path.join(self.tmp, "Own")
        self.client = os.path.join(self.tmp, "Client")
        self.work = os.path.join(self.tmp, "work")
        self.conn = db.connect(self.work)
        c = self.conn
        add = helpers.add_fake_clip
        self.dance = add(c, self.own, "Dances/night.mp4", 60.0)
        self.dance2 = add(c, self.own, "Dances/day.mp4", 30.0)
        self.talk = add(c, self.own, "Talks/a.mp4", 120.0)
        self.danceish = add(c, self.own, "Dancesx/other.mp4", 10.0)  # shares a name prefix with "Dances"
        self.paid = add(c, self.client, "Shoot/C0001.MP4", 300.0)
        self.paid2 = add(c, self.client, "Shoot/C0002.MP4", 200.0)
        self.short = add(c, self.client, "Shoot/tiny.mp4", 0.5)
        c.execute("UPDATE clips SET skip_reason='too_short' WHERE id=?", (self.short,))
        # The same file twice: once in the client folder (the lower path), once among own footage.
        # Scan's dedupe made the client copy the original.
        self.copy_client = add(c, self.client, "Backup/same.mp4", 20.0)
        self.copy_own = add(c, self.own, "Talks/same.mp4", 20.0)
        c.execute("UPDATE clips SET content_key='k1' WHERE id IN (?,?)", (self.copy_client, self.copy_own))
        c.execute("UPDATE clips SET skip_reason='duplicate', dup_of=? WHERE id=?", (self.copy_client, self.copy_own))
        c.commit()

    def tearDown(self) -> None:
        self.conn.close()
        helpers.rmtree(self.tmp)

    def skip(self, clip_id: int):
        return self.conn.execute("SELECT skip_reason FROM clips WHERE id=?", (clip_id,)).fetchone()[0]

    def dup(self, clip_id: int):
        return self.conn.execute("SELECT dup_of FROM clips WHERE id=?", (clip_id,)).fetchone()[0]

    def cli(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", "dailies", "scope", "--work", self.work, *args],
                              cwd=helpers.REPO, capture_output=True, text=True)

    # --- matching ---------------------------------------------------------------------------

    def test_matches(self) -> None:
        self.assertTrue(scope.is_glob("/v/*.mp4"))
        self.assertTrue(scope.is_glob("/v/C000[1-3].MP4"))
        self.assertFalse(scope.is_glob("/v/Dances"))
        self.assertTrue(scope.matches("/v/Dances", "/v/Dances/a.mp4"))
        self.assertTrue(scope.matches("/v/Dances", "/v/Dances/deep/er/a.mp4"))
        self.assertTrue(scope.matches("/v/Dances/a.mp4", "/v/Dances/a.mp4"))
        self.assertFalse(scope.matches("/v/Dances", "/v/Dancesx/a.mp4"))
        self.assertFalse(scope.matches("/v/Dances", "/v/Dance"))
        self.assertTrue(scope.matches("/v/*/C0*.MP4", "/v/Shoot/day1/C0001.MP4"))   # * crosses folders
        self.assertFalse(scope.matches("/v/*/C0*.MP4", "/v/Shoot/C0001.mov"))
        self.assertTrue(scope.matches("*/M4ROOT/*", "/Volumes/X/M4ROOT/CLIP/C0001.MP4"))

    def test_in_scope_last_matching_rule_wins(self) -> None:
        rules = [{"action": "include", "pattern": "/a"}, {"action": "exclude", "pattern": "/a/*.mov"},
                 {"action": "include", "pattern": "/a/keep.mov"}]
        self.assertTrue(scope.in_scope(rules, "/a/x.mp4"))
        self.assertFalse(scope.in_scope(rules, "/a/b/x.mov"))
        self.assertTrue(scope.in_scope(rules, "/a/keep.mov"))
        self.assertFalse(scope.in_scope(rules, "/b/x.mp4"))   # include rules exist and none matched
        self.assertTrue(scope.in_scope([{"action": "exclude", "pattern": "/a"}], "/b/x.mp4"))
        self.assertFalse(scope.in_scope([{"action": "exclude", "pattern": "/a"}], "/a/x.mp4"))
        self.assertTrue(scope.in_scope([], "/anything"))

    # --- rules ------------------------------------------------------------------------------

    def test_rules_are_validated_and_normalised(self) -> None:
        with self.assertRaises(ValueError):
            scope.add_rule(self.conn, "maybe", self.own)
        with self.assertRaises(ValueError):
            scope.add_rule(self.conn, "include", "Dances/*.mp4")   # a glob must be absolute or start with *
        a = scope.add_rule(self.conn, "include", self.own + "/Dances/", note="dance nights")
        b = scope.add_rule(self.conn, "exclude", "~/Movies/")
        c = scope.add_rule(self.conn, "include", "relative/dir")
        rules = scope.rules(self.conn)
        self.assertEqual([(r["id"], r["action"], r["pattern"]) for r in rules], [
            (a, "include", os.path.join(self.own, "Dances")),
            (b, "exclude", os.path.expanduser("~/Movies")),
            (c, "include", os.path.abspath("relative/dir")),
        ])
        self.assertEqual(rules[0]["note"], "dance nights")
        self.assertTrue(rules[0]["added_at"])
        self.assertTrue(scope.remove_rule(self.conn, b))
        self.assertFalse(scope.remove_rule(self.conn, b))
        self.assertEqual([r["id"] for r in scope.rules(self.conn)], [a, c])

    # --- apply ------------------------------------------------------------------------------

    def test_no_rules_means_every_usable_clip_is_in_scope(self) -> None:
        result = scope.apply(self.conn)
        self.assertEqual((result["rules"], result["excluded"]), (0, 0))
        self.assertIsNone(self.skip(self.paid))
        self.assertEqual(self.skip(self.short), "too_short")
        # with nothing excluded, duplicates follow scan's rule: the lowest path is the original
        self.assertEqual((self.skip(self.copy_client), self.dup(self.copy_client)), (None, None))
        self.assertEqual((self.skip(self.copy_own), self.dup(self.copy_own)), ("duplicate", self.copy_client))
        self.assertEqual((result["in_scope"], result["duplicates"], result["changed"]), (7, 1, 0))

    def test_include_makes_an_allowlist(self) -> None:
        scope.add_rule(self.conn, "include", self.own)
        result = scope.apply(self.conn)
        for cid in (self.dance, self.dance2, self.talk, self.danceish):
            self.assertIsNone(self.skip(cid))
        for cid in (self.paid, self.paid2, self.copy_client):
            self.assertEqual(self.skip(cid), "excluded")
        self.assertEqual(self.skip(self.short), "too_short")   # other skip reasons are left alone
        # the own copy of the shared file is now the original
        self.assertEqual((self.skip(self.copy_own), self.dup(self.copy_own)), (None, None))
        self.assertEqual((result["rules"], result["in_scope"], result["excluded"], result["duplicates"]), (1, 5, 3, 0))
        self.assertAlmostEqual(result["in_scope_hours"], (60 + 30 + 120 + 10 + 20) / 3600)
        self.assertEqual((result["newly_excluded"], result["newly_included"], result["changed"]), (3, 0, 4))

    def test_a_folder_rule_covers_only_that_folder(self) -> None:
        scope.add_rule(self.conn, "include", os.path.join(self.own, "Dances"))
        scope.apply(self.conn)
        self.assertIsNone(self.skip(self.dance))
        self.assertEqual(self.skip(self.danceish), "excluded")   # "Dancesx" is not inside "Dances"
        self.assertEqual(self.skip(self.talk), "excluded")

    def test_later_rules_override_earlier_ones(self) -> None:
        scope.add_rule(self.conn, "include", self.own)
        scope.add_rule(self.conn, "exclude", os.path.join(self.own, "Talks"))
        scope.add_rule(self.conn, "include", os.path.join(self.own, "Talks", "a.mp4"))
        scope.add_rule(self.conn, "include", os.path.join(self.client, "*", "C0001.MP4"))
        scope.apply(self.conn)
        self.assertIsNone(self.skip(self.talk))
        self.assertEqual(self.skip(self.copy_own), "excluded")
        self.assertIsNone(self.skip(self.dance))
        self.assertIsNone(self.skip(self.paid))
        self.assertEqual(self.skip(self.paid2), "excluded")

    def test_apply_is_idempotent_and_reversible(self) -> None:
        rid = scope.add_rule(self.conn, "include", self.own)
        scope.apply(self.conn)
        again = scope.apply(self.conn)
        self.assertEqual((again["changed"], again["newly_excluded"], again["newly_included"]), (0, 0, 0))
        scope.remove_rule(self.conn, rid)
        back = scope.apply(self.conn)
        self.assertEqual(back["newly_included"], 3)
        self.assertIsNone(self.skip(self.paid))
        self.assertEqual((self.skip(self.copy_own), self.dup(self.copy_own)), ("duplicate", self.copy_client))

    def test_dry_run_changes_nothing(self) -> None:
        scope.add_rule(self.conn, "include", self.own)
        preview = scope.apply(self.conn, dry_run=True)
        self.assertEqual((preview["newly_excluded"], preview["in_scope"]), (3, 5))
        self.assertIsNone(self.skip(self.paid))
        self.assertEqual(self.skip(self.copy_own), "duplicate")

    def test_reels_that_hold_an_excluded_clip(self) -> None:
        c = self.conn
        reel_file = os.path.join(self.work, "reels", "00001.mp4")
        os.makedirs(os.path.dirname(reel_file), exist_ok=True)
        with open(reel_file, "wb") as f:
            f.write(b"not really a video")
        # reel 1 was built but never watched; reel 2 was watched before the scope decision
        c.execute("INSERT INTO reels (id, orientation, group_dir, duration, n_items, path) VALUES (1,'landscape',?,90,2,?)",
                  (self.tmp, reel_file))
        c.execute("INSERT INTO reels (id, orientation, group_dir, duration, n_items, path) VALUES (2,'landscape',?,120,2,?)",
                  (self.tmp, os.path.join(self.work, "reels", "00002.mp4")))
        for row in ((1, 0, self.paid, 0.0, 60.0, 0.0, 60.0), (1, 1, self.dance, 60.0, 90.0, 0.0, 30.0),
                    (2, 0, self.paid2, 0.0, 60.0, 0.0, 60.0), (2, 1, self.talk, 60.0, 120.0, 0.0, 60.0)):
            c.execute("INSERT INTO reel_items (reel_id, seq, clip_id, reel_start, reel_end, src_start, src_end)"
                      " VALUES (?,?,?,?,?,?,?)", row)
        c.execute("INSERT INTO uploads (reel_id, file_id, bytes, uploaded_at) VALUES (1, 'file-1', 10, ?)", (db.now(),))
        c.execute("INSERT INTO watches (reel_id, status, watched_at) VALUES (2, 'ok', ?)", (db.now(),))
        c.commit()
        watch.store_log(c, 2, {"clips": [
            log_entry(1, "a client interview", [{"tc": "00:05", "text": "client waves"}]),
            log_entry(2, "an own talk", [{"tc": "01:10", "text": "he points at the camera"}]),
        ], "hits": []})

        scope.add_rule(c, "include", self.own)
        result = scope.apply(c)
        self.assertEqual((result["reels_removed"], result["watched_stale"], result["purged_logs"]), ([1], [2], 1))
        self.assertIsNone(c.execute("SELECT id FROM reels WHERE id=1").fetchone())
        self.assertEqual(c.execute("SELECT COUNT(*) FROM reel_items WHERE reel_id=1").fetchone()[0], 0)
        self.assertIsNone(c.execute("SELECT * FROM uploads WHERE reel_id=1").fetchone())
        self.assertFalse(os.path.exists(reel_file))
        # the watched reel stays, but nothing about the excluded clip can be searched any more
        self.assertIsNotNone(c.execute("SELECT id FROM reels WHERE id=2").fetchone())
        self.assertEqual([r[0] for r in c.execute("SELECT clip_id FROM logs WHERE reel_id=2")], [self.talk])
        self.assertEqual([r[0] for r in c.execute("SELECT clip_id FROM moments WHERE reel_id=2")], [self.talk])
        self.assertEqual(sorted(int(r[0]) for r in c.execute("SELECT clip_id FROM search WHERE reel_id=2")),
                         [self.talk, self.talk])
        # spend history is never touched
        again = scope.apply(c)
        self.assertEqual((again["reels_removed"], again["watched_stale"], again["purged_logs"]), ([], [2], 0))

    # --- listing ----------------------------------------------------------------------------

    def test_listing_groups_by_the_deciding_rule(self) -> None:
        a = scope.add_rule(self.conn, "include", os.path.join(self.own, "Dances"))
        b = scope.add_rule(self.conn, "include", os.path.join(self.own, "Talks"))
        scope.apply(self.conn)
        info = scope.listing(self.conn)
        self.assertEqual([(g["label"], g["rule_id"], g["clips"]) for g in info["groups"]], [
            (os.path.join(self.own, "Talks"), b, 2),     # 140 s, more hours first
            (os.path.join(self.own, "Dances"), a, 2),    # 90 s
        ])
        self.assertAlmostEqual(info["groups"][0]["hours"], 140 / 3600)
        self.assertEqual((info["in_scope"], info["excluded"]), (4, 4))
        self.assertAlmostEqual(info["in_scope_hours"], 230 / 3600)
        self.assertAlmostEqual(info["excluded_hours"], (10 + 300 + 200 + 20) / 3600)
        self.assertEqual([r["id"] for r in info["rules"]], [a, b])

    def test_listing_without_include_rules_groups_by_root(self) -> None:
        scope.apply(self.conn)
        info = scope.listing(self.conn)
        self.assertEqual([(g["label"], g["rule_id"], g["clips"]) for g in info["groups"]], [
            (os.path.abspath(self.client), None, 3),   # 520 s
            (os.path.abspath(self.own), None, 4),      # 220 s
        ])

    def test_after_scan_only_acts_when_there_are_rules(self) -> None:
        self.assertIsNone(scope.after_scan(self.work))
        scope.add_rule(self.conn, "include", self.own)
        result = scope.after_scan(self.work)
        self.assertEqual((result["rules"], result["excluded"]), (1, 3))

    # --- CLI --------------------------------------------------------------------------------

    def test_cli(self) -> None:
        p = self.cli("--include", self.own, "--dry-run")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("dry run", p.stdout)
        self.assertEqual(scope.rules(self.conn), [])
        self.assertIsNone(self.skip(self.paid))

        p = self.cli("--include", self.own, "--exclude", os.path.join(self.own, "Talks"), "--note", "own only")
        self.assertEqual(p.returncode, 0, p.stderr)
        rules = scope.rules(self.conn)
        self.assertEqual([(r["action"], r["pattern"], r["note"]) for r in rules],
                         [("include", self.own, "own only"), ("exclude", os.path.join(self.own, "Talks"), "own only")])
        self.assertEqual(self.skip(self.paid), "excluded")
        self.assertEqual(self.skip(self.talk), "excluded")

        listed = json.loads(self.cli("--list", "--json").stdout)
        self.assertIsNone(listed["applied"])
        self.assertEqual(listed["listing"]["in_scope"], 3)   # dance, dance2, danceish
        plain = self.cli()
        self.assertEqual(plain.returncode, 0, plain.stderr)
        self.assertIn(self.own, plain.stdout)

        p = self.cli("--remove", str(rules[1]["id"]), "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout)["applied"]["newly_included"], 2)   # talk and its copy
        self.assertIsNone(self.skip(self.talk))

        bad = self.cli("--include", "rel/*.mp4")
        self.assertEqual(bad.returncode, 1)
        self.assertTrue(bad.stderr.strip())

    def test_a_new_scan_keeps_the_scope(self) -> None:
        scope.add_rule(self.conn, "include", self.own)
        scope.apply(self.conn)
        new_card = os.path.join(self.tmp, "NewCard")
        helpers.make_clip(os.path.join(new_card, "C0100.MP4"), seconds=2)
        p = subprocess.run([sys.executable, "-m", "dailies", "scan", new_card, "--work", self.work,
                            "--min-size-mb", "0"], cwd=helpers.REPO, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("scope:", p.stderr)
        row = self.conn.execute("SELECT skip_reason FROM clips WHERE path LIKE ?", ("%C0100.MP4",)).fetchone()
        self.assertEqual(row[0], "excluded")
        # scan's own dedupe would make the excluded client copy the original again; scope puts it back
        self.assertEqual((self.skip(self.copy_own), self.dup(self.copy_own)), (None, None))


if __name__ == "__main__":
    unittest.main()
