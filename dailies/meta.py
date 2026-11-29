"""Thin standard-library client for the Meta Model API (Ember only)."""

from __future__ import annotations

import json
import os
import random
import time
import urllib.error
import urllib.request
import uuid

MODEL = "muse-ember-1.0"
BASE_URL = "https://api.meta.ai/v1"


class MetaError(Exception):
    status: int
    body: str
    retryable: bool

    def __init__(self, status: int = 0, body: str = "", retryable: bool = False):
        super().__init__(f"Meta API error {status}: {body[:200]}" if body else f"Meta API error {status}")
        self.status = int(status)
        self.body = body
        self.retryable = bool(retryable)


def _default_transport(method, url, headers, body, timeout):
    req = urllib.request.Request(url, data=body, headers=dict(headers), method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = int(resp.getcode())
            resp_headers = dict(resp.headers) if getattr(resp, "headers", None) is not None else {}
            resp_body = resp.read()
            return (status, resp_headers, resp_body)
    except urllib.error.HTTPError as e:
        try:
            resp_body = e.read()
        except Exception:
            resp_body = b""
        resp_headers = dict(e.headers) if getattr(e, "headers", None) is not None else {}
        return (int(e.code), resp_headers, resp_body)


_CONTENT_TYPES = {
    ".mp4": "video/mp4",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
}


class MetaClient:
    def __init__(self, api_key: str | None = None, base_url: str = BASE_URL, transport=None,
                 sleep=time.sleep, model: str = MODEL, max_attempts: int = 5):
        if model != MODEL:
            raise ValueError(f"model must be {MODEL}")
        key = api_key if api_key is not None else os.environ.get("MODEL_API_KEY")
        if not key:
            raise ValueError("MODEL_API_KEY must be set")
        self.api_key = key
        self.base_url = base_url.rstrip("/")
        self.transport = transport if transport is not None else _default_transport
        self.sleep = sleep
        self.model = model
        try:
            attempts = int(max_attempts)
        except Exception:
            attempts = 5
        self.max_attempts = attempts if attempts >= 1 else 1

    def _request(self, method, url, headers, body, timeout):
        last_status = 0
        last_body = ""
        for attempt in range(self.max_attempts):
            start = time.monotonic()
            try:
                status, resp_headers, resp_body = self.transport(method, url, headers, body, timeout)
            except OSError:
                last_status = 0
                last_body = ""
                if attempt + 1 >= self.max_attempts:
                    raise MetaError(0, "", True)
                delay = min(30, 0.5 * 2 ** attempt) + random.uniform(0, 0.25)
                self.sleep(delay)
                continue
            if resp_headers is None:
                resp_headers = {}
            if resp_body is None:
                resp_body_bytes = b""
            elif isinstance(resp_body, (bytes, bytearray)):
                resp_body_bytes = bytes(resp_body)
            elif isinstance(resp_body, str):
                resp_body_bytes = resp_body.encode("utf-8")
            else:
                resp_body_bytes = bytes(resp_body)
            body_text = resp_body_bytes.decode("utf-8", errors="replace")
            status_int = int(status)
            if status_int == 429 or 500 <= status_int <= 599:
                last_status = status_int
                last_body = body_text
                if attempt + 1 >= self.max_attempts:
                    raise MetaError(last_status, last_body, True)
                delay = min(30, 0.5 * 2 ** attempt) + random.uniform(0, 0.25)
                retry_after = None
                try:
                    for k, v in resp_headers.items():
                        if str(k).lower() == "retry-after":
                            retry_after = float(v)
                            break
                except Exception:
                    retry_after = None
                if retry_after is not None:
                    delay = max(delay, retry_after)
                self.sleep(delay)
                continue
            elif status_int >= 400:
                raise MetaError(status_int, body_text, False)
            else:
                latency = float(time.monotonic() - start)
                return status_int, resp_headers, resp_body_bytes, latency
        raise MetaError(last_status, last_body, True)

    def respond(self, content: list[dict], *, max_output_tokens: int, effort: str = "minimal",
                schema: dict | None = None, schema_name: str = "result",
                cache_key: str | None = None, timeout: float = 300) -> dict:
        return self.respond_messages(
            [{"type": "message", "role": "user", "content": content}],
            max_output_tokens=max_output_tokens, effort=effort, schema=schema,
            schema_name=schema_name, cache_key=cache_key, timeout=timeout)

    def respond_messages(self, messages: list[dict], *, max_output_tokens: int, effort: str = "minimal",
                         schema: dict | None = None, schema_name: str = "result",
                         cache_key: str | None = None, timeout: float = 300) -> dict:
        payload: dict = {
            "model": MODEL,
            "input": messages,
            "max_output_tokens": max_output_tokens,
            "reasoning": {"effort": effort},
            "store": False,
        }
        if cache_key is not None:
            payload["prompt_cache_key"] = cache_key
            payload["prompt_cache_retention"] = "24h"
        if schema is not None:
            payload["text"] = {"format": {"type": "json_schema", "name": schema_name, "schema": schema, "strict": True}}
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        body = json.dumps(payload).encode("utf-8")
        _status, resp_headers, resp_body, latency = self._request(
            "POST", self.base_url + "/responses", headers, body, timeout)
        try:
            data = json.loads(resp_body.decode("utf-8"))
        except Exception:
            data = {}
        if not isinstance(data, dict):
            data = {}
        parts: list[str] = []
        output = data.get("output") or []
        if isinstance(output, list):
            for item in output:
                if not isinstance(item, dict) or item.get("type") != "message":
                    continue
                content_list = item.get("content") or []
                if not isinstance(content_list, list):
                    continue
                for part in content_list:
                    if isinstance(part, dict) and part.get("type") == "output_text":
                        t = part.get("text", "")
                        parts.append(t if isinstance(t, str) else str(t))
        text = "".join(parts)
        parsed = None
        if schema is not None:
            try:
                parsed = json.loads(text)
            except Exception:
                parsed = None
        usage = data.get("usage") or {}
        if not isinstance(usage, dict):
            usage = {}
        lower_headers = {str(k).lower(): v for k, v in resp_headers.items()}
        return {"text": text, "json": parsed, "usage": usage, "id": data.get("id"),
                "status": data.get("status"), "latency": float(latency), "headers": lower_headers}

    def upload(self, path: str, timeout: float = 600) -> str:
        filename = os.path.basename(path)
        ext = os.path.splitext(filename)[1].lower()
        content_type = _CONTENT_TYPES.get(ext, "application/octet-stream")
        with open(path, "rb") as f:
            data = f.read()
        boundary = "----DailiesBoundary" + uuid.uuid4().hex
        b_boundary = boundary.encode("utf-8")
        headers = {"Authorization": f"Bearer {self.api_key}",
                   "Content-Type": f"multipart/form-data; boundary={boundary}"}
        body = (
            b"--" + b_boundary + b"\r\n"
            + b'Content-Disposition: form-data; name="purpose"\r\n'
            + b"\r\n"
            + b"user_data\r\n"
            + b"--" + b_boundary + b"\r\n"
            + f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'.encode("utf-8")
            + f"Content-Type: {content_type}\r\n".encode("utf-8")
            + b"\r\n"
            + data
            + b"\r\n"
            + b"--" + b_boundary + b"--\r\n"
        )
        _status, _resp_headers, resp_body, _latency = self._request(
            "POST", self.base_url + "/files", headers, body, timeout)
        try:
            payload = json.loads(resp_body.decode("utf-8"))
        except Exception:
            payload = {}
        return payload.get("id") if isinstance(payload, dict) else None

    def count_tokens(self, content: list[dict], timeout: float = 60) -> int:
        payload = {"model": MODEL, "input": [{"type": "message", "role": "user", "content": content}]}
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        body = json.dumps(payload).encode("utf-8")
        _status, _resp_headers, resp_body, _latency = self._request(
            "POST", self.base_url + "/responses/input_tokens", headers, body, timeout)
        data = json.loads(resp_body.decode("utf-8"))
        return int(data.get("input_tokens"))
