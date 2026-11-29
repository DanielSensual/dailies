"""Acceptance tests for the budget governor (briefs B4 and B12)."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import helpers  # noqa: E402
from dailies import db, governor  # noqa: E402
from dailies.governor import BudgetExceeded, Governor, TierExceeded  # noqa: E402

RESERVE_IN_ANOTHER_PROCESS = '''
import sys
sys.path.insert(0, sys.argv[1])
from dailies.governor import BudgetExceeded, Governor
g = Governor(sys.argv[2], cap_usd=0.027)
ok = 0
for i in range(10):
    try:
        g.reserve("watch", "%s:%d" % (sys.argv[3], i), est_input_tokens=12_000, max_output_tokens=3_000)
        ok += 1
    except BudgetExceeded:
        pass
g.close()
print(ok)
'''


def usage(inp: int, cached: int, out: int, reasoning: int = 0) -> dict:
    return {"input_tokens": inp, "output_tokens": out, "total_tokens": inp + out,
            "input_tokens_details": {"cached_tokens": cached},
            "output_tokens_details": {"reasoning_tokens": reasoning}}


def stamp(minutes_ago: float) -> str:
    """A ledger timestamp (same format as db.now()) from some minutes ago."""
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


class GovernorTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = helpers.tmpdir("gov")
        self.work = os.path.join(self.tmp, "work")

    def tearDown(self) -> None:
        helpers.rmtree(self.tmp)

    def rows(self) -> list[dict]:
        conn = db.connect(self.work)
        try:
            return [dict(r) for r in conn.execute("SELECT * FROM ledger ORDER BY id")]
        finally:
            conn.close()

    def test_prices(self) -> None:
        self.assertAlmostEqual(governor.cost(1_000_000, 0, 0), 0.10)
        self.assertAlmostEqual(governor.cost(1_000_000, 1_000_000, 0), 0.004)
        self.assertAlmostEqual(governor.cost(0, 0, 1_000_000), 0.50)
        self.assertAlmostEqual(governor.cost(100_000, 40_000, 2_000), 0.00716)
        self.assertEqual(governor.MODEL, "muse-ember-1.0")
        self.assertEqual(governor.MAX_INPUT_TOKENS, 190_000)

    def test_reserve_then_settle(self) -> None:
        g = Governor(self.work, cap_usd=0.01)
        rid = g.reserve("watch", "reel:1", est_input_tokens=12_000, max_output_tokens=3_000)
        self.assertAlmostEqual(g.reserved(), 0.0027)
        self.assertAlmostEqual(g.spent(), 0.0)
        self.assertAlmostEqual(g.remaining(), 0.0073)
        g.settle(rid, usage(12_100, 0, 900, 100), response_id="resp_1", latency=1.25)
        self.assertAlmostEqual(g.reserved(), 0.0)
        self.assertAlmostEqual(g.spent(), 0.00166)
        self.assertAlmostEqual(g.remaining(), 0.01 - 0.00166)
        row = self.rows()[0]
        self.assertEqual((row["stage"], row["ref"], row["model"], row["status"]),
                         ("watch", "reel:1", "muse-ember-1.0", "ok"))
        self.assertEqual((row["est_input_tokens"], row["max_output_tokens"]), (12_000, 3_000))
        self.assertEqual((row["input_tokens"], row["cached_tokens"], row["output_tokens"], row["reasoning_tokens"]),
                         (12_100, 0, 900, 100))
        self.assertAlmostEqual(row["cost_usd"], 0.00166)
        self.assertAlmostEqual(row["reserved_usd"], 0.0)
        self.assertEqual((row["response_id"], row["latency"]), ("resp_1", 1.25))
        self.assertTrue(row["ts"])

    def test_cached_tokens_are_cheaper(self) -> None:
        g = Governor(self.work, cap_usd=1.0)
        rid = g.reserve("ask", "q1", est_input_tokens=12_000, max_output_tokens=500)
        g.settle(rid, usage(12_000, 11_500, 200))
        self.assertAlmostEqual(g.spent(), (500 * 0.10 + 11_500 * 0.004 + 200 * 0.50) / 1e6)

    def test_budget_is_a_hard_wall(self) -> None:
        g = Governor(self.work, cap_usd=0.01)
        for i in range(3):
            g.reserve("watch", f"reel:{i}", est_input_tokens=12_000, max_output_tokens=3_000)
        with self.assertRaises(BudgetExceeded):
            g.reserve("watch", "reel:3", est_input_tokens=12_000, max_output_tokens=3_000)
        self.assertEqual(len(self.rows()), 3)
        self.assertAlmostEqual(g.reserved(), 0.0081)

    def test_long_context_tier_is_refused(self) -> None:
        g = Governor(self.work, cap_usd=100.0)
        g.reserve("watch", "ok", est_input_tokens=190_000, max_output_tokens=10)
        with self.assertRaises(TierExceeded):
            g.reserve("watch", "too-big", est_input_tokens=190_001, max_output_tokens=10)
        self.assertEqual(len(self.rows()), 1)

    def test_failed_request_costs_nothing_unknown_costs_the_reservation(self) -> None:
        g = Governor(self.work, cap_usd=1.0)
        a = g.reserve("watch", "a", est_input_tokens=12_000, max_output_tokens=3_000)
        b = g.reserve("watch", "b", est_input_tokens=12_000, max_output_tokens=3_000)
        g.settle(a, None, status="failed", error="HTTP 400")
        self.assertAlmostEqual(g.spent(), 0.0)
        g.settle(b, None, status="unknown", error="timeout")
        self.assertAlmostEqual(g.spent(), 0.0027)
        self.assertAlmostEqual(g.reserved(), 0.0)
        rows = {r["ref"]: r for r in self.rows()}
        self.assertEqual((rows["a"]["status"], rows["a"]["error"]), ("failed", "HTTP 400"))
        self.assertEqual((rows["b"]["status"], rows["b"]["error"]), ("unknown", "timeout"))
        self.assertAlmostEqual(rows["b"]["cost_usd"], 0.0027)

    def test_external_usage_counts_against_the_cap(self) -> None:
        g = Governor(self.work, cap_usd=0.02)
        g.record("build", "B1", input_tokens=469_640, cached_tokens=404_896, output_tokens=15_633,
                 reasoning_tokens=10_031, note="muse code session")
        expected = governor.cost(469_640, 404_896, 15_633)
        self.assertAlmostEqual(g.spent(), expected)
        row = self.rows()[0]
        self.assertEqual((row["status"], row["stage"], row["ref"], row["note"]),
                         ("external", "build", "B1", "muse code session"))
        with self.assertRaises(BudgetExceeded):
            g.reserve("watch", "x", est_input_tokens=50_000, max_output_tokens=1_000)

    def test_spend_survives_a_restart_and_orphans_count_as_spent(self) -> None:
        g1 = Governor(self.work, cap_usd=1.0)
        done = g1.reserve("watch", "done", est_input_tokens=12_000, max_output_tokens=3_000)
        g1.settle(done, usage(12_000, 0, 1_000))
        g1.reserve("watch", "crashed", est_input_tokens=12_000, max_output_tokens=3_000)
        g1.close()
        # A young reservation may belong to a process that is still running: it stays reserved and keeps counting.
        g2 = Governor(self.work, cap_usd=1.0)
        self.assertAlmostEqual(g2.reserved(), 0.0027)
        self.assertAlmostEqual(g2.spent(), governor.cost(12_000, 0, 1_000))
        self.assertAlmostEqual(g2.remaining(), 1.0 - governor.cost(12_000, 0, 1_000) - 0.0027)
        g2.close()
        # Once it is older than stale_after, the next start-up settles it at its full reservation.
        g3 = Governor(self.work, cap_usd=1.0, stale_after=0)
        self.assertAlmostEqual(g3.reserved(), 0.0)
        self.assertAlmostEqual(g3.spent(), governor.cost(12_000, 0, 1_000) + 0.0027)
        orphan = [r for r in self.rows() if r["ref"] == "crashed"][0]
        self.assertEqual(orphan["status"], "unknown")
        g3.close()

    def test_startup_converts_only_old_reservations(self) -> None:
        g1 = Governor(self.work, cap_usd=1.0)   # say, a watch run from the command line
        fresh = g1.reserve("watch", "fresh", est_input_tokens=12_000, max_output_tokens=3_000)
        old = g1.reserve("watch", "old", est_input_tokens=12_000, max_output_tokens=3_000)
        conn = db.connect(self.work)
        conn.execute("UPDATE ledger SET ts=? WHERE id=?", (stamp(minutes_ago=20), old))
        conn.commit()
        conn.close()
        g2 = Governor(self.work, cap_usd=1.0)   # the page starts while that run is busy
        rows = {r["ref"]: r for r in self.rows()}
        self.assertEqual(rows["fresh"]["status"], "reserved")
        self.assertEqual(rows["old"]["status"], "unknown")
        self.assertAlmostEqual(rows["old"]["cost_usd"], 0.0027)
        self.assertAlmostEqual(g2.reserved(), 0.0027)
        self.assertAlmostEqual(g2.spent(), 0.0027)
        g1.settle(fresh, usage(12_000, 0, 1_000))   # the first process finishes its call normally
        self.assertAlmostEqual(g2.spent(), 0.0027 + governor.cost(12_000, 0, 1_000))
        self.assertAlmostEqual(g2.reserved(), 0.0)
        g1.close()
        g2.close()

    def test_check_and_insert_is_one_transaction(self) -> None:
        g = Governor(self.work, cap_usd=0.0054)   # room for exactly two reservations of 0.0027
        g.reserve("watch", "first", est_input_tokens=12_000, max_output_tokens=3_000)
        other = sqlite3.connect(db.db_path(self.work), timeout=60, isolation_level=None)
        other.execute("BEGIN IMMEDIATE")   # another process is in the middle of its own reservation
        outcome: list[str] = []

        def attempt() -> None:
            try:
                g.reserve("watch", "second", est_input_tokens=12_000, max_output_tokens=3_000)
                outcome.append("reserved")
            except BudgetExceeded:
                outcome.append("refused")

        t = threading.Thread(target=attempt)
        t.start()
        time.sleep(0.5)   # reserve() must now be waiting for the write lock, not working from a stale total
        other.execute("INSERT INTO ledger (ts, stage, ref, model, status, est_input_tokens, max_output_tokens,"
                      " reserved_usd) VALUES (?, 'watch', 'other', 'muse-ember-1.0', 'reserved', 12000, 3000, 0.0027)",
                      (db.now(),))
        other.execute("COMMIT")
        t.join(30)
        other.close()
        self.assertEqual(outcome, ["refused"])
        self.assertAlmostEqual(g.reserved(), 0.0054)
        g.close()

    def test_processes_cannot_overspend(self) -> None:
        Governor(self.work, cap_usd=0.027).close()   # room for exactly ten reservations of 0.0027
        script = os.path.join(self.tmp, "reserve.py")
        with open(script, "w") as f:
            f.write(RESERVE_IN_ANOTHER_PROCESS)
        procs = [subprocess.Popen([sys.executable, script, helpers.REPO, self.work, "p%d" % i],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for i in range(6)]
        counts = []
        for p in procs:
            out, err = p.communicate(timeout=120)
            self.assertEqual(p.returncode, 0, err)
            counts.append(int(out.strip()))
        self.assertEqual(sum(counts), 10)
        g = Governor(self.work, cap_usd=0.027)
        self.assertLessEqual(g.reserved(), 0.027 + 1e-9)
        g.close()

    def test_threads_cannot_overspend(self) -> None:
        g = Governor(self.work, cap_usd=0.027)  # room for exactly ten reservations of 0.0027
        ok, refused = [], []

        def worker(i: int) -> None:
            try:
                ok.append(g.reserve("watch", f"reel:{i}", est_input_tokens=12_000, max_output_tokens=3_000))
            except BudgetExceeded:
                refused.append(i)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(50)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual((len(ok), len(refused)), (10, 40))
        self.assertLessEqual(g.reserved(), 0.027 + 1e-9)

    def test_summary(self) -> None:
        g = Governor(self.work, cap_usd=1.0)
        for i in range(2):
            rid = g.reserve("watch", f"reel:{i}", est_input_tokens=12_000, max_output_tokens=3_000)
            g.settle(rid, usage(12_000, 2_000, 500, 50))
        rid = g.reserve("ask", "q", est_input_tokens=1_000, max_output_tokens=200)
        g.settle(rid, usage(1_000, 0, 100))
        s = g.summary()
        self.assertEqual(s["watch"]["calls"], 2)
        self.assertEqual((s["watch"]["input_tokens"], s["watch"]["cached_tokens"], s["watch"]["output_tokens"]),
                         (24_000, 4_000, 1_000))
        self.assertAlmostEqual(s["watch"]["cost_usd"], 2 * governor.cost(12_000, 2_000, 500))
        self.assertEqual(s["total"]["calls"], 3)
        self.assertAlmostEqual(s["total"]["cost_usd"], g.spent())
        self.assertAlmostEqual(s["cap_usd"], 1.0)
        self.assertAlmostEqual(s["remaining_usd"], g.remaining())


if __name__ == "__main__":
    unittest.main()
