# Brief B15 — `dailies serve`

You are building one module of Dailies. Read `docs/SPEC.md`, `dailies/db.py`, `dailies/governor.py`, `dailies/watch.py` (the `watch()` signature), `dailies/ask.py` (`ask()` and `format_answer()`), `dailies/cut.py` (`cut()`), `dailies/search.py` (`clip_card`), `dailies/receipt.py` (`gather`, `render_text`), `dailies/accuracy.py` (`labels`, `mark`, `report`), `tests/helpers.py` and `tests/test_serve.py` first. Then write **`dailies/serve.py`**. That is the only file you may create or edit. The web page itself (`dailies/web/index.html`) is written by someone else; you only serve it.

## What serve does

A small local web server for one person on their own machine: it shows the footage as a wall of tiles that light up as Muse Ember watches each reel, plays any moment, takes a question, cuts the answer, starts and stops the watch run, and shows the receipt. Standard library only: `http.server.ThreadingHTTPServer`, `json`, `subprocess` for ffmpeg, `threading`.

## Public API (the tests call these)

```python
def make_server(work: str, *, host: str = "127.0.0.1", port: int = 8765, client=None, cap_usd: float = 9.0,
                web_dir: str | None = None) -> "DailiesServer": ...
def add_parser(subparsers) -> None: ...   # registers the "serve" subcommand, sets func=run
def run(args) -> int: ...
```

`DailiesServer` subclasses `ThreadingHTTPServer` (set `daemon_threads = True`) and holds: `work` (absolute), `web_dir` (default: the `web` folder next to `serve.py`), `governor` (one `Governor(work, cap_usd)` shared by every request and by the watch thread), the client, and the watch-run state. `server_close()` must also close the governor. With `port=0` the OS picks a free port; `server.server_address[1]` is the real one.

**The client.** When `client` is None, paid endpoints create `MetaClient()` the first time they need it and keep it. If that raises `ValueError` (no `MODEL_API_KEY`), the endpoint answers `503` with `{"error": "MODEL_API_KEY is not set: browsing works, asking and watching do not"}`. Browsing never needs a key.

## Safety (every request)

- **Host check** (stops DNS rebinding): if a `Host` header is present it must be `127.0.0.1:<port>`, `localhost:<port>` or `[::1]:<port>` (also `<host>:<port>` when the server was bound to another host); otherwise `403`.
- **POST check** (stops other web pages from spending money): every POST must carry the header `X-Dailies: 1`, and if an `Origin` header is present it must be `http://127.0.0.1:<port>` or `http://localhost:<port>`; otherwise `403`, and nothing runs.
- **Scope check**: a clip whose `skip_reason` is `'excluded'` is never served in any form (JSON, frame, media, preview): `404`, as if it did not exist. The wall and `recent` leave such clips out.
- Static files: only names matching `^[A-Za-z0-9_-][A-Za-z0-9._-]*$` directly inside `web_dir` (decode `%xx` first; anything with a `/` or a leading `.` is `404`). Nothing else on disk is reachable except the media routes below.
- JSON errors are `{"error": "<message>"}` with the status code. Unknown routes are `404`.
- Silence the default per-request log lines (override `log_message`); write only server errors to stderr.

Every response that is JSON uses `Content-Type: application/json` and `Cache-Control: no-store`. Every request handler opens its own `db.connect(work)` and closes it.

## Routes

### Page

- `GET /` → `web_dir/index.html` as `text/html; charset=utf-8`.
- `GET /web/<name>` → that file; content type by extension: `.html` `text/html; charset=utf-8`, `.js` `application/javascript; charset=utf-8`, `.css` `text/css; charset=utf-8`, `.json` `application/json`, `.svg` `image/svg+xml`, `.png` `image/png`, `.jpg` `image/jpeg`, `.woff2` `font/woff2`, anything else `application/octet-stream`.

### `GET /api/state` (the page polls this about once a second, so keep it cheap)

```python
{"totals": {"clips": <clips with skip_reason NULL>, "hours": <their duration sum / 3600>,
            "reels": <reels with path NOT NULL and error NULL>, "reels_watched": <watches status 'ok'>,
            "hours_watched": <sum of those reels' duration / 3600>, "clips_logged": <distinct clip_id in logs>,
            "moments": <moments kind 'moment'>, "lines": <moments kind 'quote'>},
 "spend": {"spent_usd": governor.spent(), "reserved_usd": governor.reserved(), "remaining_usd": governor.remaining(),
           "cap_usd": <cap>, "budget_usd": 10.0, "watch_usd": <sum cost_usd of ledger rows with stage 'watch' and status != 'reserved'>,
           "calls": <ledger rows with status != 'reserved'>},
 "watch": {"running": bool, "started_at": str | None, "finished_at": str | None, "result": dict | None,
           "error": str | None, "stop_requested": bool},
 "reels": {"<reel id>": "ok" | "invalid" | "error" | "watching", ...},
 "recent": [{"reel_id", "seq", "clip_id", "kind", "summary"}, ...]}
```

