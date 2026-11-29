# Brief B2 — `dailies mezz`

You are building one module of Dailies. Read `docs/SPEC.md`, `dailies/db.py`, `dailies/cli.py`, `tests/helpers.py` and `tests/test_mezz.py` first. Then write **`dailies/mezz.py`**. That is the only file you may create or edit.

## What mezz does

For every usable clip in the catalog it builds one small proxy file (a "mezzanine") that later stages pack into watch reels. Source clips are 4K camera files, hours of them, so speed matters: where the source has frequent keyframes we decode **only the keyframes**.

Every proxy is: H.264, `yuv420p`, exactly 2 frames per second, every frame a keyframe, 512x288 for landscape or square sources and 288x512 for portrait sources (letterboxed with black, never stretched), plus one AAC mono 16 kHz audio track (silence when the source has none), with the same duration as the source.

## Public API (the tests call these)

```python
def keyframe_interval(path: str, packets: int = 240) -> float | None: ...
def build(work: str, jobs: int = 2, limit: int | None = None, force: bool = False,
          kinds: list[str] | None = None) -> dict: ...
def add_parser(subparsers) -> None: ...   # registers the "mezz" subcommand, sets func=run
def run(args) -> int: ...
```

`build()` returns a dict with integer keys `built`, `failed`, `skipped` and floats `seconds` (wall time) and `source_hours` (footage hours built in this run).

CLI: `python3 -m dailies mezz --work WORK [--jobs 2] [--limit N] [--force] [--kinds camera,unknown]`.
On success print one summary line to stdout in this shape and return 0 (return 0 even when some clips failed):

```
mezz: 3 built, 0 failed, 0 already done | 0.004 h of footage in 2.1 s (6.2x realtime)
```

## Which clips

Clips with `skip_reason IS NULL`, ordered by `id`, optionally filtered to `kinds`. A clip is **already done** when it has a `mezz` row with `error IS NULL` whose file still exists; skip those unless `force`. A clip whose `mezz` row has an error is tried again. `limit` caps how many clips are attempted in this run.

## `keyframe_interval`

Run:

```
ffprobe -v error -select_streams v:0 -show_entries packet=pts_time,flags -of csv=p=0 -read_intervals %+#<packets> <path>
```

Each line is `pts_time,flags`; a keyframe has `K` in flags. With two or more keyframes return `(last keyframe time - first keyframe time) / (number of keyframes - 1)`. With fewer than two, or on any error, return `None`.

## Building one proxy

Method: `keyframes` when `keyframe_interval` is not None and is at most 1.2 seconds, otherwise `full`.

The ffmpeg command (argument list, no shell). Parts in `[...]` are conditional:

```
ffmpeg -hide_banner -loglevel error -y
  [-hwaccel videotoolbox]            only on macOS (sys.platform == "darwin"), first attempt
  [-discard:v nokey]                 only for the keyframes method; must come before -i
  -i <source>
  [-f lavfi -i anullsrc=r=16000:cl=mono]    only when the clip has no audio
  -vf fps=2,scale=<W>:<H>:force_original_aspect_ratio=decrease,pad=<W>:<H>:(ow-iw)/2:(oh-ih)/2:black,setsar=1,tpad=stop_mode=clone:stop_duration=3,format=yuv420p
  -map 0:v:0 -map <0:a:0 or 1:a:0>
  -t <source duration, 3 decimals>
  -c:v libx264 -preset veryfast -crf 26 -g 1 -r 2
  -c:a aac -ac 1 -ar 16000 -b:a 32k
  -movflags +faststart
  <output>.part.mp4
```

`<W>x<H>` is 288x512 when the clip's display height is greater than its display width (the `clips` row already holds display size), else 512x288. ffmpeg applies rotation metadata by itself; do not add a transpose filter.

Attempts, in order, stopping at the first that succeeds: the chosen method with hardware decode (macOS only), the chosen method without `-hwaccel`, then, if the method was `keyframes`, the `full` method with and without `-hwaccel`. Record the method that actually succeeded.

An attempt succeeds when ffmpeg exits 0, the output probes cleanly, and its duration is within `max(0.3, 1% of the source duration)` seconds of the source duration. On success rename `<output>.part.mp4` to the final path with `os.replace`. Give each ffmpeg call a timeout of `max(600, 2 x duration)` seconds. Always delete a leftover `.part.mp4`.

Output path: `<abs work>/mezz/<id // 1000 as 3 digits>/<id as 6 digits>.mp4`, for example `mezz/004/004217.mp4`.

Write one `mezz` row per attempted clip (`INSERT OR REPLACE`): on success `path`, `width`, `height`, `fps` (2.0), `duration` and `size` of the proxy, `method`, `seconds` (wall time for this clip), `error` NULL, `built_at`. On failure `path` NULL, `error` = the last 300 characters of the last ffmpeg stderr (or a short reason such as `source missing`), and the clip counts as `failed`. A missing source file is a failure, not a crash.

## Implementation notes

- Run clips in a `concurrent.futures.ThreadPoolExecutor(jobs)`. Do every SQLite read and write from the main thread; workers only run ffmpeg/ffprobe and return a result dict.
- Write each result to the database as it arrives and commit at least every 10 clips, so an interrupted run loses almost nothing.
- Print a progress line to stderr every 20 clips: clips done / total, footage hours done, realtime speed, and an ETA.
- Standard library only. Never write outside the work directory. Never modify a source file.

## Done means

Run this and make every test pass. Do not edit the tests.

```
python3 -m unittest discover -s tests -p "test_mezz.py" -v
```

Then commit only your file:

```
git add dailies/mezz.py
git commit --author="Muse Code (muse-ember-1.0) <muse-code@invalid>" -m "B2 mezz: keyframe-only watch proxies, resumable"
```

If the commit fails because of `index.lock`, wait 3 seconds and try again (up to 5 times).

Never edit any other file. If you believe a test, `db.py` or the spec is wrong, stop and report it. The first line of your final answer must be `STATUS: COMMITTED <hash>` or `STATUS: BLOCKED <reason>`, followed by at most 8 lines. Never claim a result you did not run.
