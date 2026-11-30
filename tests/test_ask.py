"""Acceptance tests for `dailies ask` (brief B7). No network: a fake client stands in for Muse Ember."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import helpers  # noqa: E402
from dailies import ask, db, governor, prompts, search, watch  # noqa: E402
from dailies.governor import Governor  # noqa: E402

TEXT_USAGE = {"input_tokens": 500, "output_tokens": 100, "input_tokens_details": {"cached_tokens": 0},
              "output_tokens_details": {"reasoning_tokens": 40}}
REEL_USAGE = {"input_tokens": 12_000, "output_tokens": 200, "input_tokens_details": {"cached_tokens": 11_500},
              "output_tokens_details": {"reasoning_tokens": 60}}
TEXT_COST = governor.cost(500, 0, 100)
REEL_COST = governor.cost(12_000, 11_500, 200)


def clip(n: int, **over) -> dict:
    base = {"n": n, "kind": "broll", "summary": "", "setting": "", "people": "", "speech": "none", "language": "",
            "quality": [], "moments": [], "quotes": [], "sounds": [], "text": [], "tags": []}
    base.update(over)
    return base


class FakeClient:
    """Routes by schema name: "plan" and "judge" are text-only calls, "dailies" is a reel call."""

    def __init__(self, plan, picks, hits: dict | None = None) -> None:
        self.plan = plan          # dict, or a str of broken JSON
        self.picks = picks        # list of substrings to pick from the candidate lines, or a str of broken JSON,
        #                           or a list of raw {"id", "why"} dicts when its first element is a dict
        self.hits = hits or {}    # file id -> list of {"n", "tc", "text"}
        self.calls: list[dict] = []
        self.lock = threading.Lock()

    def reply(self, payload, usage) -> dict:
        if isinstance(payload, str):
            return {"text": payload, "json": None, "usage": usage, "id": "resp", "status": "incomplete",
                    "latency": 0.1, "headers": {}}
        return {"text": json.dumps(payload), "json": payload, "usage": usage, "id": "resp", "status": "completed",
                "latency": 0.1, "headers": {}}

    def respond(self, content, **kw) -> dict:
        with self.lock:
            self.calls.append({"content": content, **kw})
        name = kw.get("schema_name")
        if name == prompts.PLAN_NAME:
            return self.reply(self.plan, TEXT_USAGE)
        if name == prompts.JUDGE_NAME:
            if isinstance(self.picks, str):
                return self.reply(self.picks, TEXT_USAGE)
            if self.picks and isinstance(self.picks[0], dict):
                return self.reply({"picks": self.picks}, TEXT_USAGE)
            lines = re.findall(r"^(\d+) \| \w+ \| .*$", content[0]["text"], flags=re.M)
            text_lines = [l for l in content[0]["text"].splitlines() if re.match(r"^\d+ \| ", l)]
            assert len(lines) == len(text_lines)
            picks = []
            for wanted in self.picks:
                for line in text_lines:
                    if wanted in line:
                        picks.append({"id": int(line.split(" | ", 1)[0]), "why": "matches " + wanted[:20]})
                        break
            return self.reply({"picks": picks}, TEXT_USAGE)
        raise AssertionError("reel calls must go through respond_messages, as a continuation of the first watch")

    def respond_messages(self, messages, **kw) -> dict:
        assert kw.get("schema_name") == prompts.SCHEMA_NAME, kw.get("schema_name")
        with self.lock:
            self.calls.append({"messages": messages, "content": messages[0]["content"], **kw})
        return self.reply({"clips": [], "hits": self.hits.get(messages[0]["content"][0]["file_id"], [])}, REEL_USAGE)

    def named(self, name: str) -> list[dict]:
        return [c for c in self.calls if c.get("schema_name") == name]


class AskTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = helpers.tmpdir("ask")
        self.root = os.path.join(self.tmp, "footage")
        self.work = os.path.join(self.tmp, "work")
        self.conn = db.connect(self.work)
        c = self.conn
        self.beach = helpers.add_fake_clip(c, self.root, "trip/beach.mp4", 60.0)
        self.talk = helpers.add_fake_clip(c, self.root, "trip/talk.mp4", 120.0)
        self.aerial = helpers.add_fake_clip(c, self.root, "drone/lake.mp4", 30.0)
        self.phone = helpers.add_fake_clip(c, self.root, "phone/vertical.mp4", 20.0, portrait=True)
        for reel_id, duration, n in ((1, 120.0, 2), (2, 60.0, 1), (3, 50.0, 2)):
            c.execute("INSERT INTO reels (id, orientation, group_dir, duration, n_items, path) VALUES (?,?,?,?,?,?)",
                      (reel_id, "landscape", self.root, duration, n, "/nowhere/%05d.mp4" % reel_id))
            c.execute("INSERT INTO watches (reel_id, status, prompt_version, watched_at) VALUES (?,?,?,?)",
                      (reel_id, "ok", prompts.PROMPT_VERSION, db.now()))
        for row in ((1, 0, self.beach, 0.0, 60.0, 0.0, 60.0), (1, 1, self.talk, 60.0, 120.0, 0.0, 60.0),
                    (2, 0, self.talk, 0.0, 60.0, 60.0, 120.0),
                    (3, 0, self.aerial, 0.0, 30.0, 0.0, 30.0), (3, 1, self.phone, 30.0, 50.0, 0.0, 20.0)):
            c.execute("INSERT INTO reel_items (reel_id, seq, clip_id, reel_start, reel_end, src_start, src_end)"
                      " VALUES (?,?,?,?,?,?,?)", row)
        # reels 1 and 3 were uploaded; reel 2 was not, so it can never be verified
        for reel_id in (1, 3):
            c.execute("INSERT INTO uploads (reel_id, file_id, bytes, uploaded_at) VALUES (?,?,?,?)",
                      (reel_id, "file-%d" % reel_id, 1000, db.now()))
        c.commit()
        watch.store_log(c, 1, {"clips": [
            clip(1, kind="vlog", summary="A couple catches a fish on the beach and releases it.", setting="sunny beach",
                 tags=["beach", "fishing"],
                 moments=[{"tc": "00:20", "text": "Hook removed from the fish with pliers"},
                          {"tc": "00:48", "text": "Man holds the fish up for the camera"},
                          {"tc": "00:59", "text": "Man releases the fish into the surf"}],
                 quotes=[{"tc": "00:53", "text": "That's a big boy"}]),
            clip(2, kind="interview", summary="A dancer talks about his first festival.", speech="lots", language="en",
                 quotes=[{"tc": "01:34", "text": "So how was your first festival in the US?"}]),
        ], "hits": []})
        watch.store_log(c, 2, {"clips": [
            clip(1, kind="interview", summary="The dancer talks about teaching bachata.", speech="lots", language="en",
                 quotes=[{"tc": "00:10", "text": "Teaching changed how I dance"}]),
        ], "hits": []})
        watch.store_log(c, 3, {"clips": [
            clip(1, kind="drone", summary="Aerial orbit of a lake at sunset.", tags=["drone", "lake", "sunset"],
                 moments=[{"tc": "00:05", "text": "Drone rises over the water at sunset"}]),
            clip(2, kind="vlog", summary="A man dances on a beach at sunset.", tags=["dance", "beach", "sunset"],
                 moments=[{"tc": "00:35", "text": "Man spins on the sand"}]),
        ], "hits": []})

    def tearDown(self) -> None:
        self.conn.close()
        helpers.rmtree(self.tmp)

    def run_ask(self, question: str, client: FakeClient, cap: float = 1.0, **kw) -> dict:
        gov = Governor(self.work, cap_usd=cap)
        try:
            return ask.ask(self.work, question, client=client, governor=gov, **kw)
        finally:
            gov.close()

    def ledger(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute("SELECT stage, ref, status, cost_usd FROM ledger ORDER BY id")]

    FISH_PLAN = {"groups": [["fish", "release"], ["fish"]], "kinds": [], "want": "any"}
    FISH_HITS = {"file-1": [{"n": 1, "tc": "00:58", "text": "Man lowers the fish into the surf"},
                            {"n": 1, "tc": "00:30", "text": "Fish flops on the sand"},
                            {"n": 1, "tc": "09:99", "text": "unreadable time is dropped"},
                            {"n": 2, "tc": "00:10", "text": "time outside clip two is dropped"}]}

    def test_plan_search_judge_then_verify_on_the_reel(self) -> None:
        question = "fish being released"
        client = FakeClient(self.FISH_PLAN, ["releases the fish into the surf", "holds the fish up"], self.FISH_HITS)
        result = self.run_ask(question, client)

        plan_call = client.named(prompts.PLAN_NAME)[0]
        self.assertEqual(plan_call["content"], [{"type": "input_text", "text": prompts.plan_prompt(question)}])
        self.assertEqual((plan_call["schema"], plan_call["effort"]), (prompts.PLAN_SCHEMA, prompts.EFFORT))
        candidates = search.search(self.conn, self.FISH_PLAN["groups"], limit=60)
        judge_call = client.named(prompts.JUDGE_NAME)[0]
        self.assertEqual(judge_call["content"], [{"type": "input_text", "text": prompts.judge_prompt(question, candidates, 12)}])
        self.assertEqual(judge_call["schema"], prompts.JUDGE_SCHEMA)
        reel_calls = client.named(prompts.SCHEMA_NAME)
        self.assertEqual(len(reel_calls), 1)
        items = [dict(r) for r in self.conn.execute("SELECT * FROM reel_items WHERE reel_id=1 ORDER BY seq")]
        self.assertEqual(reel_calls[0]["messages"],
                         prompts.followup_messages("file-1", items, prompts.ask_followup(question)))
        self.assertEqual((reel_calls[0]["schema"], reel_calls[0]["effort"], reel_calls[0]["cache_key"],
                          reel_calls[0]["max_output_tokens"]),
                         (prompts.SCHEMA, prompts.EFFORT, "dailies-r00001", 1500))

        got = [(r["source"], r["verified"], r["kind"], r["clip_id"], r["src_time"], r["text"]) for r in result["results"]]
        self.assertEqual(got, [
            ("index", True, "moment", self.beach, 59.0, "Man releases the fish into the surf"),
            ("rewatch", True, "moment", self.beach, 30.0, "Fish flops on the sand"),
            ("index", False, "moment", self.beach, 48.0, "Man holds the fish up for the camera"),
        ])
        first = result["results"][0]
        self.assertEqual((first["rank"], first["relpath"], first["reel_id"], first["reel_time"], first["duration"]),
                         (1, "trip/beach.mp4", 1, 59.0, 60.0))
        self.assertEqual(first["path"], os.path.join(os.path.abspath(self.root), "trip", "beach.mp4"))
        self.assertTrue(first["why"].startswith("matches"))
        self.assertEqual([r["rank"] for r in result["results"]], [1, 2, 3])
        added = result["results"][1]
        self.assertEqual((added["relpath"], added["reel_id"], added["reel_time"], added["why"]),
                         ("trip/beach.mp4", 1, 30.0, ""))

        self.assertEqual((result["mode"], result["question"], result["calls"], result["candidates"]),
                         ("index", question, 3, len(candidates)))
        self.assertEqual(result["plan"], self.FISH_PLAN)
        self.assertEqual((result["input_tokens"], result["cached_tokens"], result["output_tokens"]), (13_000, 11_500, 400))
        self.assertAlmostEqual(result["cost_usd"], 2 * TEXT_COST + REEL_COST)
        self.assertFalse(result["stopped_for_budget"])
        self.assertEqual([(r["stage"], r["ref"], r["status"]) for r in self.ledger()],
                         [("ask", "plan", "ok"), ("ask", "judge", "ok"), ("ask", "verify:reel:1", "ok")])
        saved = dict(self.conn.execute("SELECT * FROM answers WHERE id=?", (result["answer_id"],)).fetchone())
        self.assertEqual((saved["question"], saved["mode"]), (question, "index"))
        self.assertEqual(json.loads(saved["result"])["results"], result["results"])
        self.assertAlmostEqual(saved["cost_usd"], result["cost_usd"])

    def test_a_reel_that_was_never_uploaded_cannot_be_verified(self) -> None:
        client = FakeClient({"groups": [["teaching"]], "kinds": [], "want": "quotes"}, ["Teaching changed"])
        result = self.run_ask("what he said about teaching", client)
        self.assertEqual([(r["verified"], r["kind"], r["clip_id"], r["src_time"]) for r in result["results"]],
                         [(None, "quote", self.talk, 70.0)])
        self.assertEqual((result["calls"], client.named(prompts.SCHEMA_NAME)), (2, []))

    def test_no_verify_makes_no_reel_calls(self) -> None:
        client = FakeClient(self.FISH_PLAN, ["releases the fish"], self.FISH_HITS)
        result = self.run_ask("fish being released", client, verify=False)
        self.assertEqual([(r["source"], r["verified"]) for r in result["results"]], [("index", None)])
        self.assertEqual(client.named(prompts.SCHEMA_NAME), [])

    def test_nothing_found_skips_the_judge(self) -> None:
        client = FakeClient({"groups": [["zebra"]], "kinds": [], "want": "any"}, [])
        result = self.run_ask("a zebra", client)
        self.assertEqual((result["results"], result["calls"], result["candidates"]), ([], 1, 0))
        self.assertEqual(client.named(prompts.JUDGE_NAME), [])

    def test_filters_are_relaxed_when_they_find_nothing(self) -> None:
        client = FakeClient({"groups": [["sunset"]], "kinds": ["interview"], "want": "quotes"}, ["Drone rises"])
        result = self.run_ask("sunset", client, verify=False)
        self.assertEqual([(r["kind"], r["clip_id"]) for r in result["results"]], [("moment", self.aerial)])

    def test_broken_plan_and_broken_judge_fall_back(self) -> None:
        client = FakeClient('{"groups": [["sun', '{"picks": [{"id"')
        result = self.run_ask("sunset over the lake", client, verify=False, top=2)
        # fallback plan: one group per question word longer than three letters -> sunset, over, lake
        self.assertEqual(result["plan"], {"groups": [["sunset"], ["over"], ["lake"]], "kinds": [], "want": "any"})
        expected = search.search(self.conn, [["sunset"], ["over"], ["lake"]], limit=60)[:2]
        self.assertEqual([(r["kind"], r["clip_id"], r["src_time"]) for r in result["results"]],
                         [(c["kind"], c["clip_id"], c["src_time"]) for c in expected])
        self.assertEqual(result["calls"], 2)

    def test_bad_pick_ids_are_ignored(self) -> None:
        client = FakeClient(self.FISH_PLAN, [{"id": 999, "why": "x"}, {"id": 1, "why": "first"}, {"id": 1, "why": "again"},
                                             {"id": 0, "why": "zero"}, {"id": "2", "why": "not an int"}])
        result = self.run_ask("fish being released", client, verify=False)
        self.assertEqual(len(result["results"]), 1)
        self.assertEqual(result["results"][0]["why"], "first")

    def test_rewatch_shows_its_price_before_spending(self) -> None:
        client = FakeClient(self.FISH_PLAN, [])
        result = self.run_ask("someone laughing", client, rewatch=True, max_cost=0.0001)
        est = result["estimate"]
        self.assertTrue(result["needs_confirmation"])
        self.assertEqual((result["mode"], result["results"], est["reels"]), ("rewatch", [], 2))
        tokens = [watch.estimate_tokens(120.0) + 600, watch.estimate_tokens(50.0) + 600]
        self.assertAlmostEqual(est["worst_usd"], sum(governor.cost(t, 0, 1500) for t in tokens))
        self.assertAlmostEqual(est["cached_usd"], sum(governor.cost(t, t, 300) for t in tokens))
        self.assertEqual((client.calls, self.ledger()), ([], []))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM answers").fetchone()[0], 0)

    def test_rewatch_asks_every_watched_reel(self) -> None:
        hits = {"file-1": [{"n": 2, "tc": "01:10", "text": "Dancer laughs at the question"}],
                "file-3": [{"n": 2, "tc": "00:35", "text": "Man laughs while spinning"},
                           {"n": 1, "tc": "00:02", "text": "Laughter heard off camera"}]}
        client = FakeClient(self.FISH_PLAN, [], hits)
        result = self.run_ask("someone laughing", client, rewatch=True, yes=True, jobs=2)
        self.assertEqual(sorted(c["content"][0]["file_id"] for c in client.named(prompts.SCHEMA_NAME)), ["file-1", "file-3"])
        self.assertEqual((client.named(prompts.PLAN_NAME), client.named(prompts.JUDGE_NAME)), ([], []))
        got = [(r["source"], r["verified"], r["clip_id"], r["reel_id"], r["reel_time"], r["src_time"], r["text"])
               for r in result["results"]]
        self.assertEqual(got, [
            ("rewatch", True, self.talk, 1, 70.0, 10.0, "Dancer laughs at the question"),
            ("rewatch", True, self.aerial, 3, 2.0, 2.0, "Laughter heard off camera"),
            ("rewatch", True, self.phone, 3, 35.0, 5.0, "Man laughs while spinning"),
        ])
        self.assertEqual((result["mode"], result["calls"], result["needs_confirmation"]), ("rewatch", 2, False))
        self.assertAlmostEqual(result["cost_usd"], 2 * REEL_COST)
        self.assertEqual(result["cached_tokens"], 23_000)
        self.assertEqual(sorted(r["ref"] for r in self.ledger()), ["rewatch:reel:1", "rewatch:reel:3"])
        self.assertEqual(self.conn.execute("SELECT mode FROM answers").fetchone()[0], "rewatch")

    def test_rewatch_stays_inside_the_scope(self) -> None:
        # the owner narrowed the scope after the watch: reel 3 now holds nothing in scope, and in
        # reel 1 the beach clip is out. Reel 3 is not asked; a hit on the beach clip is dropped.
        self.conn.executemany("UPDATE clips SET skip_reason='excluded' WHERE id=?",
                              [(self.aerial,), (self.phone,), (self.beach,)])
        self.conn.commit()
        hits = {"file-1": [{"n": 1, "tc": "00:30", "text": "Fish flops on the sand"},
                           {"n": 2, "tc": "01:10", "text": "Dancer laughs at the question"}],
                "file-3": [{"n": 1, "tc": "00:02", "text": "Laughter heard off camera"}]}
        client = FakeClient(self.FISH_PLAN, [], hits)
        result = self.run_ask("someone laughing", client, rewatch=True, yes=True)
        self.assertEqual([c["content"][0]["file_id"] for c in client.named(prompts.SCHEMA_NAME)], ["file-1"])
        self.assertEqual([(r["clip_id"], r["text"]) for r in result["results"]],
                         [(self.talk, "Dancer laughs at the question")])

    def test_rewatch_can_be_limited_to_kinds(self) -> None:
        client = FakeClient(self.FISH_PLAN, [], {})
        result = self.run_ask("orbit shots", client, rewatch=True, yes=True, rewatch_kinds=["drone"])
        self.assertEqual([c["content"][0]["file_id"] for c in client.named(prompts.SCHEMA_NAME)], ["file-3"])
        self.assertEqual(result["results"], [])

    def test_budget_stop_keeps_the_index_answer(self) -> None:
        # plan and judge are tiny; the reel call reserves about $0.0022, which a $0.002 cap refuses
        client = FakeClient(self.FISH_PLAN, ["releases the fish into the surf"], self.FISH_HITS)
        result = self.run_ask("fish being released", client, cap=0.002)
        self.assertTrue(result["stopped_for_budget"])
        self.assertEqual([(r["source"], r["verified"]) for r in result["results"]], [("index", None)])
        self.assertEqual(client.named(prompts.SCHEMA_NAME), [])
        self.assertEqual([r["ref"] for r in self.ledger()], ["plan", "judge"])

    def test_format_answer(self) -> None:
        client = FakeClient(self.FISH_PLAN, ["releases the fish into the surf", "holds the fish up"], self.FISH_HITS)
        text = ask.format_answer(self.run_ask("fish being released", client))
        lines = text.splitlines()
        self.assertIn('"fish being released"', lines[0])
        self.assertIn("3 calls", lines[0])
        self.assertIn("[seen]", lines[1])
        self.assertIn("trip/beach.mp4 @ 00:59", lines[1])
        self.assertIn("Man releases the fish into the surf", lines[1])
        self.assertTrue(any("[unconfirmed]" in line and "@ 00:48" in line for line in lines))
        self.assertIn("dailies cut --answer", lines[-1])

    def test_cli_needs_a_key(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "MODEL_API_KEY"}
        proc = subprocess.run([sys.executable, "-m", "dailies", "ask", "anything", "--work", self.work],
                              cwd=helpers.REPO, capture_output=True, text=True, env=env)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("MODEL_API_KEY", proc.stderr)
        self.assertEqual(self.ledger(), [])


if __name__ == "__main__":
    unittest.main()
