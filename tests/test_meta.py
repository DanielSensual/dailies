"""Acceptance tests for the Meta Model API client (brief B4). No network: a fake transport is injected."""

from __future__ import annotations

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import helpers  # noqa: E402
from dailies import meta  # noqa: E402
from dailies.meta import MetaClient, MetaError  # noqa: E402

BASE = "https://api.meta.ai/v1"
SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}
USAGE = {"input_tokens": 2365, "output_tokens": 186, "total_tokens": 2551,
         "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 128}}


def ok_response(text: str = '{"answer": "yes"}', status: str = "completed") -> bytes:
    return json.dumps({
        "id": "resp_abc", "object": "response", "status": status, "model": "muse-ember-1.0",
        "output": [
            {"type": "reasoning", "summary": []},
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]},
        ],
        "usage": USAGE,
    }).encode()


class FakeTransport:
    """Records every request and replays a scripted list of (status, headers, body) replies."""

    def __init__(self, replies: list) -> None:
        self.replies = list(replies)
        self.calls: list[dict] = []

    def __call__(self, method: str, url: str, headers: dict, body: bytes, timeout: float):
        self.calls.append({"method": method, "url": url, "headers": dict(headers), "body": body, "timeout": timeout})
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


class MetaClientTest(unittest.TestCase):
    def setUp(self) -> None:
        self.sleeps: list[float] = []

    def client(self, replies: list, **kw) -> tuple[MetaClient, FakeTransport]:
        transport = FakeTransport(replies)
        return MetaClient(api_key="k-test", transport=transport, sleep=self.sleeps.append, **kw), transport

    def test_respond_builds_the_request_and_parses_the_reply(self) -> None:
        client, transport = self.client([(200, {"x-ratelimit-remaining-tokens": "3990000"}, ok_response())])
        content = [{"type": "input_file", "file_id": "file-1"}, {"type": "input_text", "text": "Log this reel."}]
        result = client.respond(content, max_output_tokens=500, effort="low", schema=SCHEMA,
                                schema_name="reel_log", cache_key="dailies-reel-1")
        call = transport.calls[0]
        self.assertEqual((call["method"], call["url"]), ("POST", BASE + "/responses"))
        headers = {k.lower(): v for k, v in call["headers"].items()}
        self.assertEqual(headers["authorization"], "Bearer k-test")
        self.assertEqual(headers["content-type"], "application/json")
        body = json.loads(call["body"])
        self.assertEqual(body, {
            "model": "muse-ember-1.0",
            "input": [{"type": "message", "role": "user", "content": content}],
            "max_output_tokens": 500,
            "reasoning": {"effort": "low"},
            "store": False,
            "prompt_cache_key": "dailies-reel-1",
            "prompt_cache_retention": "24h",
            "text": {"format": {"type": "json_schema", "name": "reel_log", "schema": SCHEMA, "strict": True}},
        })
        self.assertEqual(result["text"], '{"answer": "yes"}')
        self.assertEqual(result["json"], {"answer": "yes"})
        self.assertEqual(result["usage"], USAGE)
        self.assertEqual((result["id"], result["status"]), ("resp_abc", "completed"))
        self.assertGreaterEqual(result["latency"], 0.0)
        self.assertEqual(result["headers"]["x-ratelimit-remaining-tokens"], "3990000")

    def test_respond_messages_sends_the_input_list_as_given(self) -> None:
        client, transport = self.client([(200, {}, ok_response())])
        messages = [
            {"type": "message", "role": "user", "content": [
                {"type": "input_file", "file_id": "file-1"}, {"type": "input_text", "text": "Log this reel."}]},
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "{}"}]},
            {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Now list the spoken lines."}]},
        ]
        result = client.respond_messages(messages, max_output_tokens=4000, schema=SCHEMA, schema_name="dailies",
                                         cache_key="dailies-r00001")
        call = transport.calls[0]
        self.assertEqual((call["method"], call["url"]), ("POST", BASE + "/responses"))
        self.assertEqual(json.loads(call["body"]), {
            "model": "muse-ember-1.0",
            "input": messages,
            "max_output_tokens": 4000,
            "reasoning": {"effort": "minimal"},
            "store": False,
            "prompt_cache_key": "dailies-r00001",
            "prompt_cache_retention": "24h",
            "text": {"format": {"type": "json_schema", "name": "dailies", "schema": SCHEMA, "strict": True}},
        })
        self.assertEqual((result["json"], result["status"], result["usage"]), ({"answer": "yes"}, "completed", USAGE))

    def test_respond_without_schema_or_cache_key(self) -> None:
        client, transport = self.client([(200, {}, ok_response("plain words"))])
        result = client.respond([{"type": "input_text", "text": "hi"}], max_output_tokens=64)
        body = json.loads(transport.calls[0]["body"])
        self.assertNotIn("text", body)
        self.assertNotIn("prompt_cache_key", body)
        self.assertNotIn("prompt_cache_retention", body)
        self.assertEqual(body["reasoning"], {"effort": "minimal"})
        self.assertEqual((result["text"], result["json"]), ("plain words", None))

    def test_invalid_json_with_schema_gives_json_none(self) -> None:
        client, _ = self.client([(200, {}, ok_response('{"answer": "cut off', status="incomplete"))])
        result = client.respond([{"type": "input_text", "text": "hi"}], max_output_tokens=64, schema=SCHEMA)
        self.assertEqual(result["status"], "incomplete")
        self.assertIsNone(result["json"])
        self.assertEqual(result["usage"], USAGE)

    def test_retries_rate_limits_and_server_errors(self) -> None:
        client, transport = self.client([
            (429, {"Retry-After": "2"}, b'{"error": "slow down"}'),
            (503, {}, b"busy"),
            OSError("connection reset"),
            (200, {}, ok_response()),
        ])
        result = client.respond([{"type": "input_text", "text": "hi"}], max_output_tokens=64)
        self.assertEqual(len(transport.calls), 4)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(self.sleeps), 3)
        self.assertGreaterEqual(self.sleeps[0], 2.0)  # honours Retry-After

    def test_gives_up_after_five_attempts(self) -> None:
        client, transport = self.client([(500, {}, b"boom")] * 5)
        with self.assertRaises(MetaError) as ctx:
            client.respond([{"type": "input_text", "text": "hi"}], max_output_tokens=64)
        self.assertEqual(len(transport.calls), 5)
        self.assertEqual(ctx.exception.status, 500)
        self.assertTrue(ctx.exception.retryable)

    def test_client_errors_are_not_retried(self) -> None:
        client, transport = self.client([(400, {}, b'{"error": {"message": "bad schema"}}')])
        with self.assertRaises(MetaError) as ctx:
            client.respond([{"type": "input_text", "text": "hi"}], max_output_tokens=64)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(ctx.exception.status, 400)
        self.assertFalse(ctx.exception.retryable)
        self.assertIn("bad schema", ctx.exception.body)

    def test_network_failure_reports_status_zero(self) -> None:
        client, transport = self.client([OSError("down")] * 5)
        with self.assertRaises(MetaError) as ctx:
            client.respond([{"type": "input_text", "text": "hi"}], max_output_tokens=64)
        self.assertEqual((ctx.exception.status, len(transport.calls)), (0, 5))

    def test_upload_sends_multipart_and_returns_the_file_id(self) -> None:
        tmp = helpers.tmpdir("meta")
        try:
            path = os.path.join(tmp, "00042.mp4")
            payload = os.urandom(3000)
            with open(path, "wb") as f:
                f.write(payload)
            client, transport = self.client([(200, {}, b'{"id": "file-123", "bytes": 3000, "status": "uploaded"}')])
            self.assertEqual(client.upload(path), "file-123")
            call = transport.calls[0]
            self.assertEqual((call["method"], call["url"]), ("POST", BASE + "/files"))
            headers = {k.lower(): v for k, v in call["headers"].items()}
            self.assertEqual(headers["authorization"], "Bearer k-test")
            self.assertTrue(headers["content-type"].startswith("multipart/form-data; boundary="))
            boundary = headers["content-type"].split("boundary=", 1)[1].encode()
            body = call["body"]
            self.assertIn(b"--" + boundary, body)
            self.assertTrue(body.rstrip().endswith(b"--" + boundary + b"--"))
            self.assertIn(b'name="purpose"', body)
            self.assertIn(b"user_data", body)
            self.assertIn(b'name="file"; filename="00042.mp4"', body)
            self.assertIn(b"Content-Type: video/mp4", body)
            self.assertIn(payload, body)
        finally:
            helpers.rmtree(tmp)

    def test_count_tokens(self) -> None:
        client, transport = self.client([(200, {}, b'{"object": "response.input_tokens", "input_tokens": 1860}')])
        self.assertEqual(client.count_tokens([{"type": "input_text", "text": "hi"}]), 1860)
        call = transport.calls[0]
        self.assertEqual(call["url"], BASE + "/responses/input_tokens")
        self.assertEqual(json.loads(call["body"]), {
            "model": "muse-ember-1.0",
            "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hi"}]}],
        })

    def test_only_muse_ember_is_allowed(self) -> None:
        self.assertEqual(meta.MODEL, "muse-ember-1.0")
        with self.assertRaises(ValueError):
            MetaClient(api_key="k", model="muse-spark-1.3")

    def test_api_key_comes_from_the_environment(self) -> None:
        old = os.environ.pop("MODEL_API_KEY", None)
        try:
            with self.assertRaises(ValueError):
                MetaClient()
            os.environ["MODEL_API_KEY"] = "k-env"
            transport = FakeTransport([(200, {}, ok_response())])
            MetaClient(transport=transport, sleep=self.sleeps.append).respond(
                [{"type": "input_text", "text": "hi"}], max_output_tokens=64)
            headers = {k.lower(): v for k, v in transport.calls[0]["headers"].items()}
            self.assertEqual(headers["authorization"], "Bearer k-env")
        finally:
            os.environ.pop("MODEL_API_KEY", None)
            if old is not None:
                os.environ["MODEL_API_KEY"] = old


if __name__ == "__main__":
    unittest.main()
