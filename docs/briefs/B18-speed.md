# Brief B18 — fast enough to show: hardware decoding, previews ready before the click

You are changing two modules of Dailies. Read `docs/SPEC.md`, `dailies/db.py`, `dailies/cut.py`, `dailies/serve.py` (the `_handle_preview`, `_lock_for`, `_run_ffmpeg` and `_handle_ask` methods and `DailiesServer.__init__`), `tests/helpers.py`, `tests/test_speed.py`, `tests/test_cut.py` and `tests/test_serve.py` first. Then edit **`dailies/cut.py`** and **`dailies/serve.py`**. Those are the only files you may edit.

## Why

Rehearsing the page on real footage showed two waits that are too long to put in a demo. The camera originals are 4K HEVC, decoded in software:

| step | software decoding | with `-hwaccel videotoolbox` (measured on this Mac) |
|---|---|---|
| one 5-second cut segment, 1080x1920 | 12.2 s | 2.7 s |
| one 8-second 720p preview | 16.5 s | 2.6 s |

A 7-shot cut took 76 seconds, and every click on a result waited about 15 seconds. Also, the burned-in source label is sized from the canvas height, so on a portrait canvas (1080x1920) it is 64 px tall and runs off the right edge.

## Changes in `dailies/cut.py`

1. `hwaccel_args() -> list[str]`: the first call runs `ffmpeg -hide_banner -hwaccels` (argument list, 10-second timeout); if `videotoolbox` is one of the words it prints, the answer is `["-hwaccel", "videotoolbox"]`, otherwise `[]` (also on any error). Remember the answer in a module-level variable so later calls do not run ffmpeg again.
2. `label_fontsize(width, height) -> int` = `max(10, round(min(width, height) / 30))`. Use it for the label's `fontsize` instead of the current `round(height / 30)`.
3. Each segment's ffmpeg command puts `hwaccel_args()` right after `-y` (input options must come before `-ss` and `-i`). If that command fails (non-zero exit, or a timeout) and the hardware arguments were not empty, run the identical command once more without them, before deciding the segment is skipped. Look the function up at call time (`hwaccel_args()` inside the module), so a test that replaces `cut.hwaccel_args` takes effect.

## Changes in `dailies/serve.py`

1. Move preview rendering out of the request handler into a module-level function:

   ```python
   def render_preview(work: str, clip_id: int, t: float, d: float = 8.0) -> str | None: ...
   ```

   It does exactly what `_handle_preview` does today up to the moment the file exists: read the clip (None when there is no such clip, when its `skip_reason` is `'excluded'`, or when the source file is missing), clamp `d` to 1..30, compute `start` (`max(0, t - 1)`, and `max(0, duration - d)` when `start >= duration`), use the same cache path (`<work>/previews/<clip_id, 6 digits>-<round(start*10), 6 digits>-<round(d*10), 4 digits>.mp4`), return it at once when it already exists, otherwise render it under the per-path lock and the two-slot semaphore and return the path (None when rendering failed). The ffmpeg command gets `cut.hwaccel_args()` right after `-y`, with the same one-retry-without-them fallback as in `cut`. Call it as `cut.hwaccel_args()` (through the module) so tests can replace it. `work` may be relative: make it absolute first.
2. The semaphore and the per-path locks become module-level (`_RENDER_SLOTS = threading.BoundedSemaphore(2)` and a dict of locks guarded by its own lock), shared by `render_preview` and the frame renderer, so the limit of two ffmpeg processes holds across every request and background thread in the process. `DailiesServer` may keep its attributes but must use these.
3. `_handle_preview` becomes: parse `t` and `d` as today, call `render_preview(server.work, clip_id, t, d)`, answer `404` when it returns None, otherwise send the file with ranges as today.
4. `warm_previews(work: str, results: list[dict], *, limit: int = 12) -> threading.Thread`: start (and return) a daemon thread that walks the first `limit` entries of `results` in order and calls `render_preview(work, r["clip_id"], r["src_time"], 8.0)` for each entry that has both keys (skipping the rest, and skipping an entry whose preview it already rendered in this walk). Exceptions inside the thread are swallowed.
5. In `_handle_ask`, after the JSON response has been sent, call `warm_previews(server.work, result["results"])` when there are results, so the previews are usually ready before the person clicks one.

Nothing else changes: same routes, same JSON, same cache names, same safety checks.

## Done means

Run these and make every test pass. Do not edit the tests.

```
python3 -m unittest discover -s tests -p "test_speed.py" -v
python3 -m unittest discover -s tests -p "test_cut.py"
```

`tests/test_serve.py` starts a real HTTP server, and your sandbox does not allow binding a socket: do not try to run it. The director runs it after your session. Keep every route's behaviour exactly as it is so those tests still pass.

Then commit only your two files (the `-- dailies/cut.py dailies/serve.py` at the end matters: another session may share the index):

```
git add dailies/cut.py dailies/serve.py
git commit --author="Muse Code (muse-ember-1.0) <muse-code@invalid>" -m "B18 speed: hardware decoding with a software fallback, previews rendered before the click, a label that fits portrait" -- dailies/cut.py dailies/serve.py
```

If the commit fails because of `index.lock`, wait 3 seconds and try again (up to 5 times).

Never edit any other file. Never make a network call. If you believe a test, `db.py` or the spec is wrong, stop and report it. The first line of your final answer must be `STATUS: COMMITTED <hash>` or `STATUS: BLOCKED <reason>`, followed by at most 8 lines. Never claim a result you did not run.
