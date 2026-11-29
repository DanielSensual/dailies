"""Acceptance tests for the local search index (brief B6). No model calls."""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import helpers  # noqa: E402
from dailies import db, search, watch  # noqa: E402


def clip(n: int, **over) -> dict:
    base = {"n": n, "kind": "broll", "summary": "", "setting": "", "people": "", "speech": "none", "language": "",
            "quality": [], "moments": [], "quotes": [], "sounds": [], "text": [], "tags": []}
    base.update(over)
    return base


class SearchTest(unittest.TestCase):
    """Three reels are inserted by hand, then logged through watch.store_log."""

    def setUp(self) -> None:
        self.tmp = helpers.tmpdir("search")
        self.root = os.path.join(self.tmp, "footage")
        self.work = os.path.join(self.tmp, "work")
        self.conn = db.connect(self.work)
        c = self.conn
        self.beach = helpers.add_fake_clip(c, self.root, "trip/beach.mp4", 60.0)
        self.talk = helpers.add_fake_clip(c, self.root, "trip/talk.mp4", 120.0)
        self.aerial = helpers.add_fake_clip(c, self.root, "drone/lake.mp4", 30.0, kind="unknown")
        self.phone = helpers.add_fake_clip(c, self.root, "phone/vertical.mp4", 20.0, portrait=True)
        # reel 1: beach (0-60) then talk part one (60-120, source 0-60); reel 2: talk part two (source 60-120);
        # reel 3: aerial + phone
        for reel_id, duration, n in ((1, 120.0, 2), (2, 60.0, 1), (3, 50.0, 2)):
            c.execute("INSERT INTO reels (id, orientation, group_dir, duration, n_items, path) VALUES (?,?,?,?,?,?)",
                      (reel_id, "landscape", self.root, duration, n, "/nowhere/%05d.mp4" % reel_id))
        for row in ((1, 0, self.beach, 0.0, 60.0, 0.0, 60.0), (1, 1, self.talk, 60.0, 120.0, 0.0, 60.0),
                    (2, 0, self.talk, 0.0, 60.0, 60.0, 120.0),
                    (3, 0, self.aerial, 0.0, 30.0, 0.0, 30.0), (3, 1, self.phone, 30.0, 50.0, 0.0, 20.0)):
            c.execute("INSERT INTO reel_items (reel_id, seq, clip_id, reel_start, reel_end, src_start, src_end)"
                      " VALUES (?,?,?,?,?,?,?)", row)
        c.commit()
        watch.store_log(c, 1, {"clips": [
            clip(1, kind="vlog", summary="A couple catches a fish on the beach and releases it.", setting="sunny beach",
                 people="shirtless man in a blue cap", tags=["beach", "fishing", "ocean"], sounds=["waves", "laughter"],
                 moments=[{"tc": "00:20", "text": "Hook removed from the fish with pliers"},
                          {"tc": "00:48", "text": "Man holds the fish up for the camera"},
                          {"tc": "00:59", "text": "Man releases the fish into the surf"}],
                 quotes=[{"tc": "00:53", "text": "That's a big boy"}]),
            clip(2, kind="interview", summary="A dancer talks about his first festival.", setting="studio",
                 people="man in a white hoodie", speech="lots", language="en", tags=["dance", "festival"],
                 quotes=[{"tc": "01:34", "text": "So how was your first festival in the US?"},
                         {"tc": "01:41", "text": "I really liked the pool party"}]),
        ], "hits": []})
        watch.store_log(c, 2, {"clips": [
            clip(1, kind="interview", summary="The dancer talks about teaching bachata.", setting="studio",
                 speech="lots", language="en", tags=["dance", "teaching", "bachata"],
                 quotes=[{"tc": "00:10", "text": "Teaching changed how I dance"}]),
        ], "hits": []})
        watch.store_log(c, 3, {"clips": [
            clip(1, kind="drone", summary="Aerial orbit of a lake at sunset.", setting="lake", tags=["drone", "lake", "sunset"],
                 moments=[{"tc": "00:05", "text": "Drone rises over the water at sunset"}]),
            clip(2, kind="vlog", summary="A man dances on a beach at sunset.", setting="beach", tags=["dance", "beach", "sunset"],
                 moments=[{"tc": "00:35", "text": "Man spins on the sand"}]),
        ], "hits": []})

    def tearDown(self) -> None:
        self.conn.close()
        helpers.rmtree(self.tmp)

    def test_fts_query(self) -> None:
        self.assertEqual(search.fts_query([["fish", "release"], ["seashells"]]),
                         '("fish" AND "release") OR ("seashells")')
        self.assertEqual(search.fts_query([["Pool-Party!"], [], ["  "]]), '("pool" AND "party")')
        self.assertEqual(search.fts_query([['say "cheese"', "AND"]]), '("say" AND "cheese" AND "and")')
        self.assertEqual(search.fts_query([]), "")
        self.assertEqual(search.fts_query([["???"]]), "")

    def test_search_finds_moments_quotes_and_clips(self) -> None:
        rows = search.search(self.conn, [["fish", "release"]])
        self.assertTrue(rows)
        top = rows[0]
        self.assertEqual((top["kind"], top["clip_id"], top["src_time"], top["text"]),
                         ("moment", self.beach, 59.0, "Man releases the fish into the surf"))
        self.assertEqual((top["reel_id"], top["seq"], top["reel_time"]), (1, 0, 59.0))
        self.assertEqual((top["clip_kind"], top["summary"]), ("vlog", "A couple catches a fish on the beach and releases it."))
        self.assertEqual(top["path"], os.path.join(os.path.abspath(self.root), "trip", "beach.mp4"))
        self.assertEqual((top["relpath"], top["duration"], top["catalog_kind"]), ("trip/beach.mp4", 60.0, "camera"))
        self.assertIsInstance(top["score"], float)
        # the clip summary also matches (stemming: "releases" matches "release")
        self.assertIn(("clip", self.beach), [(r["kind"], r["clip_id"]) for r in rows])
        # best match first: scores never decrease down the list (lower bm25 = better)
        self.assertEqual([r["score"] for r in rows], sorted(r["score"] for r in rows))

    def test_source_time_is_mapped_through_split_clips(self) -> None:
        rows = search.search(self.conn, [["teaching"]], want="quotes")
        self.assertEqual([(r["kind"], r["clip_id"], r["reel_id"], r["reel_time"], r["src_time"]) for r in rows],
                         [("quote", self.talk, 2, 10.0, 70.0)])

    def test_or_groups_want_and_kind_filters(self) -> None:
        both = search.search(self.conn, [["festival"], ["sunset"]])
        self.assertEqual({r["clip_id"] for r in both}, {self.talk, self.aerial, self.phone})
        self.assertEqual({r["kind"] for r in search.search(self.conn, [["festival"], ["sunset"]], want="quotes")}, {"quote"})
        self.assertEqual({r["kind"] for r in search.search(self.conn, [["sunset"]], want="clips")}, {"clip"})
        self.assertEqual({r["kind"] for r in search.search(self.conn, [["sunset"]], want="moments")}, {"moment"})
        drone_only = search.search(self.conn, [["sunset"]], kinds=["drone"])
        self.assertEqual({r["clip_id"] for r in drone_only}, {self.aerial})
        self.assertEqual(search.search(self.conn, [["sunset"]], kinds=["interview"]), [])

    def test_limit_empty_and_garbage_queries(self) -> None:
        self.assertEqual(len(search.search(self.conn, [["dance"], ["beach"], ["fish"]], limit=3)), 3)
        self.assertEqual(search.search(self.conn, []), [])
        self.assertEqual(search.search(self.conn, [["???"]]), [])
        self.assertEqual(search.search(self.conn, [["zebra"]]), [])

    def test_clip_card(self) -> None:
        card = search.clip_card(self.conn, self.talk)
        self.assertEqual((card["clip_id"], card["relpath"], card["duration"]), (self.talk, "trip/talk.mp4", 120.0))
        self.assertEqual(card["path"], os.path.join(os.path.abspath(self.root), "trip", "talk.mp4"))
        self.assertEqual([(p["reel_id"], p["src_start"], p["src_end"], p["kind"], p["summary"]) for p in card["parts"]], [
            (1, 0.0, 60.0, "interview", "A dancer talks about his first festival."),
            (2, 60.0, 120.0, "interview", "The dancer talks about teaching bachata."),
        ])
        self.assertEqual([(m["kind"], m["src_time"], m["text"]) for m in card["moments"]], [
            ("quote", 34.0, "So how was your first festival in the US?"),
            ("quote", 41.0, "I really liked the pool party"),
            ("quote", 70.0, "Teaching changed how I dance"),
        ])
        self.assertIsNone(search.clip_card(self.conn, 9999))

    def test_stats(self) -> None:
        s = search.stats(self.conn)
        self.assertEqual((s["clips_logged"], s["reels_logged"], s["moments"], s["quotes"]), (4, 3, 5, 4))
        self.assertAlmostEqual(s["hours_logged"], (120.0 + 60.0 + 50.0) / 3600.0)
        self.assertEqual(s["kinds"], {"interview": 2, "vlog": 2, "drone": 1})


if __name__ == "__main__":
    unittest.main()
