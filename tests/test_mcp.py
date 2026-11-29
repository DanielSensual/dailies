"""Acceptance tests for `dailies mcp` (brief B16). No network: a fake client stands in for Muse Ember."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import helpers  # noqa: E402
from dailies import db, mcp, prompts, watch  # noqa: E402
from dailies.governor import Governor  # noqa: E402

USAGE = {"input_tokens": 2_000, "output_tokens": 100, "input_tokens_details": {"cached_tokens": 0},
         "output_tokens_details": {"reasoning_tokens": 20}}
CALL_COST = (2_000 * 0.10 + 100 * 0.50) / 1e6


def log_entry(n: int, summary: str, *, moments=(), quotes=(), kind="broll") -> dict:
    return {"n": n, "kind": kind, "summary": summary, "setting": "", "people": "", "speech": "none",
            "language": "", "quality": [], "moments": [{"tc": tc, "text": t} for tc, t in moments],
            "quotes": [{"tc": tc, "text": t} for tc, t in quotes], "sounds": [], "text": [], "tags": []}


class FakeClient:
    """Plan -> one keyword group from the question; judge -> picks the first two candidates; verify -> no hits."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.lock = threading.Lock()

    @staticmethod
    def reply(payload: dict) -> dict:
        return {"text": json.dumps(payload), "json": payload, "usage": USAGE, "id": "resp", "status": "completed",
                "latency": 0.1, "headers": {}}

    def respond(self, content, **kw) -> dict:
        name = kw.get("schema_name")
        with self.lock:
            self.calls.append(name)
        if name == prompts.PLAN_NAME:
            word = "dance" if "danc" in content[0]["text"].split("looking for:", 1)[1] else "sunset"
            return self.reply({"groups": [[word]], "kinds": [], "want": "any"})
        if name == prompts.JUDGE_NAME:
            return self.reply({"picks": [{"id": 1, "why": "best"}, {"id": 2, "why": "also good"}]})
        raise AssertionError("unexpected first-watch call")

    def respond_messages(self, messages, **kw) -> dict:
        with self.lock:
            self.calls.append("verify")
        return self.reply({"clips": [], "hits": []})


class McpTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = helpers.tmpdir("mcp")
        self.root = os.path.join(self.tmp, "footage")
        self.work = os.path.join(self.tmp, "work")
        self.conn = db.connect(self.work)
        c = self.conn
        self.spin_path = helpers.make_clip(os.path.join(self.root, "dance", "spin.mp4"), seconds=6, size="360x640")
        self.dip_path = helpers.make_clip(os.path.join(self.root, "dance", "dip.mp4"), seconds=6, size="360x640")
        self.sky_path = helpers.make_clip(os.path.join(self.root, "sky", "sunset.mp4"), seconds=6, size="640x360")
        self.spin = helpers.add_clip_row(c, self.spin_path, self.root)
        self.dip = helpers.add_clip_row(c, self.dip_path, self.root)
        self.sky = helpers.add_clip_row(c, self.sky_path, self.root)
        self.private = helpers.add_fake_clip(c, self.root, "client/private.mp4", 6.0)
        c.execute("UPDATE clips SET skip_reason='excluded' WHERE id=?", (self.private,))
        c.execute("INSERT INTO reels (id, orientation, group_dir, duration, n_items, path) VALUES (1,'portrait',?,12,2,'/x/1.mp4')",
                  (self.root,))
        c.execute("INSERT INTO reels (id, orientation, group_dir, duration, n_items, path) VALUES (2,'landscape',?,6,1,'/x/2.mp4')",
                  (self.root,))
        for row in ((1, 0, self.spin, 0.0, 6.0, 0.0, 6.0), (1, 1, self.dip, 6.0, 12.0, 0.0, 6.0),
                    (2, 0, self.sky, 0.0, 6.0, 0.0, 6.0)):
            c.execute("INSERT INTO reel_items (reel_id, seq, clip_id, reel_start, reel_end, src_start, src_end)"
                      " VALUES (?,?,?,?,?,?,?)", row)
        for reel_id in (1, 2):
            c.execute("INSERT INTO watches (reel_id, status, prompt_version, watched_at) VALUES (?,'ok',?,?)",
                      (reel_id, prompts.PROMPT_VERSION, db.now()))
            c.execute("INSERT INTO uploads (reel_id, file_id, bytes, uploaded_at) VALUES (?,?,1,?)",
                      (reel_id, "file-%d" % reel_id, db.now()))
        c.commit()
        watch.store_log(c, 1, {"clips": [
            log_entry(1, "A couple dances bachata on a rooftop.", kind="performance",
                      moments=[("00:02", "The dancers spin under the lights")]),
            log_entry(2, "The couple finishes the dance with a dip.", kind="performance",
                      moments=[("00:09", "He dips her and they laugh")], quotes=[("00:10", "that was the one")]),
        ], "hits": []})
        watch.store_log(c, 2, {"clips": [log_entry(1, "A sunset over the lake, filmed from a drone.", kind="drone")],
                               "hits": []})
        self.client = FakeClient()
        self.server = mcp.McpServer(self.work, client=self.client, allowance_usd=0.05)

    def tearDown(self) -> None:
        self.server.close()
        self.conn.close()
        helpers.rmtree(self.tmp)

    def call(self, method: str, params: dict | None = None, msg_id: int = 1) -> dict:
        msg = {"jsonrpc": "2.0", "id": msg_id, "method": method}
        if params is not None:
            msg["params"] = params
        return self.server.handle(msg)

    def tool(self, name: str, arguments: dict) -> dict:
        resp = self.call("tools/call", {"name": name, "arguments": arguments})
        self.assertNotIn("error", resp, resp)
        return resp["result"]

    # --- protocol ---------------------------------------------------------------------------

    def test_initialize_and_list_tools(self) -> None:
        resp = self.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                        "clientInfo": {"name": "test", "version": "1"}})
        self.assertEqual((resp["jsonrpc"], resp["id"]), ("2.0", 1))
        result = resp["result"]
        self.assertEqual(result["protocolVersion"], "2025-06-18")
        self.assertEqual(result["serverInfo"]["name"], "dailies")
        self.assertIn("tools", result["capabilities"])
        self.assertTrue(result["instructions"])
        older = self.call("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}})
        self.assertEqual(older["result"]["protocolVersion"], "2024-11-05")
        unknown = self.call("initialize", {"protocolVersion": "1999-01-01", "capabilities": {}})
        self.assertEqual(unknown["result"]["protocolVersion"], "2025-06-18")
        self.assertIsNone(self.server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertEqual(self.call("ping")["result"], {})

        tools = {t["name"]: t for t in self.call("tools/list")["result"]["tools"]}
        self.assertEqual(sorted(tools), ["clip_details", "cut_reel", "find_footage", "footage_stats"])
        for t in tools.values():
            self.assertTrue(t["description"])
            self.assertEqual(t["inputSchema"]["type"], "object")
        self.assertEqual(tools["find_footage"]["inputSchema"]["required"], ["question"])
        self.assertEqual(tools["clip_details"]["inputSchema"]["required"], ["clip_id"])

    def test_protocol_errors(self) -> None:
        self.assertEqual(self.call("no/such/method")["error"]["code"], -32601)
        self.assertEqual(self.call("tools/call", {"name": "nope", "arguments": {}})["error"]["code"], -32602)
        self.assertIsNone(self.server.handle({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {}}))

    # --- tools ------------------------------------------------------------------------------

    def test_footage_stats_is_free(self) -> None:
        result = self.tool("footage_stats", {})
        s = result["structuredContent"]
        self.assertEqual((s["clips_in_scope"], s["clips_logged"], s["reels_logged"], s["moments"], s["quotes"]),
                         (3, 3, 2, 2, 1))
        self.assertAlmostEqual(s["hours_in_scope"], 18.0 / 3600, places=5)
        self.assertEqual((s["budget_usd"], s["session_allowance_usd"]), (10.0, 0.05))
        self.assertAlmostEqual(s["session_spent_usd"], 0.0)
        self.assertFalse(result["isError"])
        self.assertEqual(result["content"][0]["type"], "text")
        self.assertEqual(self.client.calls, [])

    def test_find_footage(self) -> None:
        result = self.tool("find_footage", {"question": "people dancing", "max_results": 5})
        self.assertFalse(result["isError"])
        s = result["structuredContent"]
        self.assertIsInstance(s["answer_id"], int)
        self.assertEqual(s["question"], "people dancing")
        self.assertTrue(s["results"])
        first = s["results"][0]
        self.assertEqual(set(first), {"rank", "clip_id", "file", "at", "clock", "kind", "text", "verified",
                                      "duration", "portrait"})
        self.assertIn(first["clip_id"], (self.spin, self.dip))
        self.assertTrue(first["portrait"])
        self.assertIn(first["file"], ("dance/spin.mp4", "dance/dip.mp4"))
        self.assertEqual(self.client.calls[:2], [prompts.PLAN_NAME, prompts.JUDGE_NAME])
        self.assertIn("verify", self.client.calls)
        self.assertAlmostEqual(s["cost_usd"], 3 * CALL_COST)
        self.assertIn("answer_id", result["content"][0]["text"])
        stats = self.tool("footage_stats", {})["structuredContent"]
        self.assertAlmostEqual(stats["session_spent_usd"], 3 * CALL_COST)

    def test_find_footage_without_verification(self) -> None:
        s = self.tool("find_footage", {"question": "people dancing", "verify": False})["structuredContent"]
        self.assertNotIn("verify", self.client.calls)
        self.assertTrue(all(r["verified"] is None for r in s["results"]))

    def test_clip_details(self) -> None:
        result = self.tool("clip_details", {"clip_id": self.dip})
        s = result["structuredContent"]
        self.assertEqual((s["clip_id"], s["file"], s["portrait"]), (self.dip, "dance/dip.mp4", True))
        self.assertEqual(s["parts"][0]["summary"], "The couple finishes the dance with a dip.")
        self.assertEqual([(m["kind"], m["at"], m["clock"], m["text"]) for m in s["moments"]],
                         [("moment", 3.0, "00:03", "He dips her and they laugh"), ("quote", 4.0, "00:04", "that was the one")])
        missing = self.tool("clip_details", {"clip_id": self.private})
        self.assertTrue(missing["isError"])
        self.assertTrue(self.tool("clip_details", {"clip_id": 99999})["isError"])

    def test_cut_a_whole_answer(self) -> None:
        found = self.tool("find_footage", {"question": "people dancing", "verify": False})["structuredContent"]
        result = self.tool("cut_reel", {"answer_id": found["answer_id"], "pre": 1.0, "post": 2.0})
        self.assertFalse(result["isError"], result)
        s = result["structuredContent"]
        self.assertEqual(s["answer_id"], found["answer_id"])
        self.assertTrue(os.path.isfile(s["out"]))
        self.assertEqual(s["size"], "1080x1920")   # both dance clips are portrait
        self.assertGreaterEqual(s["segments"], 1)
        self.assertEqual(helpers.video_stream(s["out"])["height"], 1920)

    def test_cut_an_ordered_selection_across_answers(self) -> None:
        dance = self.tool("find_footage", {"question": "people dancing", "verify": False})["structuredContent"]
        sky = self.tool("find_footage", {"question": "a sunset", "verify": False})["structuredContent"]
        picks = [{"answer_id": sky["answer_id"], "rank": 1}, {"answer_id": dance["answer_id"], "rank": 1}]
        result = self.tool("cut_reel", {"picks": picks, "title": "sunset then dance", "size": "640x360",
                                        "label": True, "pre": 1.0, "post": 1.0})
        self.assertFalse(result["isError"], result)
        s = result["structuredContent"]
        self.assertNotIn(s["answer_id"], (dance["answer_id"], sky["answer_id"]))
        row = self.conn.execute("SELECT question, mode, result FROM answers WHERE id=?", (s["answer_id"],)).fetchone()
        self.assertEqual((row["question"], row["mode"]), ("sunset then dance", "agent"))
        stored = json.loads(row["result"])["results"]
        self.assertEqual([r["rank"] for r in stored], [1, 2])
        self.assertEqual([r["clip_id"] for r in stored], [sky["results"][0]["clip_id"], dance["results"][0]["clip_id"]])
        with open(s["out"][:-4] + ".json") as f:
            sidecar = json.load(f)
        self.assertEqual([seg["clip_id"] for seg in sidecar["segments"]],
                         [sky["results"][0]["clip_id"], dance["results"][0]["clip_id"]])
        self.assertEqual((sidecar["size"], sidecar["label"]), ("640x360", True))

    def test_cut_reel_rejects_bad_requests(self) -> None:
        self.assertTrue(self.tool("cut_reel", {})["isError"])
        self.assertTrue(self.tool("cut_reel", {"answer_id": 999})["isError"])
        found = self.tool("find_footage", {"question": "people dancing", "verify": False})["structuredContent"]
        self.assertTrue(self.tool("cut_reel", {"picks": [{"answer_id": found["answer_id"], "rank": 99}]})["isError"])
        both = {"answer_id": found["answer_id"], "picks": [{"answer_id": found["answer_id"], "rank": 1}]}
        self.assertTrue(self.tool("cut_reel", both)["isError"])

    def test_the_session_allowance_is_a_hard_limit(self) -> None:
        g = Governor(self.work, cap_usd=9.0)
        spent = g.spent()
        g.close()
        tight = mcp.McpServer(self.work, client=self.client, allowance_usd=0.0)
        try:
            result = tight.handle({"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                                   "params": {"name": "find_footage", "arguments": {"question": "people dancing"}}})["result"]
            s = result["structuredContent"]
            self.assertTrue(s["stopped_for_budget"])
            self.assertAlmostEqual(s["cost_usd"], 0.0)
            self.assertIn("budget", result["content"][0]["text"].lower())
        finally:
            tight.close()
        g = Governor(self.work, cap_usd=9.0)
        self.assertAlmostEqual(g.spent(), spent)
        g.close()
        self.assertEqual(self.client.calls, [])

    def test_stdio_transport(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "MODEL_API_KEY"}
        lines = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "footage_stats", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
             "params": {"name": "find_footage", "arguments": {"question": "dancing"}}},
        ]
        stdin = "\n".join(json.dumps(m) for m in lines) + "\nthis is not json\n"
        proc = subprocess.run([sys.executable, "-m", "dailies", "mcp", "--work", self.work], cwd=helpers.REPO,
                              input=stdin, capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual([m.get("id") for m in out], [1, 2, 3, 4, None])
        self.assertEqual(out[0]["result"]["serverInfo"]["name"], "dailies")
        self.assertEqual(len(out[1]["result"]["tools"]), 4)
        self.assertEqual(out[2]["result"]["structuredContent"]["clips_in_scope"], 3)
        self.assertTrue(out[3]["result"]["isError"])                       # no key: the paid tool refuses
        self.assertIn("MODEL_API_KEY", out[3]["result"]["content"][0]["text"])
        self.assertEqual(out[4]["error"]["code"], -32700)                  # the junk line


if __name__ == "__main__":
    unittest.main()