- `reels` is sparse: one key per reel that has a `watches` row (its status), and `"watching"` for every reel with a ledger row `status = 'reserved'`, `stage = 'watch'` and `ref` = `reel:<id>` or `reel:<id>:<anything>` (this overrides the watches status). Reels with neither are left out (the page shows them as waiting).
- `recent`: at most 8 `logs` rows of reels whose watch is `ok`, newest first: `ORDER BY watches.watched_at DESC, logs.reel_id DESC, logs.seq ASC`, leaving out excluded clips.
- The timestamps in `watch` come from `db.now()`.

### `GET /api/wall`

`{"items": [[reel_id, seq, clip_id, portrait, src_start, src_end], ...]}` — one entry per `reel_items` row of a reel with `path NOT NULL` and `error NULL`, ordered by `reel_id, seq`, leaving out excluded clips. `portrait` is `1` when the clip's `height > width`, else `0`. `src_start`/`src_end` rounded to one decimal.

### Other reads

- `GET /api/clip/<id>` → `search.clip_card(conn, id)`; `404` when it is None or the clip is excluded.
- `GET /api/answers` → `{"answers": [{"id", "question", "mode", "cost_usd", "created_at", "n_results"}, ...]}`, newest first, at most 50. `n_results` = number of results in the stored JSON.
- `GET /api/answers/<id>` → the stored result dict (`json.loads(answers.result)`); `404` if missing.
- `GET /api/receipt` → `{"data": receipt.gather(work, cap_usd), "text": receipt.render_text(data)}`.
- `GET /api/labels?sample=<name>` (default `v1`) → `{"labels": accuracy.labels(conn, name)}`.
- `GET /api/accuracy?sample=<name>` (default `v1`) → `accuracy.report(conn, name)`.

### Pictures and video

All video and image files are sent by one helper that supports HTTP ranges:

- Always send `Accept-Ranges: bytes`, `Content-Type`, `Content-Length`.
- No `Range` header → `200` with the whole file.
- `Range: bytes=a-b`, `bytes=a-` or `bytes=-n` (one range only; `b` is clamped to the last byte) → `206` with `Content-Range: bytes a-b/size` and exactly those bytes. A range that starts at or past the end of the file (or is malformed) → `416` with `Content-Range: bytes */size` and no body.
- Stream in 64 KiB chunks. A client that hangs up mid-stream (`BrokenPipeError`, `ConnectionResetError`) is normal for video; stop quietly.
- Media types: `.mp4`/`.m4v` `video/mp4`, `.mov` `video/quicktime`, `.mkv` `video/x-matroska`, `.mts`/`.m2ts` `video/mp2t`, `.avi` `video/x-msvideo`, `.jpg` `image/jpeg`, anything else `application/octet-stream`.

Routes (each `404` when the row or the file does not exist, or the clip is excluded):

- `GET /media/source/<clip_id>` → the camera original (`clips.path`).
- `GET /media/mezz/<clip_id>` → the watch proxy (`mezz.path`).
- `GET /media/reel/<reel_id>` → the watch reel (`reels.path`), only if none of its clips is excluded.
- `GET /media/cut/<answer_id>` → `<work>/cuts/answer-<answer_id>.mp4`.
- `GET /frame/<clip_id>.jpg?t=<seconds>&w=<width>` → one still. `t` default 0; `w` default 320, clamped to 120..640. Cached at `<work>/thumbs/<clip_id, 6 digits>-<round(t*10), 6 digits>-<w>.jpg` and served from the cache when it exists. To render: `ffmpeg -hide_banner -loglevel error -y -ss <t> -i <mezz path> -frames:v 1 -vf scale=<w>:-2 -q:v 5 <cache>.part.jpg`, then `os.replace` to the cache path. Use the source file when the clip has no proxy. If no frame came out (for example `t` past the end), try once more at `t = 0`.
- `GET /media/preview/<clip_id>?t=<seconds>&d=<seconds>` → a short, smooth, browser-safe copy of the original for playing a moment. `d` default 8, clamped to 1..30; `start = max(0, t - 1)`; if `start >= duration`, `start = max(0, duration - d)`. Cached at `<work>/previews/<clip_id, 6 digits>-<round(start*10), 6 digits>-<round(d*10), 4 digits>.mp4`. Render: `ffmpeg -hide_banner -loglevel error -y -ss <start> -i <source> -t <d> -map 0:v:0 -map 0:a:0? -vf <scale>,format=yuv420p -c:v libx264 -preset veryfast -crf 23 -c:a aac -b:a 128k -movflags +faststart <cache>.part.mp4`, then `os.replace`. `<scale>` is `scale=-2:720` for a landscape clip and `scale=720:-2` for a portrait one (`height > width`). Then serve the file with ranges.

