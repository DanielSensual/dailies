"""Acceptance tests for `dailies serve` (brief B15). No network: a fake client stands in for Muse Ember."""

from __future__ import annotations

import http.client
import json
import os
import re
import subprocess
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import helpers  # noqa: E402
from dailies import accuracy, db, prompts, serve, watch  # noqa: E402
from dailies.governor import Governor  # noqa: E402

USAGE = {"input_tokens": 12_000, "output_tokens": 300, "input_tokens_details": {"cached_tokens": 0},
         "output_tokens_details": {"reasoning_tokens": 50}}


def log_entry(n: int, summary: str, *, moments=(), quotes=(), kind="broll") -> dict:
    return {"n": n, "kind": kind, "summary": summary, "setting": "beach", "people": "", "speech": "none",
            "language": "", "quality": [], "moments": [{"tc": tc, "text": t} for tc, t in moments],
            "quotes": [{"tc": tc, "text": t} for tc, t in quotes], "sounds": [], "text": [], "tags": ["fish"]}


class FakeClient:
    """Plays Muse Ember for watch (first read), ask (plan, judge, verify) and uploads. Thread-safe."""

    def __init__(self, delay: float = 0.0) -> None:
        self.delay = delay
        self.calls: list[str] = []
        self.uploads: list[str] = []
        self.lock = threading.Lock()

    def upload(self, path: str) -> str:
        with self.lock:
            self.uploads.append(path)
            return "file-up-%d" % len(self.uploads)

    @staticmethod
    def reply(payload: dict) -> dict:
        return {"text": json.dumps(payload), "json": payload, "usage": USAGE, "id": "resp", "status": "completed",
                "latency": 0.1, "headers": {}}

    def respond(self, content, **kw) -> dict:
        name = kw.get("schema_name")
        with self.lock:
            self.calls.append(name)
        if self.delay:
            time.sleep(self.delay)
        if name == prompts.PLAN_NAME:
            return self.reply({"groups": [["fish"]], "kinds": [], "want": "any"})
        if name == prompts.JUDGE_NAME:
            return self.reply({"picks": [{"id": 1, "why": "the fish"}]})
        count = int(re.search(r"(\d+) clip\(s\)", content[-1]["text"]).group(1))
        return self.reply({"clips": [log_entry(i + 1, "A wave rolls in.") for i in range(count)], "hits": []})

    def respond_messages(self, messages, **kw) -> dict:
        with self.lock:
            self.calls.append("followup")
        return self.reply({"clips": [], "hits": [{"n": 1, "tc": "00:02", "text": "the fish swims away"}]})


class ServeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = helpers.tmpdir("serve")
        self.root = os.path.join(self.tmp, "footage")
        self.work = os.path.join(self.tmp, "work")
        self.web = os.path.join(self.tmp, "web")
        os.makedirs(self.web)
        with open(os.path.join(self.web, "index.html"), "w") as f:
            f.write("<!doctype html><title>Dailies test page</title>")
        with open(os.path.join(self.web, "app.js"), "w") as f:
            f.write("console.log('dailies');")
        with open(os.path.join(self.work + "-secret.txt"), "w") as f:
            f.write("must never be served")
        self.conn = db.connect(self.work)
        c = self.conn
        # real source files, so previews and cuts can be rendered
        self.fish_path = helpers.make_clip(os.path.join(self.root, "beach", "fish.mp4"), seconds=6, size="640x360")
        self.wave_path = helpers.make_clip(os.path.join(self.root, "beach", "wave.mp4"), seconds=4, size="640x360")
        self.tall_path = helpers.make_clip(os.path.join(self.root, "phone", "tall.mp4"), seconds=4, size="360x640")
        self.client_path = helpers.make_clip(os.path.join(self.root, "client", "x.mp4"), seconds=3, size="640x360")
        self.fish = helpers.add_clip_row(c, self.fish_path, self.root)
        self.wave = helpers.add_clip_row(c, self.wave_path, self.root)
        self.tall = helpers.add_clip_row(c, self.tall_path, self.root)
        self.excluded = helpers.add_clip_row(c, self.client_path, self.root)
        c.execute("UPDATE clips SET skip_reason='excluded' WHERE id=?", (self.excluded,))
        c.commit()
        for clip_id, seconds, portrait in ((self.fish, 6.0, False), (self.wave, 4.0, False), (self.tall, 4.0, True),
                                           (self.excluded, 3.0, False)):
            proxy = helpers.make_mezz(os.path.join(self.work, "mezz", "%06d.mp4" % clip_id), seconds, portrait=portrait)
            helpers.add_mezz_row(c, clip_id, proxy)
        # reel 1: watched; reel 2: waiting
        self.reel1 = helpers.make_mezz(os.path.join(self.work, "reels", "00001.mp4"), 10.0)
        self.reel2 = helpers.make_mezz(os.path.join(self.work, "reels", "00002.mp4"), 4.0, portrait=True)
        c.execute("INSERT INTO reels (id, orientation, group_dir, duration, n_items, path, size) VALUES (1,'landscape',?,10,2,?,?)",
                  (self.root, self.reel1, os.path.getsize(self.reel1)))
        c.execute("INSERT INTO reels (id, orientation, group_dir, duration, n_items, path, size) VALUES (2,'portrait',?,4,1,?,?)",
                  (self.root, self.reel2, os.path.getsize(self.reel2)))
        for row in ((1, 0, self.fish, 0.0, 6.0, 0.0, 6.0), (1, 1, self.wave, 6.0, 10.0, 0.0, 4.0),
                    (2, 0, self.tall, 0.0, 4.0, 0.0, 4.0)):
            c.execute("INSERT INTO reel_items (reel_id, seq, clip_id, reel_start, reel_end, src_start, src_end)"
                      " VALUES (?,?,?,?,?,?,?)", row)
        c.execute("INSERT INTO watches (reel_id, status, prompt_version, watched_at) VALUES (1,'ok',?,?)",
                  (prompts.PROMPT_VERSION, db.now()))
        c.execute("INSERT INTO uploads (reel_id, file_id, bytes, uploaded_at) VALUES (1,'file-1',100,?)", (db.now(),))
        c.commit()
        watch.store_log(c, 1, {"clips": [
            log_entry(1, "A man releases a fish into the sea.", moments=[("00:02", "Man releases the fish")]),
            log_entry(2, "A wave breaks on the sand.", quotes=[("00:07", "look at that wave")]),
        ], "hits": []})
        g = Governor(self.work, cap_usd=9.0)
        g.record("build", "ext:test", input_tokens=500_000, cached_tokens=0, output_tokens=0, note="earlier spend")  # $0.05
        g.close()

        self.client = FakeClient()
        self.server = serve.make_server(self.work, port=0, client=self.client, web_dir=self.web)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.conn.close()
        helpers.rmtree(self.tmp)

    # --- helpers ----------------------------------------------------------------------------

    def request(self, method: str, path: str, body: bytes | None = None, headers: dict | None = None,
                port: int | None = None) -> tuple[int, dict, bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", port or self.port, timeout=120)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, {k.lower(): v for k, v in resp.getheaders()}, data
        finally:
            conn.close()

    def get(self, path: str, headers: dict | None = None, port: int | None = None):
        return self.request("GET", path, headers=headers, port=port)

    def get_json(self, path: str, port: int | None = None):
        status, headers, data = self.get(path, port=port)
        self.assertIn("application/json", headers.get("content-type", ""))
        return status, json.loads(data)

    def post(self, path: str, payload: dict, headers: dict | None = None, port: int | None = None):
        h = {"Content-Type": "application/json", "X-Dailies": "1"}
        h.update(headers or {})
        status, _, data = self.request("POST", path, json.dumps(payload).encode(), h, port=port)
        return status, json.loads(data) if data else None

    def wait_idle(self, timeout: float = 60.0) -> dict:
        end = time.time() + timeout
        while time.time() < end:
            _, state = self.get_json("/api/state")
            if not state["watch"]["running"]:
                return state
            time.sleep(0.1)
        self.fail("watch did not finish")

    # --- page and safety --------------------------------------------------------------------

    def test_page_and_static_files(self) -> None:
        status, headers, body = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["content-type"])
        self.assertEqual(body, b"<!doctype html><title>Dailies test page</title>")
        status, headers, body = self.get("/web/app.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", headers["content-type"])
        for bad in ("/web/../catalog.sqlite", "/web/%2e%2e/catalog.sqlite", "/web/..%2fcatalog.sqlite",
                    "/web/missing.css", "/web/.hidden", "/../work-secret.txt", "/nope"):
            self.assertEqual(self.get(bad)[0], 404, bad)

    def test_host_header_guards_against_dns_rebinding(self) -> None:
        self.assertEqual(self.get("/", headers={"Host": "evil.example:%d" % self.port})[0], 403)
        self.assertEqual(self.get("/", headers={"Host": "localhost:%d" % self.port})[0], 200)
        self.assertEqual(self.get("/", headers={"Host": "127.0.0.1:%d" % self.port})[0], 200)

    def test_posts_need_the_page_header_and_a_local_origin(self) -> None:
        status, _, _ = self.request("POST", "/api/ask", json.dumps({"question": "fish"}).encode(),
                                    {"Content-Type": "application/json"})
        self.assertEqual(status, 403)
        status, _ = self.post("/api/ask", {"question": "fish"}, headers={"Origin": "https://evil.example"})
        self.assertEqual(status, 403)
        self.assertEqual(self.client.calls, [])

    # --- state ------------------------------------------------------------------------------

    def test_state_after_scope_narrowed(self) -> None:
        # the owner narrows the scope after the watch: the wave clip in watched reel 1 drops out
        self.conn.execute("UPDATE clips SET skip_reason='excluded' WHERE id=?", (self.wave,))
        self.conn.commit()
        g = Governor(self.work, cap_usd=9.0)
        g.record("watch", "reel:1", input_tokens=100_000, cached_tokens=0, output_tokens=0)  # $0.01
        g.record("watch", "reel:7", input_tokens=200_000, cached_tokens=0, output_tokens=0)  # $0.02, not shown
        g.close()
        _, state = self.get_json("/api/state")
        t, s = state["totals"], state["spend"]
        self.assertEqual((t["clips"], t["reels"], t["reels_watched"]), (2, 2, 1))
        self.assertAlmostEqual(t["hours_watched"], 6.0 / 3600, places=4)   # the fish clip only
        self.assertAlmostEqual(s["watch_usd"], 0.01)                        # spend on reels still shown
        self.assertAlmostEqual(s["spent_usd"], 0.08)                        # the meter keeps every cent

    def test_state(self) -> None:
        status, state = self.get_json("/api/state")
        self.assertEqual(status, 200)
        t = state["totals"]
        self.assertEqual((t["clips"], t["reels"], t["reels_watched"], t["clips_logged"], t["moments"], t["lines"]),
                         (3, 2, 1, 2, 1, 1))
        self.assertAlmostEqual(t["hours"], 14.0 / 3600, places=4)
        self.assertAlmostEqual(t["hours_watched"], 10.0 / 3600, places=4)
        s = state["spend"]
        self.assertAlmostEqual(s["spent_usd"], 0.05)
        self.assertAlmostEqual(s["remaining_usd"], 8.95)
        self.assertEqual((s["cap_usd"], s["budget_usd"], s["calls"]), (9.0, 10.0, 1))
        self.assertAlmostEqual(s["watch_usd"], 0.0)
        self.assertEqual(state["reels"], {"1": "ok"})
        self.assertFalse(state["watch"]["running"])
        self.assertEqual([(r["reel_id"], r["seq"], r["clip_id"]) for r in state["recent"]],
                         [(1, 0, self.fish), (1, 1, self.wave)])
        self.assertEqual(state["recent"][0]["summary"], "A man releases a fish into the sea.")
        # a reel whose call is in flight shows as "watching"
        g = Governor(self.work, cap_usd=9.0)
        rid = g.reserve("watch", "reel:2", est_input_tokens=1000, max_output_tokens=100)
        _, state = self.get_json("/api/state")
        self.assertEqual(state["reels"], {"1": "ok", "2": "watching"})
        self.assertGreater(state["spend"]["reserved_usd"], 0)
        g.settle(rid, None, status="failed", error="test")
        g.close()

    def test_wall(self) -> None:
        status, wall = self.get_json("/api/wall")
        self.assertEqual(status, 200)
        self.assertEqual(wall["items"], [[1, 0, self.fish, 0, 0.0, 6.0], [1, 1, self.wave, 0, 0.0, 4.0],
                                         [2, 0, self.tall, 1, 0.0, 4.0]])
        # an excluded clip never shows, even if it still sits in a watched reel
        self.conn.execute("INSERT INTO reel_items (reel_id, seq, clip_id, reel_start, reel_end, src_start, src_end)"
                          " VALUES (2, 1, ?, 4.0, 7.0, 0.0, 3.0)", (self.excluded,))
        self.conn.commit()
        self.assertEqual(len(self.get_json("/api/wall")[1]["items"]), 3)

    def test_clip(self) -> None:
        status, clip = self.get_json("/api/clip/%d" % self.fish)
        self.assertEqual(status, 200)
        self.assertEqual((clip["clip_id"], clip["relpath"]), (self.fish, "beach/fish.mp4"))
        self.assertEqual([m["text"] for m in clip["moments"]], ["Man releases the fish"])
        self.assertEqual(clip["parts"][0]["summary"], "A man releases a fish into the sea.")
        self.assertEqual(self.get("/api/clip/%d" % self.excluded)[0], 404)
        self.assertEqual(self.get("/api/clip/99999")[0], 404)

    # --- pictures and video -----------------------------------------------------------------

    def test_frames_are_rendered_once_and_cached(self) -> None:
        status, headers, body = self.get("/frame/%d.jpg?t=3" % self.fish)
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "image/jpeg")
        self.assertTrue(body.startswith(b"\xff\xd8"))
        cached = os.path.join(self.work, "thumbs", "%06d-%06d-%d.jpg" % (self.fish, 30, 320))
        self.assertTrue(os.path.isfile(cached))
        self.assertEqual(int(helpers.video_stream(cached)["width"]), 320)
        before = os.path.getmtime(cached)
        self.assertEqual(self.get("/frame/%d.jpg?t=3" % self.fish)[2], body)
        self.assertEqual(os.path.getmtime(cached), before)
        status, _, small = self.get("/frame/%d.jpg?t=1&w=160" % self.tall)
        self.assertEqual(status, 200)
        self.assertTrue(small.startswith(b"\xff\xd8"))
        self.assertEqual(self.get("/frame/%d.jpg?t=1" % self.excluded)[0], 404)
        self.assertEqual(self.get("/frame/99999.jpg?t=1")[0], 404)

    def test_video_is_served_with_ranges(self) -> None:
        mezz = self.conn.execute("SELECT path FROM mezz WHERE clip_id=?", (self.fish,)).fetchone()[0]
        with open(mezz, "rb") as f:
            data = f.read()
        size = len(data)
        status, headers, body = self.get("/media/mezz/%d" % self.fish)
        self.assertEqual((status, body), (200, data))
        self.assertEqual(headers["accept-ranges"], "bytes")
        self.assertEqual(headers["content-type"], "video/mp4")
        self.assertEqual(int(headers["content-length"]), size)
        status, headers, body = self.get("/media/mezz/%d" % self.fish, headers={"Range": "bytes=0-99"})
        self.assertEqual((status, body), (206, data[:100]))
        self.assertEqual(headers["content-range"], "bytes 0-99/%d" % size)
        self.assertEqual(int(headers["content-length"]), 100)
        status, _, body = self.get("/media/mezz/%d" % self.fish, headers={"Range": "bytes=100-"})
        self.assertEqual((status, body), (206, data[100:]))
        status, _, body = self.get("/media/mezz/%d" % self.fish, headers={"Range": "bytes=-50"})
        self.assertEqual((status, body), (206, data[-50:]))
        status, headers, _ = self.get("/media/mezz/%d" % self.fish, headers={"Range": "bytes=%d-%d" % (size, size + 10)})
        self.assertEqual(status, 416)
        self.assertEqual(headers["content-range"], "bytes */%d" % size)

        with open(self.fish_path, "rb") as f:
            self.assertEqual(self.get("/media/source/%d" % self.fish)[2], f.read())
        status, headers, _ = self.get("/media/reel/1", headers={"Range": "bytes=0-9"})
        self.assertEqual((status, headers["content-type"]), (206, "video/mp4"))
        for path in ("/media/source/%d" % self.excluded, "/media/mezz/%d" % self.excluded, "/media/source/abc",
                     "/media/reel/99", "/media/cut/99"):
            self.assertEqual(self.get(path)[0], 404, path)

    def test_preview_is_a_short_smooth_copy_of_the_source(self) -> None:
        status, headers, body = self.get("/media/preview/%d?t=3&d=2" % self.fish)
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "video/mp4")
        out = os.path.join(self.tmp, "preview.mp4")
        with open(out, "wb") as f:
            f.write(body)
        self.assertAlmostEqual(helpers.duration(out), 2.0, delta=0.3)
        v = helpers.video_stream(out)
        self.assertEqual((int(v["height"]), v["codec_name"]), (720, "h264"))
        self.assertTrue(os.listdir(os.path.join(self.work, "previews")))
        status, _, body = self.get("/media/preview/%d?t=1&d=2" % self.tall)
        self.assertEqual(status, 200)
        with open(out, "wb") as f:
            f.write(body)
        self.assertEqual(int(helpers.video_stream(out)["width"]), 720)   # portrait keeps its shape
        status, _, _ = self.get("/media/preview/%d?t=3&d=2" % self.fish, headers={"Range": "bytes=0-9"})
        self.assertEqual(status, 206)
        self.assertEqual(self.get("/media/preview/%d?t=1" % self.excluded)[0], 404)

    # --- actions ----------------------------------------------------------------------------

    def test_ask_then_cut(self) -> None:
        status, result = self.post("/api/ask", {"question": "the fish being released"})
        self.assertEqual(status, 200, result)
        self.assertIsInstance(result["answer_id"], int)
        self.assertTrue(result["results"])
        self.assertEqual(result["results"][0]["clip_id"], self.fish)
        self.assertIn("ask #%d" % result["answer_id"], result["text"])
        self.assertEqual(self.client.calls, [prompts.PLAN_NAME, prompts.JUDGE_NAME, "followup"])
        status, answers = self.get_json("/api/answers")
        self.assertEqual([a["id"] for a in answers["answers"]], [result["answer_id"]])
        self.assertEqual(answers["answers"][0]["question"], "the fish being released")
        status, stored = self.get_json("/api/answers/%d" % result["answer_id"])
        self.assertEqual(stored["results"], result["results"])
        self.assertEqual(self.post("/api/ask", {"question": "  "})[0], 400)

        status, made = self.post("/api/cut", {"answer_id": result["answer_id"], "size": "640x360", "label": True})
        self.assertEqual(status, 200, made)
        self.assertEqual(made["url"], "/media/cut/%d" % result["answer_id"])
        self.assertGreaterEqual(made["segments"], 1)
        status, headers, body = self.get(made["url"])
        self.assertEqual((status, headers["content-type"]), (200, "video/mp4"))
        self.assertGreater(len(body), 1000)
        self.assertEqual(self.post("/api/cut", {"answer_id": 999})[0], 404)

    def test_watch_runs_in_the_background_with_the_shared_governor(self) -> None:
        status, body = self.post("/api/watch/start", {"jobs": 1})
        self.assertEqual((status, body["started"]), (202, True))
        state = self.wait_idle()
        self.assertEqual(state["reels"], {"1": "ok", "2": "ok"})
        self.assertEqual(state["watch"]["result"]["watched"], 1)
        self.assertIsNone(state["watch"]["error"])
        self.assertTrue(state["watch"]["started_at"] and state["watch"]["finished_at"])
        self.assertEqual(self.client.uploads, [self.reel2])
        self.assertAlmostEqual(state["spend"]["watch_usd"], 0.00135)   # 12,000 in + 300 out
        self.assertAlmostEqual(state["spend"]["spent_usd"], 0.05135)

    def test_watch_can_be_stopped_and_only_runs_once_at_a_time(self) -> None:
        c = self.conn
        for reel_id in (3, 4, 5):
            c.execute("INSERT INTO reels (id, orientation, group_dir, duration, n_items, path) VALUES (?,'landscape',?,4,1,?)",
                      (reel_id, self.root, self.reel1))
            c.execute("INSERT INTO reel_items (reel_id, seq, clip_id, reel_start, reel_end, src_start, src_end)"
                      " VALUES (?,0,?,0,4,0,4)", (reel_id, self.wave))
        c.commit()
        self.client.delay = 0.5
        self.assertEqual(self.post("/api/watch/start", {"jobs": 1})[0], 202)
        self.assertEqual(self.post("/api/watch/start", {"jobs": 1})[0], 409)
        status, body = self.post("/api/watch/stop", {})
        self.assertEqual((status, body["stopping"]), (200, True))
        state = self.wait_idle()
        self.assertTrue(state["watch"]["stop_requested"])
        self.assertTrue(state["watch"]["result"]["stopped_for_budget"])
        self.assertLess(sum(1 for r in ("2", "3", "4", "5") if state["reels"].get(r) == "ok"), 4)

    def test_receipt(self) -> None:
        status, receipt = self.get_json("/api/receipt")
        self.assertEqual(status, 200)
        self.assertIn("DAILIES", receipt["text"])
        self.assertAlmostEqual(receipt["data"]["total_usd"], 0.05)

    def test_labels(self) -> None:
        got = accuracy.sample(self.conn, 4, name="v1", seed=1)
        status, body = self.get_json("/api/labels?sample=v1")
        self.assertEqual(status, 200)
        self.assertEqual([x["id"] for x in body["labels"]], [g["id"] for g in got])
        status, marked = self.post("/api/labels/%d" % got[0]["id"], {"verdict": "right", "note": "yes"})
        self.assertEqual((status, marked["verdict"]), (200, "right"))
        self.assertEqual(self.post("/api/labels/%d" % got[0]["id"], {"verdict": "maybe"})[0], 400)
        self.assertEqual(self.post("/api/labels/99999", {"verdict": "right"})[0], 404)
        status, rep = self.get_json("/api/accuracy?sample=v1")
        self.assertEqual((status, rep["marked"]), (200, 1))

    def test_without_a_key_browsing_works_and_spending_is_refused(self) -> None:
        saved = os.environ.pop("MODEL_API_KEY", None)
        server = serve.make_server(self.work, port=0, web_dir=self.web)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_address[1]
        try:
            self.assertEqual(self.get_json("/api/state", port=port)[0], 200)
            status, body = self.post("/api/ask", {"question": "fish"}, port=port)
            self.assertEqual(status, 503)
            self.assertIn("MODEL_API_KEY", body["error"])
            self.assertEqual(self.post("/api/watch/start", {}, port=port)[0], 503)
        finally:
            server.shutdown()
            server.server_close()
            if saved is not None:
                os.environ["MODEL_API_KEY"] = saved

    def test_cli_help(self) -> None:
        proc = subprocess.run([sys.executable, "-m", "dailies", "serve", "--help"], cwd=helpers.REPO,
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("--port", proc.stdout)


if __name__ == "__main__":
    unittest.main()
