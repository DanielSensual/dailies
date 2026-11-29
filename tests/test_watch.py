"""Acceptance tests for `dailies watch` (brief B5). No network: a fake client stands in for Muse Ember."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import helpers  # noqa: E402
from dailies import db, governor, prompts, reels, watch  # noqa: E402
from dailies.governor import Governor  # noqa: E402
from dailies.meta import MetaError  # noqa: E402

USAGE = {"input_tokens": 12_000, "output_tokens": 900, "total_tokens": 12_900,
         "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 100}}
CALL_COST = governor.cost(12_000, 0, 900)
SPEECH_USAGE = {"input_tokens": 12_150, "output_tokens": 600, "total_tokens": 12_750,
                "input_tokens_details": {"cached_tokens": 11_517}, "output_tokens_details": {"reasoning_tokens": 50}}
SPEECH_COST = governor.cost(12_150, 11_517, 600)


def clip(n: int, **over) -> dict:
    base = {"n": n, "kind": "broll", "summary": "", "setting": "", "people": "", "speech": "none", "language": "",
            "quality": [], "moments": [], "quotes": [], "sounds": [], "text": [], "tags": []}
    base.update(over)
    return base


REEL1 = {"clips": [
    clip(1, kind="vlog", summary="A woman shows seashells on a beach.", setting="sunny beach",
         people="woman in a blue top", speech="some", language="en", quality=["shaky"],
         moments=[{"tc": "00:01", "text": "Woman holds four seashells"},
                  {"tc": "00:09", "text": "this time is outside clip one"}],
         quotes=[{"tc": "00:02", "text": "Look at these shells"}],
         sounds=["waves"], text=["BEACH RD"], tags=["beach", "seashells"]),
    clip(2, summary="A fish is released into the surf.", setting="shoreline", tags=["fish", "release"],
         moments=[{"tc": "00:05", "text": "Fish released into the surf"}, {"tc": "bogus", "text": "unreadable time"}]),
    clip(7, summary="there is no clip seven"),
], "hits": []}
REEL2 = {"clips": [clip(1, kind="interview", summary="A man talks about dancing.", speech="lots", language="en+es",
                        quotes=[{"tc": "00:03", "text": "We met at a bachata festival"}])], "hits": []}
REEL3 = {"clips": [clip(1, kind="drone", summary="Aerial view of a lake.",
                        moments=[{"tc": "00:02", "text": "Drone rises over the lake"}])], "hits": []}


class FakeClient:
    """Stands in for dailies.meta.MetaClient.

    `replies` maps a reel file name to the first-read reply: a payload dict, an Exception to raise,
    or a string of broken JSON. `speech` maps a reel file name to the reply of the second, spoken-lines
    pass: a list of hits, an Exception, or a string of broken JSON (default: no lines)."""

    def __init__(self, replies: dict, speech: dict | None = None) -> None:
        self.replies = replies
        self.speech = speech or {}
        self.uploaded: list[str] = []
        self.calls: list[dict] = []        # first reads
        self.followups: list[dict] = []    # continuation passes
        self.lock = threading.Lock()

    def upload(self, path: str, timeout: float = 600) -> str:
        with self.lock:
            self.uploaded.append(path)
        return "file-" + os.path.basename(path)

    @staticmethod
    def reply(payload, usage) -> dict:
        if isinstance(payload, Exception):
            raise payload
        if isinstance(payload, str):
            return {"text": payload, "json": None, "usage": usage, "id": "resp-x", "status": "incomplete",
                    "latency": 0.5, "headers": {}}
        return {"text": json.dumps(payload), "json": payload, "usage": usage, "id": "resp-x", "status": "completed",
                "latency": 0.5, "headers": {}}

    def respond(self, content, **kw) -> dict:
        with self.lock:
            self.calls.append({"content": content, **kw})
        return self.reply(self.replies[content[0]["file_id"][len("file-"):]], USAGE)

    def respond_messages(self, messages, **kw) -> dict:
        with self.lock:
            self.followups.append({"messages": messages, **kw})
        hits = self.speech.get(messages[0]["content"][0]["file_id"][len("file-"):], [])
        if isinstance(hits, list):
            hits = {"clips": [], "hits": hits}
        return self.reply(hits, SPEECH_USAGE)


class WatchTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = helpers.tmpdir("watch")
        self.root = os.path.join(self.tmp, "footage")
        self.work = os.path.join(self.tmp, "work")
        self.conn = db.connect(self.work)
        self.ids = {}
        for rel, seconds in (("x/a.mp4", 4.0), ("x/b.mp4", 2.5), ("x/c.mp4", 10.0)):
            clip_id = helpers.add_fake_clip(self.conn, self.root, rel, seconds)
            proxy = helpers.make_mezz(os.path.join(self.work, "mezz", "000", "%06d.mp4" % clip_id), seconds)
            helpers.add_mezz_row(self.conn, clip_id, proxy)
            self.ids[rel] = clip_id
        # reel 1 = a + b, reel 2 = first half of c, reel 3 = second half of c
        summary = reels.build(self.work, reel_len=8.0, jobs=2)
        assert (summary["built"], summary["failed"]) == (3, 0), summary
        self.replies = {"00001.mp4": REEL1, "00002.mp4": REEL2, "00003.mp4": REEL3}

    def tearDown(self) -> None:
        self.conn.close()
        helpers.rmtree(self.tmp)

    def q(self, sql: str, args: tuple = ()) -> list[dict]:
        return [dict(r) for r in self.conn.execute(sql, args)]

    def run_watch(self, client=None, cap: float = 1.0, **kw) -> tuple[dict, FakeClient]:
        client = client or FakeClient(self.replies)
        gov = Governor(self.work, cap_usd=cap)
        try:
            return watch.watch(self.work, client=client, governor=gov, **kw), client
        finally:
            gov.close()

    def test_parse_tc(self) -> None:
        self.assertEqual(watch.parse_tc("00:20"), 20.0)
        self.assertEqual(watch.parse_tc("1:05"), 65.0)
        self.assertEqual(watch.parse_tc("01:02:03"), 3723.0)
        self.assertEqual(watch.parse_tc(" 00:00-00:12 "), 0.0)
        self.assertEqual(watch.parse_tc("R00016 02:13"), 133.0)
        for bad in ("", "bogus", "02:75", "12", None):
            self.assertIsNone(watch.parse_tc(bad))

    def test_watch_sends_reel_first_with_the_shared_schema(self) -> None:
        summary, client = self.run_watch(jobs=2)
        self.assertEqual((summary["watched"], summary["invalid"], summary["failed"], summary["skipped"]), (3, 0, 0, 0))
        self.assertFalse(summary["stopped_for_budget"])
        self.assertEqual(sorted(os.path.basename(p) for p in client.uploaded), ["00001.mp4", "00002.mp4", "00003.mp4"])
        call = [c for c in client.calls if c["content"][0]["file_id"] == "file-00001.mp4"][0]
        items = self.q("SELECT * FROM reel_items WHERE reel_id=1 ORDER BY seq")
        self.assertEqual(call["content"], [
            {"type": "input_file", "file_id": "file-00001.mp4"},
            {"type": "input_text", "text": prompts.watch_prompt(items)},
        ])
        self.assertEqual(call["schema"], prompts.SCHEMA)
        self.assertEqual(call["schema_name"], prompts.SCHEMA_NAME)
        self.assertEqual(call["effort"], prompts.EFFORT)
        self.assertEqual(call["cache_key"], "dailies-r00001")
        self.assertEqual(call["max_output_tokens"], 8000)
        self.assertEqual(self.q("SELECT reel_id, file_id FROM uploads ORDER BY reel_id")[0],
                         {"reel_id": 1, "file_id": "file-00001.mp4"})

        # Reels 1 and 2 have speech, so each gets a second pass, sent as a continuation of the first exchange
        # (that is what makes it a cache hit). Reel 3 is a silent drone shot and gets none.
        self.assertEqual(sorted(f["messages"][0]["content"][0]["file_id"] for f in client.followups),
                         ["file-00001.mp4", "file-00002.mp4"])
        follow = [f for f in client.followups if f["messages"][0]["content"][0]["file_id"] == "file-00001.mp4"][0]
        self.assertEqual(follow["messages"], prompts.followup_messages("file-00001.mp4", items, prompts.speech_followup()))
        self.assertEqual((follow["schema"], follow["schema_name"], follow["effort"], follow["cache_key"],
                          follow["max_output_tokens"]),
                         (prompts.SCHEMA, prompts.SCHEMA_NAME, prompts.EFFORT, "dailies-r00001", 4000))
        self.assertEqual((summary["speech_passes"], summary["lines"]), (2, 0))

    def test_logs_and_moments_are_stored_with_source_times(self) -> None:
        self.run_watch(jobs=2)
        a, b, c = self.ids["x/a.mp4"], self.ids["x/b.mp4"], self.ids["x/c.mp4"]
        watches = self.q("SELECT * FROM watches ORDER BY reel_id")
        self.assertEqual([w["status"] for w in watches], ["ok", "ok", "ok"])
        self.assertEqual(json.loads(watches[0]["raw"]), REEL1)
        self.assertEqual(watches[0]["prompt_version"], prompts.PROMPT_VERSION)
        self.assertTrue(watches[0]["ledger_id"] and watches[0]["watched_at"])

        logs = self.q("SELECT * FROM logs ORDER BY reel_id, seq")
        self.assertEqual([(r["reel_id"], r["seq"], r["clip_id"]) for r in logs], [(1, 0, a), (1, 1, b), (2, 0, c), (3, 0, c)])
        first = logs[0]
        self.assertEqual((first["kind"], first["summary"], first["setting"], first["people"], first["speech"], first["language"]),
                         ("vlog", "A woman shows seashells on a beach.", "sunny beach", "woman in a blue top", "some", "en"))
        self.assertEqual((json.loads(first["quality"]), json.loads(first["sounds"]), json.loads(first["screen_text"]),
                          json.loads(first["tags"])), (["shaky"], ["waves"], ["BEACH RD"], ["beach", "seashells"]))

        moments = self.q("SELECT reel_id, seq, clip_id, kind, reel_time, src_time, text FROM moments ORDER BY reel_id, reel_time")
        self.assertEqual(moments, [
            {"reel_id": 1, "seq": 0, "clip_id": a, "kind": "moment", "reel_time": 1.0, "src_time": 1.0, "text": "Woman holds four seashells"},
            {"reel_id": 1, "seq": 0, "clip_id": a, "kind": "quote", "reel_time": 2.0, "src_time": 2.0, "text": "Look at these shells"},
            {"reel_id": 1, "seq": 1, "clip_id": b, "kind": "moment", "reel_time": 5.0, "src_time": 1.0, "text": "Fish released into the surf"},
            {"reel_id": 2, "seq": 0, "clip_id": c, "kind": "quote", "reel_time": 3.0, "src_time": 3.0, "text": "We met at a bachata festival"},
            {"reel_id": 3, "seq": 0, "clip_id": c, "kind": "moment", "reel_time": 2.0, "src_time": 7.0, "text": "Drone rises over the lake"},
        ])

    def test_everything_is_searchable(self) -> None:
        self.run_watch(jobs=2)
        a, c = self.ids["x/a.mp4"], self.ids["x/c.mp4"]

        def find(term: str) -> set:
            return {(r["kind"], r["clip_id"], r["src_time"]) for r in
                    self.q("SELECT kind, clip_id, src_time FROM search WHERE search MATCH ?", (term,))}

        self.assertEqual(find("seashell"), {("clip", a, 0.0), ("moment", a, 1.0)})
        self.assertEqual(find("festival"), {("quote", c, 3.0)})
        self.assertEqual(find("drone"), {("moment", c, 7.0)})
        self.assertEqual(find("lake"), {("clip", c, 5.0), ("moment", c, 7.0)})
        self.assertEqual(find("shaky"), set())  # quality flags are not search text

    def test_every_call_is_in_the_ledger(self) -> None:
        summary, _ = self.run_watch(jobs=2)
        rows = self.q("SELECT stage, ref, status, input_tokens, output_tokens, cost_usd FROM ledger ORDER BY ref")
        self.assertEqual([(r["stage"], r["ref"], r["status"]) for r in rows],
                         [("watch", "reel:1", "ok"), ("watch", "reel:1:speech", "ok"), ("watch", "reel:2", "ok"),
                          ("watch", "reel:2:speech", "ok"), ("watch", "reel:3", "ok")])
        self.assertAlmostEqual(sum(r["cost_usd"] for r in rows), 3 * CALL_COST + 2 * SPEECH_COST)
        self.assertAlmostEqual(summary["cost_usd"], 3 * CALL_COST + 2 * SPEECH_COST)
        self.assertAlmostEqual(summary["footage_hours"], (6.5 + 5.0 + 5.0) / 3600.0)

    def test_resume_makes_no_new_calls(self) -> None:
        self.run_watch(jobs=2)
        summary, client = self.run_watch(jobs=2)
        self.assertEqual((summary["watched"], summary["skipped"]), (0, 3))
        self.assertEqual((client.calls, client.followups, client.uploaded), ([], [], []))
        self.assertEqual(len(self.q("SELECT * FROM ledger")), 5)

    def test_budget_stop_leaves_the_rest_unwatched(self) -> None:
        # A reservation is priced at its worst case: about 3,500 input + 8,000 output tokens = $0.0044.
        # The first reel fits under a $0.005 cap and settles at $0.00165; the second no longer fits.
        summary, client = self.run_watch(cap=0.005, jobs=1)
        self.assertEqual(summary["watched"], 1)
        self.assertTrue(summary["stopped_for_budget"])
        self.assertEqual((len(client.calls), len(client.followups)), (1, 1))
        self.assertEqual(len(self.q("SELECT * FROM watches")), 1)
        self.assertEqual([r["ref"] for r in self.q("SELECT ref FROM ledger ORDER BY id")], ["reel:1", "reel:1:speech"])

    def test_api_error_is_recorded_and_retried_next_run(self) -> None:
        self.replies["00002.mp4"] = MetaError(400, "bad request", False)
        summary, _ = self.run_watch(jobs=2)
        self.assertEqual((summary["watched"], summary["failed"]), (2, 1))
        w = self.q("SELECT * FROM watches WHERE reel_id=2")[0]
        self.assertEqual(w["status"], "error")
        self.assertIn("400", w["error"])
        led = self.q("SELECT status, cost_usd FROM ledger WHERE ref='reel:2'")[0]
        self.assertEqual((led["status"], led["cost_usd"]), ("failed", 0.0))
        self.assertEqual(self.q("SELECT * FROM logs WHERE reel_id=2"), [])

        self.replies["00002.mp4"] = REEL2
        summary, client = self.run_watch(jobs=2)
        self.assertEqual((summary["watched"], summary["failed"], summary["skipped"]), (1, 0, 2))
        self.assertEqual(client.uploaded, [])  # the earlier upload is reused
        self.assertEqual(self.q("SELECT status FROM watches WHERE reel_id=2")[0]["status"], "ok")
        self.assertEqual(len(self.q("SELECT * FROM logs WHERE reel_id=2")), 1)

    def test_timeout_counts_as_spent(self) -> None:
        self.replies["00003.mp4"] = MetaError(0, "", True)
        summary, _ = self.run_watch(jobs=2)
        self.assertEqual(summary["failed"], 1)
        led = self.q("SELECT status, cost_usd FROM ledger WHERE ref='reel:3'")[0]
        self.assertEqual(led["status"], "unknown")
        self.assertGreater(led["cost_usd"], 0.004)

    def test_broken_json_is_kept_and_still_paid_for(self) -> None:
        self.replies["00001.mp4"] = '{"clips": [{"n": 1, "kind": "vl'
        summary, _ = self.run_watch(jobs=2)
        self.assertEqual((summary["watched"], summary["invalid"]), (2, 1))
        w = self.q("SELECT * FROM watches WHERE reel_id=1")[0]
        self.assertEqual((w["status"], w["raw"]), ("invalid", '{"clips": [{"n": 1, "kind": "vl'))
        led = self.q("SELECT status, cost_usd FROM ledger WHERE ref='reel:1'")[0]
        self.assertEqual(led["status"], "ok")
        self.assertAlmostEqual(led["cost_usd"], CALL_COST)
        self.assertEqual(self.q("SELECT * FROM logs WHERE reel_id=1"), [])

    def test_spoken_lines_from_the_second_pass_replace_first_pass_quotes(self) -> None:
        speech = {"00001.mp4": [
            {"n": 1, "tc": "00:02", "text": "Look at these shells, babe"},
            {"n": 1, "tc": "00:03", "text": "I found four of them"},
            {"n": 2, "tc": "00:06", "text": "There he goes"},
            {"n": 2, "tc": "00:30", "text": "this time is outside clip two"},
            {"n": 9, "tc": "00:01", "text": "there is no clip nine"},
        ]}
        summary, _ = self.run_watch(client=FakeClient(self.replies, speech), jobs=2)
        self.assertEqual((summary["speech_passes"], summary["lines"]), (2, 3))
        a, b, c = self.ids["x/a.mp4"], self.ids["x/b.mp4"], self.ids["x/c.mp4"]
        quotes = self.q("SELECT reel_id, seq, clip_id, reel_time, src_time, text FROM moments WHERE kind='quote'"
                        " ORDER BY reel_id, reel_time")
        self.assertEqual(quotes, [
            {"reel_id": 1, "seq": 0, "clip_id": a, "reel_time": 2.0, "src_time": 2.0, "text": "Look at these shells, babe"},
            {"reel_id": 1, "seq": 0, "clip_id": a, "reel_time": 3.0, "src_time": 3.0, "text": "I found four of them"},
            {"reel_id": 1, "seq": 1, "clip_id": b, "reel_time": 6.0, "src_time": 2.0, "text": "There he goes"},
            # reel 2's second pass heard nothing, so its first-pass quote stays
            {"reel_id": 2, "seq": 0, "clip_id": c, "reel_time": 3.0, "src_time": 3.0, "text": "We met at a bachata festival"},
        ])
        # moments from the first pass are untouched, and the index follows the quotes
        self.assertEqual(len(self.q("SELECT * FROM moments WHERE kind='moment' AND reel_id=1")), 2)
        found = self.q("SELECT kind, clip_id, src_time FROM search WHERE search MATCH 'shells' ORDER BY src_time")
        self.assertEqual([(r["kind"], r["src_time"]) for r in found if r["kind"] == "quote"], [("quote", 2.0)])
        self.assertEqual(self.q("SELECT body FROM search WHERE kind='quote' AND reel_id=1 ORDER BY src_time, body")[0]["body"],
                         "Look at these shells, babe")
        passes = self.q("SELECT reel_id, name, status, found, stored FROM passes ORDER BY reel_id")
        self.assertEqual(passes, [
            {"reel_id": 1, "name": "speech", "status": "ok", "found": 5, "stored": 3},
            {"reel_id": 2, "name": "speech", "status": "ok", "found": 0, "stored": 0},
        ])

    def test_a_failed_second_pass_keeps_the_first_pass_log(self) -> None:
        speech = {"00001.mp4": MetaError(500, "boom", True), "00002.mp4": '{"clips": [], "hi'}
        summary, _ = self.run_watch(client=FakeClient(self.replies, speech), jobs=2)
        self.assertEqual((summary["watched"], summary["failed"], summary["speech_passes"], summary["lines"]), (3, 0, 0, 0))
        self.assertEqual([w["status"] for w in self.q("SELECT status FROM watches ORDER BY reel_id")], ["ok", "ok", "ok"])
        self.assertEqual(len(self.q("SELECT * FROM moments WHERE kind='quote'")), 2)
        passes = {r["reel_id"]: r for r in self.q("SELECT * FROM passes")}
        self.assertEqual((passes[1]["status"], passes[2]["status"]), ("error", "invalid"))
        self.assertIn("500", passes[1]["error"])
        led = {r["ref"]: r for r in self.q("SELECT ref, status, cost_usd FROM ledger")}
        self.assertEqual(led["reel:1:speech"]["status"], "unknown")       # a 500 may have been billed
        self.assertEqual(led["reel:2:speech"]["status"], "ok")            # an unusable reply is still paid for
        self.assertAlmostEqual(led["reel:2:speech"]["cost_usd"], SPEECH_COST)

    def test_speech_pass_can_be_turned_off(self) -> None:
        summary, client = self.run_watch(jobs=2, speech=False)
        self.assertEqual((summary["watched"], summary["speech_passes"], client.followups), (3, 0, []))
        self.assertEqual(self.q("SELECT * FROM passes"), [])

    def test_force_rewatch_replaces_old_rows(self) -> None:
        self.run_watch(jobs=2)
        summary, client = self.run_watch(jobs=2, force=True, limit=1)
        self.assertEqual((summary["watched"], len(client.calls), client.uploaded), (1, 1, []))
        self.assertEqual(len(self.q("SELECT * FROM logs WHERE reel_id=1")), 2)
        self.assertEqual(len(self.q("SELECT * FROM moments WHERE reel_id=1")), 3)
        self.assertEqual(len(self.q("SELECT * FROM search WHERE reel_id=1")), 5)

    def test_cli_needs_a_key(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "MODEL_API_KEY"}
        proc = subprocess.run([sys.executable, "-m", "dailies", "watch", "--work", self.work, "--limit", "1"],
                              cwd=helpers.REPO, capture_output=True, text=True, env=env)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("MODEL_API_KEY", proc.stderr)
        self.assertEqual(self.q("SELECT * FROM ledger"), [])


if __name__ == "__main__":
    unittest.main()