Rendering limits: never more than **2** ffmpeg processes at once across all requests (`threading.BoundedSemaphore(2)`), and two requests for the same cache file must not render it twice (a lock per cache path). ffmpeg calls use argument lists, never a shell, with a timeout (120 s).

### Actions (POST, JSON body)

- `POST /api/ask` `{"question": str, "rewatch": bool = false, "yes": bool = false, "max_cost": float = 0.25, "top": int = 12}` → run `ask.ask(work, question, client=<client>, governor=<the shared governor>, top=top, rewatch=rewatch, yes=yes, max_cost=max_cost)`; answer `200` with the result dict plus `"text": ask.format_answer(result)`. An empty or blank question → `400`. Any exception from `ask` → `502` with its message.
- `POST /api/cut` `{"answer_id": int, "size": "auto", "label": false, "only_verified": false, "max_items": 20, "pre": 1.0, "post": 4.0}` → `404` when there is no such answer; otherwise `cut.cut(work, answer_id, size=..., label=..., only_verified=..., max_items=..., pre=..., post=...)`. When it produced a file: `200` with cut's dict plus `"url": "/media/cut/<answer_id>"`; when nothing could be cut: `422` with cut's dict and an `error`.
- `POST /api/watch/start` `{"limit": int | None, "jobs": int = 8}` → `503` without a client (see above); `409` with an error when a run is already going; otherwise start a background thread that runs `watch.watch(work, client=<client>, governor=<stoppable view of the shared governor>, jobs=jobs, limit=limit)` and answer `202` `{"started": true}`. The thread stores the returned dict in `result`, or the exception text in `error`, then sets `running` false and `finished_at`. Reset `result`, `error`, `stop_requested`, `finished_at` when a run starts.
- `POST /api/watch/stop` → set `stop_requested` and answer `200` `{"stopping": true}` (also when nothing runs).
- `POST /api/labels/<id>` `{"verdict": "right" | "off_time" | "wrong" | null, "note": str | null}` → `accuracy.mark(...)`; `200` with the label, `404` if missing, `400` on `ValueError`.

**Stopping a watch.** `watch()` has no cancel switch, but it stops cleanly when a reservation is refused. So the watch thread gets a small wrapper around the shared governor whose `reserve()` raises `governor.BudgetExceeded("stopped from the page")` once `stop_requested` is set and otherwise calls the real one; every other attribute is passed through (`__getattr__`). Calls already in flight finish and are recorded.

Read the request body with `Content-Length`; invalid JSON → `400`.

## CLI

`python3 -m dailies serve --work WORK [--host 127.0.0.1] [--port 8765] [--cap 9.0]`

Try `MetaClient()` first; on `ValueError` print `serve: MODEL_API_KEY is not set: browsing only` to stderr and go on without a client. Build the server, print `serve: http://<host>:<port>/  (work: <work>)` to stdout (flush), and `serve_forever()` until Ctrl-C; then shut down, `server_close()`, print `serve: stopped`, return 0.

## Done means

Run this and make every test pass. Do not edit the tests.

```
python3 -m unittest discover -s tests -p "test_serve.py" -v
```

Then commit only your file (the `-- dailies/serve.py` at the end matters: another session may share the index):

```
git add dailies/serve.py
git commit --author="Muse Code (muse-ember-1.0) <muse-code@invalid>" -m "B15 serve: the local page's server, JSON API and range-capable media" -- dailies/serve.py
```

If the commit fails because of `index.lock`, wait 3 seconds and try again (up to 5 times).

Never edit any other file. Never make a real network call (the tests use a fake client). If you believe a test, `db.py` or the spec is wrong, stop and report it. The first line of your final answer must be `STATUS: COMMITTED <hash>` or `STATUS: BLOCKED <reason>`, followed by at most 8 lines. Never claim a result you did not run.
