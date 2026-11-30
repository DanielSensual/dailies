"""Local web server for Dailies (brief B15)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from dailies import accuracy, cut, db, receipt, search
from dailies.governor import Governor

MISSING_KEY_MSG = "MODEL_API_KEY is not set: browsing works, asking and watching do not"

_STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".woff2": "font/woff2",
}

_MEDIA_TYPES = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".mkv": "video/x-matroska",
    ".mts": "video/mp2t",
    ".m2ts": "video/mp2t",
    ".avi": "video/x-msvideo",
    ".jpg": "image/jpeg",
}

_NAME_RE = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._-]*$")

_RENDER_SLOTS = threading.BoundedSemaphore(2)
_FFMPEG_LOCKS: dict = {}
_FFMPEG_LOCKS_LOCK = threading.Lock()


def _path_lock(cache_path: str) -> threading.Lock:
    with _FFMPEG_LOCKS_LOCK:
        lock = _FFMPEG_LOCKS.get(cache_path)
        if lock is None:
            lock = threading.Lock()
            _FFMPEG_LOCKS[cache_path] = lock
        return lock


def _ffmpeg_run(cmd: list[str]) -> int:
    with _RENDER_SLOTS:
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            return proc.returncode
        except Exception:
            return -1


def render_preview(work: str, clip_id: int, t: float, d: float = 8.0) -> str | None:
    work_abs = os.path.abspath(work)
    try:
        dd = float(d)
    except (TypeError, ValueError):
        dd = 8.0
    dd = max(1.0, min(30.0, dd))
    try:
        tt = float(t)
    except (TypeError, ValueError):
        tt = 0.0
    conn = db.connect(work_abs)
    try:
        row = conn.execute(
            "SELECT path, duration, width, height, skip_reason FROM clips WHERE id=?",
            (clip_id,),
        ).fetchone()
        if row is None or row["skip_reason"] == "excluded" or not row["path"]:
            return None
        clip_path = row["path"]
        duration = float(row["duration"]) if row["duration"] is not None else 0.0
        width = int(row["width"]) if row["width"] is not None else 0
        height = int(row["height"]) if row["height"] is not None else 0
    finally:
        conn.close()
    if not os.path.isfile(clip_path):
        return None
    start = max(0.0, tt - 1.0)
    if start >= duration and duration > 0:
        start = max(0.0, duration - dd)
    cache = os.path.join(
        work_abs, "previews",
        f"{clip_id:06d}-{int(round(start * 10)):06d}-{int(round(dd * 10)):04d}.mp4",
    )
    if os.path.isfile(cache):
        return cache
    with _path_lock(cache):
        if os.path.isfile(cache):
            return cache
        os.makedirs(os.path.dirname(cache), exist_ok=True)
        scale = "scale=720:-2" if height > width else "scale=-2:720"
        part = cache + ".part.mp4"
        hw = list(cut.hwaccel_args())
        cmd = (
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"] + hw + [
            "-ss", str(start), "-i", clip_path, "-t", str(dd),
            "-map", "0:v:0", "-map", "0:a:0?",
            "-vf", f"{scale},format=yuv420p",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
            "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
            part,
            ]
        )
        if hw:
            cmds = [cmd, cmd[:5] + cmd[5 + len(hw):]]
        else:
            cmds = [cmd]
        ok = False
        for attempt in cmds:
            code = _ffmpeg_run(attempt)
            if code == 0 and os.path.isfile(part) and os.path.getsize(part) > 0:
                os.replace(part, cache)
                ok = True
                break
            try:
                if os.path.isfile(part):
                    os.remove(part)
            except OSError:
                pass
        if not ok:
            return None
        return cache


def warm_previews(work: str, results: list[dict], *, limit: int = 12) -> threading.Thread:
    def _warm() -> None:
        try:
            done = set()
            for entry in list(results)[:limit]:
                try:
                    if not isinstance(entry, dict):
                        continue
                    if "clip_id" not in entry or "src_time" not in entry:
                        continue
                    key = (entry["clip_id"], entry["src_time"])
                    if key in done:
                        continue
                    rendered = render_preview(work, entry["clip_id"], entry["src_time"], 8.0)
                    if rendered is not None:
                        done.add(key)
                except Exception:
                    continue
        except Exception:
            pass

    thread = threading.Thread(target=_warm, daemon=True)
    thread.start()
    return thread


class _StoppableGovernor:
    """Wraps the shared governor so a stop request refuses the next reservation."""

    def __init__(self, real, server):
        super().__setattr__("_real", real)
        super().__setattr__("_server", server)

    def reserve(self, *args, **kwargs):
        from dailies.governor import BudgetExceeded

        srv = super().__getattribute__("_server")
        try:
            with srv._watch_lock:
                stop = srv.watch_stop_requested
        except Exception:
            stop = False
        if stop:
            raise BudgetExceeded("stopped from the page")
        real = super().__getattribute__("_real")
        return real.reserve(*args, **kwargs)

    def __getattr__(self, name):
        real = super().__getattribute__("_real")
        return getattr(real, name)


class DailiesHandler(BaseHTTPRequestHandler):
    # Silence per-request logging.
    def log_message(self, format, *args):  # noqa: A002 - stdlib name
        return

    # -- safety ---------------------------------------------------------
    def _port(self) -> int:
        try:
            return int(self.server.server_address[1])
        except Exception:
            return 8765

    def _bound_host(self) -> str:
        try:
            h = self.server.server_address[0]
            return str(h) if h else ""
        except Exception:
            return ""

    def _host_ok(self) -> bool:
        host_hdr = self.headers.get("Host")
        if host_hdr is None:
            return True
        port = self._port()
        allowed = {
            f"127.0.0.1:{port}",
            f"localhost:{port}",
            f"[::1]:{port}",
        }
        bh = self._bound_host()
        if bh not in ("", "127.0.0.1", "localhost", "::1", "::"):
            allowed.add(f"{bh}:{port}")
        # If bound to a specific host that is already in allowed, no extra.
        # If bound to 0.0.0.0 the client could still use 127.0.0.1.
        return host_hdr in allowed

    def _post_ok(self) -> bool:
        if self.headers.get("X-Dailies") != "1":
            return False
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        port = self._port()
        return origin in (f"http://127.0.0.1:{port}", f"http://localhost:{port}")

    # -- sending helpers ------------------------------------------------
    def _send_json(self, status: int, obj) -> None:
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_error(self, status: int, message: str) -> None:
        self._send_json(status, {"error": message})

    def _serve_static_file(self, path: str, content_type: str) -> None:
        if not os.path.isfile(path):
            self._send_error(404, "not found")
            return
        with open(path, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_file_with_ranges(self, path: str, content_type: str) -> None:
        size = os.path.getsize(path)
        range_hdr = self.headers.get("Range")
        if not range_hdr:
            self.send_response(200)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(size))
            self.end_headers()
            try:
                with open(path, "rb") as f:
                    while True:
                        chunk = f.read(64 * 1024)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        # One range only.
        def _bad():
            self.send_response(416)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()

        h = range_hdr.strip()
        if not h.startswith("bytes=") or "," in h:
            _bad()
            return
        spec = h[6:].strip()
        if "-" not in spec:
            _bad()
            return
        left, _, right = spec.partition("-")
        left = left.strip()
        right = right.strip()
        if left == "" and right == "":
            _bad()
            return
        if left == "":
            try:
                n = int(right)
            except ValueError:
                _bad()
                return
            if n <= 0:
                _bad()
                return
            start = max(0, size - n)
            end = size - 1
        else:
            try:
                a = int(left)
            except ValueError:
                _bad()
                return
            if a < 0 or a >= size:
                _bad()
                return
            if right == "":
                end = size - 1
            else:
                try:
                    b = int(right)
                except ValueError:
                    _bad()
                    return
                if b < a:
                    _bad()
                    return
                end = min(b, size - 1)
            start = a
        if start >= size or end < start:
            _bad()
            return
        length = end - start + 1
        self.send_response(206)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(length))
        self.end_headers()
        try:
            with open(path, "rb") as f:
                f.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = f.read(min(64 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _media_type(self, path: str) -> str:
        ext = os.path.splitext(path)[1].lower()
        return _MEDIA_TYPES.get(ext, "application/octet-stream")

    def _client_or_503(self):
        server = self.server
        client = server.client
        if client is not None:
            return client, None
        from dailies.meta import MetaClient

        with server._client_lock:
            if server.client is not None:
                return server.client, None
            try:
                server.client = MetaClient()
            except ValueError:
                return None, MISSING_KEY_MSG
            except Exception as exc:  # pragma: no cover
                return None, MISSING_KEY_MSG
            return server.client, None

    # -- GET dispatch ---------------------------------------------------
    def do_GET(self) -> None:
        try:
            self._dispatch_get()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            traceback.print_exc(file=sys.stderr)
            try:
                self._send_error(500, "internal error")
            except Exception:
                pass

    def _dispatch_get(self) -> None:
        if not self._host_ok():
            self._send_error(403, "forbidden host")
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        server = self.server

        # Every handler opens its own connection (per spec).
        # For handlers that query we use it; for others we open+close.
        if path == "/":
            conn = db.connect(server.work)
            conn.close()
            index = os.path.join(server.web_dir, "index.html")
            if not os.path.isfile(index):
                self._send_error(404, "not found")
                return
            self._serve_static_file(index, "text/html; charset=utf-8")
            return

        if path.startswith("/web/"):
            conn = db.connect(server.work)
            conn.close()
            raw_name = path[len("/web/"):]
            name = urllib.parse.unquote(raw_name)
            if "/" in name or not _NAME_RE.match(name):
                self._send_error(404, "not found")
                return
            target = os.path.join(server.web_dir, name)
            # Defence in depth: must be directly inside web_dir.
            if os.path.dirname(os.path.abspath(target)) != os.path.abspath(server.web_dir):
                self._send_error(404, "not found")
                return
            if not os.path.isfile(target):
                self._send_error(404, "not found")
                return
            ext = os.path.splitext(name)[1].lower()
            ctype = _STATIC_TYPES.get(ext, "application/octet-stream")
            self._serve_static_file(target, ctype)
            return

        if path == "/api/state":
            self._handle_state()
            return

        if path == "/api/wall":
            self._handle_wall()
            return

        if path.startswith("/api/clip/"):
            rest = path[len("/api/clip/"):]
            if not rest or "/" in rest:
                conn = db.connect(server.work)
                conn.close()
                self._send_error(404, "not found")
                return
            try:
                clip_id = int(rest)
            except ValueError:
                conn = db.connect(server.work)
                conn.close()
                self._send_error(404, "not found")
                return
            self._handle_clip(clip_id)
            return

        if path == "/api/answers":
            self._handle_answers_list()
            return

        if path.startswith("/api/answers/"):
            rest = path[len("/api/answers/"):]
            if not rest or "/" in rest:
                conn = db.connect(server.work)
                conn.close()
                self._send_error(404, "not found")
                return
            try:
                aid = int(rest)
            except ValueError:
                conn = db.connect(server.work)
                conn.close()
                self._send_error(404, "not found")
                return
            self._handle_answer(aid)
            return

        if path == "/api/receipt":
            conn = db.connect(server.work)
            conn.close()
            data = receipt.gather(server.work, server.cap_usd)
            text = receipt.render_text(data)
            self._send_json(200, {"data": data, "text": text})
            return

        if path == "/api/labels":
            name = (qs.get("sample") or ["v1"])[0] or "v1"
            self._handle_labels(name)
            return

        if path == "/api/accuracy":
            name = (qs.get("sample") or ["v1"])[0] or "v1"
            self._handle_accuracy(name)
            return

        if path.startswith("/media/source/"):
            rest = path[len("/media/source/"):]
            try:
                clip_id = int(rest)
                if "/" in rest:
                    raise ValueError
            except ValueError:
                conn = db.connect(server.work)
                conn.close()
                self._send_error(404, "not found")
                return
            self._handle_media_source(clip_id)
            return

        if path.startswith("/media/mezz/"):
            rest = path[len("/media/mezz/"):]
            try:
                clip_id = int(rest)
                if "/" in rest:
                    raise ValueError
            except ValueError:
                conn = db.connect(server.work)
                conn.close()
                self._send_error(404, "not found")
                return
            self._handle_media_mezz(clip_id)
            return

        if path.startswith("/media/reel/"):
            rest = path[len("/media/reel/"):]
            try:
                reel_id = int(rest)
                if "/" in rest:
                    raise ValueError
            except ValueError:
                conn = db.connect(server.work)
                conn.close()
                self._send_error(404, "not found")
                return
            self._handle_media_reel(reel_id)
            return

        if path.startswith("/media/cut/"):
            rest = path[len("/media/cut/"):]
            try:
                aid = int(rest)
                if "/" in rest:
                    raise ValueError
            except ValueError:
                conn = db.connect(server.work)
                conn.close()
                self._send_error(404, "not found")
                return
            conn = db.connect(server.work)
            conn.close()
            fpath = os.path.join(server.work, "cuts", f"answer-{aid}.mp4")
            if not os.path.isfile(fpath):
                self._send_error(404, "not found")
                return
            self._send_file_with_ranges(fpath, "video/mp4")
            return

        if path.startswith("/frame/") and path.endswith(".jpg"):
            mid = path[len("/frame/"):-len(".jpg")]
            if not mid or "/" in mid:
                conn = db.connect(server.work)
                conn.close()
                self._send_error(404, "not found")
                return
            try:
                clip_id = int(mid)
            except ValueError:
                conn = db.connect(server.work)
                conn.close()
                self._send_error(404, "not found")
                return
            self._handle_frame(clip_id, qs)
            return

        if path.startswith("/media/preview/"):
            rest = path[len("/media/preview/"):]
            try:
                clip_id = int(rest)
                if "/" in rest:
                    raise ValueError
            except ValueError:
                conn = db.connect(server.work)
                conn.close()
                self._send_error(404, "not found")
                return
            self._handle_preview(clip_id, qs)
            return

        conn = db.connect(server.work)
        conn.close()
        self._send_error(404, "not found")

    # -- individual GET handlers ---------------------------------------
    def _handle_state(self) -> None:
        server = self.server
        conn = db.connect(server.work)
        try:
            def _one(sql, args=()):
                r = conn.execute(sql, args).fetchone()
                return r[0] if r is not None else 0

            clips_n = int(_one("SELECT COUNT(*) FROM clips WHERE skip_reason IS NULL"))
            hours = float(_one("SELECT COALESCE(SUM(duration),0) FROM clips WHERE skip_reason IS NULL")) / 3600.0
            # A scope narrowed after watching leaves reels whose clips are now excluded. Their
            # spend stays in the ledger (and in the meter), but the counts and the price per
            # hour shown here only cover footage that is still in scope.
            narrowed = int(_one(
                "SELECT COUNT(*) FROM reel_items ri JOIN clips c ON c.id = ri.clip_id"
                " WHERE c.skip_reason IS NOT NULL"
            )) > 0
            if not narrowed:
                reels_n = int(_one("SELECT COUNT(*) FROM reels WHERE path IS NOT NULL AND error IS NULL"))
                reels_watched = int(_one("SELECT COUNT(*) FROM watches WHERE status='ok'"))
                hours_watched = float(
                    _one(
                        "SELECT COALESCE(SUM(r.duration),0) FROM watches w "
                        "JOIN reels r ON r.id = w.reel_id WHERE w.status='ok'"
                    )
                ) / 3600.0
                watch_usd = float(
                    _one("SELECT COALESCE(SUM(cost_usd),0) FROM ledger WHERE stage='watch' AND status!='reserved'")
                )
            else:
                live = ("EXISTS (SELECT 1 FROM reel_items ri JOIN clips c ON c.id = ri.clip_id"
                        " WHERE ri.reel_id = {r} AND c.skip_reason IS NULL)")
                reels_n = int(_one(
                    "SELECT COUNT(*) FROM reels r WHERE r.path IS NOT NULL AND r.error IS NULL AND "
                    + live.format(r="r.id")
                ))
                reels_watched = int(_one(
                    "SELECT COUNT(*) FROM watches w WHERE w.status='ok' AND " + live.format(r="w.reel_id")
                ))
                hours_watched = float(_one(
                    "SELECT COALESCE(SUM(ri.reel_end - ri.reel_start),0) FROM watches w"
                    " JOIN reel_items ri ON ri.reel_id = w.reel_id JOIN clips c ON c.id = ri.clip_id"
                    " WHERE w.status='ok' AND c.skip_reason IS NULL"
                )) / 3600.0
                watch_usd = float(_one(
                    "SELECT COALESCE(SUM(l.cost_usd),0) FROM ledger l"
                    " WHERE l.stage='watch' AND l.status!='reserved' AND l.ref IN"
                    " (SELECT 'reel:' || w.reel_id FROM watches w WHERE " + live.format(r="w.reel_id") + ")"
                ))
            clips_logged = int(_one("SELECT COUNT(DISTINCT clip_id) FROM logs"))
            moments_n = int(_one("SELECT COUNT(*) FROM moments WHERE kind='moment'"))
            lines_n = int(_one("SELECT COUNT(*) FROM moments WHERE kind='quote'"))
            calls = int(_one("SELECT COUNT(*) FROM ledger WHERE status!='reserved'"))
            # reels dict
            reels_dict: dict = {}
            for r in conn.execute("SELECT reel_id, status FROM watches").fetchall():
                try:
                    reels_dict[str(int(r["reel_id"]))] = str(r["status"])
                except Exception:
                    continue
            for r in conn.execute(
                "SELECT ref FROM ledger WHERE status='reserved' AND stage='watch'"
            ).fetchall():
                ref = r["ref"]
                if not isinstance(ref, str) or not ref.startswith("reel:"):
                    continue
                tail = ref[len("reel:"):]
                head = tail.split(":", 1)[0]
                try:
                    rid = int(head)
                except ValueError:
                    continue
                reels_dict[str(rid)] = "watching"
            recent_rows = conn.execute(
                "SELECT logs.reel_id AS reel_id, logs.seq AS seq, logs.clip_id AS clip_id,"
                " logs.kind AS kind, logs.summary AS summary"
                " FROM logs"
                " JOIN watches ON watches.reel_id = logs.reel_id AND watches.status='ok'"
                " JOIN clips ON clips.id = logs.clip_id"
                " WHERE (clips.skip_reason IS NULL OR clips.skip_reason <> 'excluded')"
                " ORDER BY watches.watched_at DESC, logs.reel_id DESC, logs.seq ASC"
                " LIMIT 8"
            ).fetchall()
            recent = [
                {
                    "reel_id": int(r["reel_id"]),
                    "seq": int(r["seq"]),
                    "clip_id": int(r["clip_id"]),
                    "kind": r["kind"],
                    "summary": r["summary"],
                }
                for r in recent_rows
            ]
        finally:
            conn.close()
        with server._watch_lock:
            watch_state = {
                "running": bool(server.watch_running),
                "started_at": server.watch_started_at,
                "finished_at": server.watch_finished_at,
                "result": server.watch_result,
                "error": server.watch_error,
                "stop_requested": bool(server.watch_stop_requested),
            }
        payload = {
            "totals": {
                "clips": clips_n,
                "hours": hours,
                "reels": reels_n,
                "reels_watched": reels_watched,
                "hours_watched": hours_watched,
                "clips_logged": clips_logged,
                "moments": moments_n,
                "lines": lines_n,
            },
            "spend": {
                "spent_usd": float(server.governor.spent()),
                "reserved_usd": float(server.governor.reserved()),
                "remaining_usd": float(server.governor.remaining()),
                "cap_usd": float(server.cap_usd),
                "budget_usd": 10.0,
                "watch_usd": watch_usd,
                "calls": calls,
            },
            "watch": watch_state,
            "reels": reels_dict,
            "recent": recent,
        }
        self._send_json(200, payload)

    def _handle_wall(self) -> None:
        server = self.server
        conn = db.connect(server.work)
        try:
            rows = conn.execute(
                "SELECT ri.reel_id AS reel_id, ri.seq AS seq, ri.clip_id AS clip_id,"
                " c.width AS width, c.height AS height, ri.src_start AS src_start, ri.src_end AS src_end"
                " FROM reel_items ri"
                " JOIN reels r ON r.id = ri.reel_id"
                " JOIN clips c ON c.id = ri.clip_id"
                " WHERE r.path IS NOT NULL AND r.error IS NULL"
                " AND (c.skip_reason IS NULL OR c.skip_reason <> 'excluded')"
                " ORDER BY ri.reel_id, ri.seq"
            ).fetchall()
        finally:
            conn.close()
        items = []
        for r in rows:
            try:
                w = int(r["width"]) if r["width"] is not None else 0
            except Exception:
                w = 0
            try:
                h = int(r["height"]) if r["height"] is not None else 0
            except Exception:
                h = 0
            portrait = 1 if h > w else 0
            items.append(
                [
                    int(r["reel_id"]),
                    int(r["seq"]),
                    int(r["clip_id"]),
                    portrait,
                    round(float(r["src_start"]), 1),
                    round(float(r["src_end"]), 1),
                ]
            )
        self._send_json(200, {"items": items})

    def _handle_clip(self, clip_id: int) -> None:
        server = self.server
        conn = db.connect(server.work)
        try:
            row = conn.execute(
                "SELECT skip_reason FROM clips WHERE id=?", (clip_id,)
            ).fetchone()
            if row is None or row["skip_reason"] == "excluded":
                self._send_error(404, "not found")
                return
            card = search.clip_card(conn, clip_id)
            if card is None:
                self._send_error(404, "not found")
                return
            self._send_json(200, card)
        finally:
            conn.close()

    def _handle_answers_list(self) -> None:
        server = self.server
        conn = db.connect(server.work)
        try:
            rows = conn.execute(
                "SELECT id, question, mode, cost_usd, created_at, result FROM answers ORDER BY id DESC LIMIT 50"
            ).fetchall()
            answers = []
            for r in rows:
                raw = r["result"]
                n_results = 0
                try:
                    parsed = json.loads(raw) if isinstance(raw, str) and raw else {}
                    if isinstance(parsed, dict):
                        res_list = parsed.get("results")
                        if isinstance(res_list, list):
                            n_results = len(res_list)
                except Exception:
                    n_results = 0
                answers.append(
                    {
                        "id": int(r["id"]),
                        "question": r["question"],
                        "mode": r["mode"],
                        "cost_usd": float(r["cost_usd"]) if r["cost_usd"] is not None else 0.0,
                        "created_at": r["created_at"],
                        "n_results": int(n_results),
                    }
                )
            self._send_json(200, {"answers": answers})
        finally:
            conn.close()

    def _handle_answer(self, aid: int) -> None:
        server = self.server
        conn = db.connect(server.work)
        try:
            row = conn.execute("SELECT result FROM answers WHERE id=?", (aid,)).fetchone()
            if row is None:
                self._send_error(404, "not found")
                return
            raw = row["result"]
            try:
                data = json.loads(raw) if isinstance(raw, str) and raw else {}
            except Exception:
                data = {}
            self._send_json(200, data)
        finally:
            conn.close()

    def _handle_labels(self, name: str) -> None:
        server = self.server
        conn = db.connect(server.work)
        try:
            data = accuracy.labels(conn, name)
            self._send_json(200, {"labels": data})
        finally:
            conn.close()

    def _handle_accuracy(self, name: str) -> None:
        server = self.server
        conn = db.connect(server.work)
        try:
            rep = accuracy.report(conn, name)
            self._send_json(200, rep)
        finally:
            conn.close()

    def _clip_excluded(self, conn, clip_id: int) -> bool:
        row = conn.execute("SELECT skip_reason FROM clips WHERE id=?", (clip_id,)).fetchone()
        return row is not None and row["skip_reason"] == "excluded"

    def _clip_row_missing(self, conn, clip_id: int) -> bool:
        row = conn.execute("SELECT id FROM clips WHERE id=?", (clip_id,)).fetchone()
        return row is None

    def _handle_media_source(self, clip_id: int) -> None:
        server = self.server
        conn = db.connect(server.work)
        try:
            row = conn.execute("SELECT path, skip_reason FROM clips WHERE id=?", (clip_id,)).fetchone()
            if row is None or row["skip_reason"] == "excluded" or not row["path"]:
                self._send_error(404, "not found")
                return
            fpath = row["path"]
        finally:
            conn.close()
        if not os.path.isfile(fpath):
            self._send_error(404, "not found")
            return
        self._send_file_with_ranges(fpath, self._media_type(fpath))

    def _handle_media_mezz(self, clip_id: int) -> None:
        server = self.server
        conn = db.connect(server.work)
        try:
            c = conn.execute("SELECT skip_reason FROM clips WHERE id=?", (clip_id,)).fetchone()
            if c is None or c["skip_reason"] == "excluded":
                self._send_error(404, "not found")
                return
            row = conn.execute("SELECT path FROM mezz WHERE clip_id=?", (clip_id,)).fetchone()
            if row is None or not row["path"]:
                self._send_error(404, "not found")
                return
            fpath = row["path"]
        finally:
            conn.close()
        if not os.path.isfile(fpath):
            self._send_error(404, "not found")
            return
        self._send_file_with_ranges(fpath, self._media_type(fpath))

    def _handle_media_reel(self, reel_id: int) -> None:
        server = self.server
        conn = db.connect(server.work)
        try:
            row = conn.execute("SELECT path FROM reels WHERE id=?", (reel_id,)).fetchone()
            if row is None or not row["path"]:
                self._send_error(404, "not found")
                return
            fpath = row["path"]
            n = conn.execute(
                "SELECT COUNT(*) FROM reel_items ri JOIN clips c ON c.id = ri.clip_id"
                " WHERE ri.reel_id=? AND c.skip_reason='excluded'",
                (reel_id,),
            ).fetchone()[0]
            if int(n) > 0:
                self._send_error(404, "not found")
                return
        finally:
            conn.close()
        if not os.path.isfile(fpath):
            self._send_error(404, "not found")
            return
        self._send_file_with_ranges(fpath, self._media_type(fpath))

    def _lock_for(self, cache_path: str) -> threading.Lock:
        return _path_lock(cache_path)

    def _run_ffmpeg(self, cmd: list[str]) -> int:
        """Run ffmpeg under the global semaphore. Returns returncode or -1."""
        return _ffmpeg_run(cmd)

    def _handle_frame(self, clip_id: int, qs: dict) -> None:
        server = self.server
        try:
            t = float((qs.get("t") or ["0"])[0])
        except (TypeError, ValueError):
            t = 0.0
        try:
            w_raw = int((qs.get("w") or ["320"])[0])
        except (TypeError, ValueError):
            w_raw = 320
        w = max(120, min(640, w_raw))
        conn = db.connect(server.work)
        try:
            row = conn.execute(
                "SELECT path, skip_reason FROM clips WHERE id=?", (clip_id,)
            ).fetchone()
            if row is None or row["skip_reason"] == "excluded":
                self._send_error(404, "not found")
                return
            clip_path = row["path"]
            mezz_row = conn.execute(
                "SELECT path FROM mezz WHERE clip_id=?", (clip_id,)
            ).fetchone()
            mezz_path = mezz_row["path"] if mezz_row is not None else None
        finally:
            conn.close()
        source = mezz_path if (mezz_path and os.path.isfile(mezz_path)) else clip_path
        if not source or not os.path.isfile(source):
            self._send_error(404, "not found")
            return
        cache = os.path.join(server.work, "thumbs", f"{clip_id:06d}-{int(round(t * 10)):06d}-{w}.jpg")
        if os.path.isfile(cache):
            self._send_file_with_ranges(cache, "image/jpeg")
            return
        lock = self._lock_for(cache)
        with lock:
            if os.path.isfile(cache):
                self._send_file_with_ranges(cache, "image/jpeg")
                return
            os.makedirs(os.path.dirname(cache), exist_ok=True)
            rendered = False
            attempts = [t] if (t == 0 or t == 0.0) else [t, 0.0]
            for attempt in attempts:
                part = cache + ".part.jpg"
                cmd = [
                    "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-ss", str(attempt), "-i", source,
                    "-frames:v", "1", "-vf", f"scale={w}:-2", "-q:v", "5", part,
                ]
                code = self._run_ffmpeg(cmd)
                if code == 0 and os.path.isfile(part) and os.path.getsize(part) > 0:
                    os.replace(part, cache)
                    rendered = True
                    break
                try:
                    if os.path.isfile(part):
                        os.remove(part)
                except OSError:
                    pass
            if not rendered:
                self._send_error(404, "not found")
                return
            self._send_file_with_ranges(cache, "image/jpeg")

    def _handle_preview(self, clip_id: int, qs: dict) -> None:
        server = self.server
        try:
            t = float((qs.get("t") or ["0"])[0])
        except (TypeError, ValueError):
            t = 0.0
        try:
            d = float((qs.get("d") or ["8"])[0])
        except (TypeError, ValueError):
            d = 8.0
        path = render_preview(server.work, clip_id, t, d)
        if path is None:
            self._send_error(404, "not found")
            return
        self._send_file_with_ranges(path, "video/mp4")

    # -- POST -----------------------------------------------------------
    def do_POST(self) -> None:
        try:
            self._dispatch_post()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            traceback.print_exc(file=sys.stderr)
            try:
                self._send_error(500, "internal error")
            except Exception:
                pass

    def _read_json_body(self):
        """Returns (dict, error_status_or_None, error_msg)."""
        length_hdr = self.headers.get("Content-Length")
        try:
            length = int(length_hdr) if length_hdr is not None else 0
        except ValueError:
            return {}, 400, "invalid Content-Length"
        if length < 0:
            return {}, 400, "invalid Content-Length"
        raw = b""
        if length > 0:
            try:
                raw = self.rfile.read(length)
            except Exception:
                return {}, 400, "invalid body"
        if not raw:
            return {}, None, None
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            return {}, 400, "invalid JSON"
        if data is None:
            return {}, None, None
        if not isinstance(data, dict):
            return {}, 400, "invalid JSON"
        return data, None, None

    def _dispatch_post(self) -> None:
        if not self._host_ok():
            self._send_error(403, "forbidden host")
            return
        if not self._post_ok():
            self._send_error(403, "forbidden POST")
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        body, err_status, err_msg = self._read_json_body()
        if err_status is not None:
            self._send_error(err_status, err_msg or "bad request")
            return
        server = self.server

        if path == "/api/ask":
            self._handle_ask(body)
            return
        if path == "/api/cut":
            self._handle_cut(body)
            return
        if path == "/api/watch/start":
            self._handle_watch_start(body)
            return
        if path == "/api/watch/stop":
            with server._watch_lock:
                server.watch_stop_requested = True
            # per-request connection
            conn = db.connect(server.work)
            conn.close()
            self._send_json(200, {"stopping": True})
            return
        if path.startswith("/api/labels/"):
            rest = path[len("/api/labels/"):]
            if not rest or "/" in rest:
                conn = db.connect(server.work)
                conn.close()
                self._send_error(404, "not found")
                return
            try:
                lid = int(rest)
            except ValueError:
                conn = db.connect(server.work)
                conn.close()
                self._send_error(404, "not found")
                return
            self._handle_mark(lid, body)
            return
        conn = db.connect(server.work)
        conn.close()
        self._send_error(404, "not found")

    def _handle_ask(self, body: dict) -> None:
        server = self.server
        conn = db.connect(server.work)
        conn.close()
        question = body.get("question")
        if not isinstance(question, str) or not question.strip():
            self._send_error(400, "question is required")
            return
        client, err = self._client_or_503()
        if err is not None:
            self._send_error(503, err)
            return
        rewatch = bool(body.get("rewatch", False))
        yes = bool(body.get("yes", False))
        try:
            max_cost = float(body.get("max_cost", 0.25))
        except (TypeError, ValueError):
            max_cost = 0.25
        try:
            top = int(body.get("top", 12))
        except (TypeError, ValueError):
            top = 12
        from dailies import ask as ask_mod

        try:
            result = ask_mod.ask(
                server.work, question, client=client, governor=server.governor,
                top=top, rewatch=rewatch, yes=yes, max_cost=max_cost,
            )
        except Exception as exc:
            self._send_error(502, str(exc) or "ask failed")
            return
        out = dict(result)
        try:
            out["text"] = ask_mod.format_answer(result)
        except Exception:
            out["text"] = ""
        self._send_json(200, out)
        try:
            results = result.get("results") if isinstance(result, dict) else None
            if results:
                warm_previews(server.work, results)
        except Exception:
            pass

    def _handle_cut(self, body: dict) -> None:
        server = self.server
        conn = db.connect(server.work)
        try:
            aid_raw = body.get("answer_id")
            try:
                aid = int(aid_raw)
            except (TypeError, ValueError):
                self._send_error(404, "not found")
                return
            row = conn.execute("SELECT id FROM answers WHERE id=?", (aid,)).fetchone()
            if row is None:
                self._send_error(404, "not found")
                return
        finally:
            conn.close()
        size = body.get("size", "auto")
        if not isinstance(size, str):
            size = str(size)
        label = bool(body.get("label", False))
        only_verified = bool(body.get("only_verified", False))
        try:
            max_items = int(body.get("max_items", 20))
        except (TypeError, ValueError):
            max_items = 20
        try:
            pre = float(body.get("pre", 1.0))
        except (TypeError, ValueError):
            pre = 1.0
        try:
            post = float(body.get("post", 4.0))
        except (TypeError, ValueError):
            post = 4.0
        from dailies import cut as cut_mod

        try:
            result = cut_mod.cut(
                server.work, aid, size=size, label=label, only_verified=only_verified,
                max_items=max_items, pre=pre, post=post, lut=getattr(server, "lut", None),
            )
        except Exception as exc:
            self._send_error(500, str(exc) or "cut failed")
            return
        if isinstance(result, dict) and result.get("out"):
            out = dict(result)
            out["url"] = f"/media/cut/{aid}"
            self._send_json(200, out)
        else:
            out = dict(result) if isinstance(result, dict) else {}
            out["error"] = "nothing could be cut"
            self._send_json(422, out)

    def _handle_watch_start(self, body: dict) -> None:
        server = self.server
        conn = db.connect(server.work)
        conn.close()
        client, err = self._client_or_503()
        if err is not None:
            self._send_error(503, err)
            return
        limit_raw = body.get("limit", None)
        if limit_raw is None:
            limit = None
        else:
            try:
                limit = int(limit_raw)
            except (TypeError, ValueError):
                limit = None
        try:
            jobs = int(body.get("jobs", 8))
        except (TypeError, ValueError):
            jobs = 8
        with server._watch_lock:
            if server.watch_running:
                self._send_error(409, "watch already running")
                return
            server.watch_running = True
            server.watch_started_at = db.now()
            server.watch_finished_at = None
            server.watch_result = None
            server.watch_error = None
            server.watch_stop_requested = False

        def _thread():
            from dailies import watch as watch_mod

            try:
                wrapper = _StoppableGovernor(server.governor, server)
                res = watch_mod.watch(
                    server.work, client=client, governor=wrapper, jobs=jobs, limit=limit,
                )
                with server._watch_lock:
                    server.watch_result = res
                    server.watch_error = None
            except Exception as exc:
                with server._watch_lock:
                    server.watch_error = str(exc) or exc.__class__.__name__
                    server.watch_result = None
            finally:
                with server._watch_lock:
                    server.watch_running = False
                    server.watch_finished_at = db.now()

        t = threading.Thread(target=_thread, daemon=True)
        with server._watch_lock:
            server.watch_thread = t
        t.start()
        self._send_json(202, {"started": True})

    def _handle_mark(self, label_id: int, body: dict) -> None:
        server = self.server
        verdict = body.get("verdict", None)
        note = body.get("note", None)
        conn = db.connect(server.work)
        try:
            try:
                marked = accuracy.mark(conn, label_id, verdict, note)
            except ValueError as exc:
                self._send_error(400, str(exc) or "bad verdict")
                return
            if marked is None:
                self._send_error(404, "not found")
                return
            self._send_json(200, marked)
        finally:
            conn.close()


class DailiesServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, work: str, host: str, port: int, client, cap_usd: float, web_dir: str | None):
        self.work = os.path.abspath(work)
        if web_dir is None:
            self.web_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
        else:
            self.web_dir = os.path.abspath(web_dir)
        self.cap_usd = float(cap_usd)
        self.client = client
        self._client_lock = threading.Lock()
        self.governor = Governor(self.work, cap_usd)
        self._watch_lock = threading.Lock()
        self.watch_running = False
        self.watch_started_at = None
        self.watch_finished_at = None
        self.watch_result = None
        self.watch_error = None
        self.watch_stop_requested = False
        self.watch_thread = None
        self._ffmpeg_sem = _RENDER_SLOTS
        self._ffmpeg_locks = _FFMPEG_LOCKS
        self._ffmpeg_locks_lock = _FFMPEG_LOCKS_LOCK
        super().__init__((host, port), DailiesHandler)

    def server_close(self) -> None:
        try:
            try:
                self.governor.close()
            except Exception:
                pass
        finally:
            super().server_close()


Handler = DailiesHandler


def make_server(work: str, *, host: str = "127.0.0.1", port: int = 8765, client=None, cap_usd: float = 9.0,
                web_dir: str | None = None) -> "DailiesServer":
    return DailiesServer(os.path.abspath(work), host, port, client, cap_usd, web_dir)


def add_parser(subparsers) -> None:
    parser = subparsers.add_parser("serve", help="Serve the local page and JSON API")
    parser.add_argument("--work", required=True, help="Work directory")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host")
    parser.add_argument("--port", type=int, default=8765, help="Bind port")
    parser.add_argument("--cap", type=float, default=9.0, help="Spend cap in USD")
    parser.add_argument("--lut", default=None,
                        help="A .cube LUT that cuts apply to log footage (S-Log3 by the camera's own "
                             "metadata, or flagged flat by Ember)")
    parser.set_defaults(func=run)


def run(args) -> int:
    from dailies.meta import MetaClient

    try:
        client = MetaClient()
    except ValueError:
        print("serve: MODEL_API_KEY is not set: browsing only", file=sys.stderr)
        client = None
    work = getattr(args, "work")
    host = getattr(args, "host", "127.0.0.1") or "127.0.0.1"
    port = getattr(args, "port", 8765)
    try:
        port = int(port)
    except (TypeError, ValueError):
        port = 8765
    cap = getattr(args, "cap", 9.0)
    try:
        cap = float(cap) if cap is not None else 9.0
    except (TypeError, ValueError):
        cap = 9.0
    server = make_server(work, host=host, port=port, client=client, cap_usd=cap)
    lut = getattr(args, "lut", None)
    if lut:
        if not os.path.isfile(lut):
            print(f"serve: LUT not found: {lut}", file=sys.stderr)
            return 2
        server.lut = os.path.abspath(lut)
    print(f"serve: http://{host}:{port}/  (work: {work})" + (f"  (LUT: {os.path.basename(lut)})" if lut else ""),
          flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
    print("serve: stopped", flush=True)
    return 0
