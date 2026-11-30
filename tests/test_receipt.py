"""Acceptance tests for `dailies receipt` (brief B10)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import helpers  # noqa: E402
from dailies import db, governor, receipt  # noqa: E402
from dailies.governor import Governor  # noqa: E402


def usage(inp: int, cached: int, out: int) -> dict:
    return {"input_tokens": inp, "output_tokens": out, "input_tokens_details": {"cached_tokens": cached},
            "output_tokens_details": {"reasoning_tokens": 0}}


class ReceiptTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = helpers.tmpdir("receipt")
        self.root = os.path.join(self.tmp, "footage")
        self.work = os.path.join(self.tmp, "work")
        conn = db.connect(self.work)
        ids = [helpers.add_fake_clip(conn, self.root, "a/c%d.mp4" % i, 1800.0) for i in range(4)]   # 4 x 30 min
        conn.execute("UPDATE clips SET skip_reason='duplicate' WHERE id=?", (ids[3],))
        for reel_id, clip_id in ((1, ids[0]), (2, ids[1]), (3, ids[2])):
            conn.execute("INSERT INTO reels (id, orientation, group_dir, duration, n_items, path) VALUES (?,?,?,?,?,?)",
                         (reel_id, "landscape", self.root, 1800.0, 1, "/nowhere/%05d.mp4" % reel_id))
            conn.execute("INSERT INTO reel_items (reel_id, seq, clip_id, reel_start, reel_end, src_start, src_end)"
                         " VALUES (?,0,?,0,1800,0,1800)", (reel_id, clip_id))
            conn.execute("INSERT INTO mezz (clip_id, path, duration) VALUES (?,?,?)", (clip_id, "/nowhere/m.mp4", 1800.0))
        for reel_id, status in ((1, "ok"), (2, "ok"), (3, "error")):
            conn.execute("INSERT INTO watches (reel_id, status) VALUES (?,?)", (reel_id, status))
        for reel_id, clip_id in ((1, ids[0]), (2, ids[1])):
            conn.execute("INSERT INTO logs (reel_id, seq, clip_id, kind, summary) VALUES (?,0,?,'broll','x')", (reel_id, clip_id))
            for kind, n in (("moment", 3), ("quote", 5)):
                for i in range(n):
                    conn.execute("INSERT INTO moments (reel_id, seq, clip_id, kind, reel_time, src_time, text)"
                                 " VALUES (?,0,?,?,?,?,?)", (reel_id, clip_id, kind, float(i), float(i), "t"))
        conn.commit()
        conn.close()
        g = Governor(self.work, cap_usd=9.0)
        g.record("build", "ext:muse:B1", input_tokens=1_000_000, cached_tokens=900_000, output_tokens=20_000, note="muse")
        for reel_id in (1, 2):
            r = g.reserve("watch", f"reel:{reel_id}", 150_000, 8000)
            g.settle(r, usage(120_000, 0, 4_000), response_id="resp_%d" % reel_id, latency=4.0)
            r = g.reserve("watch", f"reel:{reel_id}:speech", 150_000, 4000)
            g.settle(r, usage(121_000, 119_000, 2_000))
        r = g.reserve("watch", "reel:3", 150_000, 8000)
        g.settle(r, None, status="failed", error="HTTP 400")
        r = g.reserve("ask", "plan", 900, 800)
        g.settle(r, usage(500, 0, 100))
        g.close()
        self.build_cost = governor.cost(1_000_000, 900_000, 20_000)
        self.watch_cost = 2 * (governor.cost(120_000, 0, 4_000) + governor.cost(121_000, 119_000, 2_000))
        self.ask_cost = governor.cost(500, 0, 100)
        self.total = self.build_cost + self.watch_cost + self.ask_cost

    def tearDown(self) -> None:
        helpers.rmtree(self.tmp)

    def test_gather(self) -> None:
        d = receipt.gather(self.work, cap_usd=9.0)
        self.assertEqual((d["files"], d["usable"], d["duplicates"]), (4, 3, 1))
        self.assertAlmostEqual(d["hours"], 1.5)
        self.assertEqual((d["proxies"], d["reels"], d["reels_watched"]), (3, 3, 2))
        self.assertAlmostEqual(d["hours_watched"], 1.0)
        self.assertEqual((d["clips_logged"], d["moments"], d["lines"]), (2, 6, 10))
        self.assertEqual([s["stage"] for s in d["stages"]], ["build", "watch", "ask"])   # order of first use
        watch = d["stages"][1]
        self.assertEqual((watch["calls"], watch["input_tokens"], watch["cached_tokens"], watch["output_tokens"]),
                         (5, 482_000, 238_000, 12_000))
        self.assertAlmostEqual(watch["cost_usd"], self.watch_cost)
        self.assertEqual((d["calls"], d["input_tokens"], d["cached_tokens"], d["output_tokens"]),
                         (7, 1_482_500, 1_138_000, 32_100))
        self.assertAlmostEqual(d["total_usd"], self.total)
        self.assertAlmostEqual(d["cap_usd"], 9.0)
        self.assertAlmostEqual(d["budget_usd"], 10.0)
        self.assertAlmostEqual(d["unspent_usd"], 10.0 - self.total)
        self.assertAlmostEqual(d["per_hour_usd"], self.watch_cost / 1.0)
        self.assertAlmostEqual(d["cached_share"], 1_138_000 / 1_482_500)
        self.assertEqual(d["models"], ["muse-ember-1.0"])

    def test_imported_rows_count_the_calls_they_stand_for(self) -> None:
        g = Governor(self.work, cap_usd=9.0)
        g.record("ask", "ext:_dailies_demo:ask", input_tokens=10_000, cached_tokens=0, output_tokens=0,
                 note="775 ask calls in _dailies_demo")
        g.record("build", "ext:muse:B2", input_tokens=1_000, cached_tokens=0, output_tokens=0,
                 note="Muse Code session, 9 model calls")
        g.close()
        d = receipt.gather(self.work, cap_usd=9.0)
        calls = {s["stage"]: s["calls"] for s in d["stages"]}
        self.assertEqual((calls["ask"], calls["build"]), (776, 10))
        self.assertEqual(d["calls"], 7 + 775 + 9)

    def test_text_receipt(self) -> None:
        text = receipt.render_text(receipt.gather(self.work, cap_usd=9.0))
        lines = text.splitlines()
        self.assertTrue(all(len(line) <= 44 for line in lines), max(lines, key=len))

        def row(label: str) -> str:
            found = [line for line in lines if line.startswith(label)]
            self.assertEqual(len(found), 1, label)
            return found[0]

        self.assertTrue(row("video files found").endswith(" 4"))
        self.assertTrue(row("usable clips").endswith(" 3"))
        self.assertTrue(row("hours of footage").endswith(" 1.5"))
        self.assertTrue(row("reels watched").endswith(" 2/3"))
        self.assertTrue(row("moments logged").endswith(" 6"))
        self.assertTrue(row("spoken lines logged").endswith(" 10"))
        self.assertEqual(row("watch").split(), ["watch", "5", "0.5M", "%.4f" % self.watch_cost])
        self.assertEqual(row("build").split(), ["build", "1", "1.0M", "%.4f" % self.build_cost])
        self.assertTrue(row("input tokens").endswith(" 1,482,500"))
        self.assertTrue(row("  served from cache").endswith(" 76.8%"))
        self.assertTrue(row("output tokens").endswith(" 32,100"))
        self.assertTrue(row("TOTAL").endswith(" $%.4f" % self.total))
        self.assertTrue(row("budget").endswith(" $10.00"))
        self.assertTrue(row("hard stop").endswith(" $9.00"))
        self.assertTrue(row("unspent").endswith(" $%.4f" % (10.0 - self.total)))
        self.assertTrue(row("per hour watched").endswith(" $%.4f" % self.watch_cost))
        self.assertIn("muse-ember-1.0", text)
        self.assertIn("DAILIES", text)

    def test_html_and_trace(self) -> None:
        data = receipt.gather(self.work, cap_usd=9.0)
        page = receipt.render_html(data)
        self.assertTrue(page.lstrip().lower().startswith("<!doctype html>"))
        self.assertIn("<pre", page)
        self.assertIn("TOTAL", page)
        self.assertIn("$%.4f" % self.total, page)
        out = os.path.join(self.tmp, "trace.jsonl")
        self.assertEqual(receipt.export_trace(self.work, out), 7)
        rows = [json.loads(line) for line in open(out)]
        self.assertEqual([r["ref"] for r in rows],
                         ["ext:muse:B1", "reel:1", "reel:1:speech", "reel:2", "reel:2:speech", "reel:3", "plan"])
        first_watch = rows[1]
        self.assertEqual(set(first_watch), {"id", "ts", "stage", "ref", "model", "status", "input_tokens", "cached_tokens",
                                            "output_tokens", "reasoning_tokens", "cost_usd", "response_id", "latency",
                                            "error", "note"})
        self.assertEqual((first_watch["stage"], first_watch["model"], first_watch["status"], first_watch["input_tokens"],
                          first_watch["response_id"]), ("watch", "muse-ember-1.0", "ok", 120_000, "resp_1"))
        self.assertAlmostEqual(sum(r["cost_usd"] for r in rows), self.total)
        self.assertEqual(rows[5]["error"], "HTTP 400")

    def test_cli(self) -> None:
        html = os.path.join(self.tmp, "receipt.html")
        trace = os.path.join(self.tmp, "ledger.jsonl")
        proc = subprocess.run([sys.executable, "-m", "dailies", "receipt", "--work", self.work, "--html", html, "--trace", trace],
                              cwd=helpers.REPO, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("TOTAL", proc.stdout)
        self.assertTrue(os.path.isfile(html) and os.path.isfile(trace))
        self.assertEqual(len(open(trace).read().splitlines()), 7)


if __name__ == "__main__":
    unittest.main()
