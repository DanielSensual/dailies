# Brief B3 — `dailies reels`

You are building one module of Dailies. Read `docs/SPEC.md`, `dailies/db.py`, `dailies/mezz.py`, `tests/helpers.py` and `tests/test_reels.py` first. Then write **`dailies/reels.py`**. That is the only file you may create or edit.

## What reels does

A drive holds thousands of clips, most only a few seconds long. Sending each one to the model separately would waste requests. `reels` packs the per-clip proxies from `mezz` into **watch reels** of up to three minutes, burns a running clock into the corner, and records exactly which clip is on screen at every moment. The model later reads that clock off the picture, and `locate()` turns the clock time back into a clip and a position in that clip.

Two steps: **plan** (decide which clip goes where; database only) and **render** (make the video files).

## Public API (the tests call these)

```python
def plan(work: str, reel_len: float = 180.0, max_items: int = 40, kinds: list[str] | None = None) -> int: ...
def build(work: str, reel_len: float = 180.0, max_items: int = 40, jobs: int = 2,
          limit: int | None = None, force: bool = False, kinds: list[str] | None = None) -> dict: ...
def locate(conn, reel_id: int, t: float) -> dict | None: ...
def add_parser(subparsers) -> None: ...   # registers the "reels" subcommand, sets func=run
def run(args) -> int: ...
```

CLI: `python3 -m dailies reels --work WORK [--reel-len 180] [--max-items 40] [--jobs 2] [--limit N] [--force] [--kinds camera,unknown]`.
Print one summary line to stdout in this shape and return 0 (also when some reels failed):

```
reels: 5 planned, 5 built, 0 failed, 0 already done | 0.006 h of reels in 1.9 s
```

## plan()

Returns the number of **new** reels it created. All inserts happen in one transaction.

1. Candidates: clips with `skip_reason IS NULL` that have a `mezz` row with `error IS NULL` and a non-NULL `path`, that are **not already in `reel_items`**, optionally filtered to `kinds`. A clip that is already in a reel is never planned again, and existing reels are never changed. This keeps reels stable forever.
2. Order candidates by `(clips.root, directory of clips.path, natural key of the file name, clips.id)`. The natural key splits the lower-cased file name into digit and non-digit runs and compares digit runs as integers, so `c2.mp4` sorts before `c10.mp4`.
3. For each clip:
   - `orientation` is `portrait` when `clips.height > clips.width`, else `landscape`.
   - `frames = max(2, round(mezz.duration * 2))` (proxies run at 2 frames per second), so the clip lasts `frames / 2` seconds.
   - If `frames / 2 <= reel_len` the clip is one **segment** covering source seconds `0` to `frames / 2`.
   - Otherwise split it into `k = ceil((frames / 2) / reel_len)` segments at frame boundaries `round(i * frames / k)` for `i = 0..k`. Segment `i` covers source seconds `boundary[i] / 2` to `boundary[i+1] / 2`.
4. Packing. Keep at most one **open reel per orientation**. When a clip's directory differs from the previous clip's directory, close every open reel. For each segment: if the open reel of that orientation exists, and `its duration + segment duration <= reel_len`, and it has fewer than `max_items` items, append the segment to it. Otherwise close that reel and open a new one with this segment. A reel gets its `id` when it is opened (insert the `reels` row at that moment), so ids follow opening order.
5. Each item stores `seq` (0-based), `clip_id`, `reel_start`, `reel_end` (seconds on the reel clock, cumulative) and `src_start`, `src_end` (seconds in the clip). Each reel stores `orientation`, `group_dir` (the absolute directory its clips live in), `duration` (sum of its items) and `n_items`. `path`, `size`, `error` and `built_at` stay NULL until rendering.

## build()

Calls `plan()` first, then renders. Returns a dict with integer keys `planned` (new reels from this call's plan), `built`, `failed`, `skipped` and floats `seconds` (wall time) and `reel_hours` (hours of reels rendered in this run).

A reel is **already done** when `error IS NULL`, `path` is set and the file exists; count it as `skipped` unless `force`. Reels with an error are tried again. `limit` caps how many reels are rendered in this run (lowest ids first).

### Rendering one reel

One ffmpeg command per reel (argument list, no shell). For item `i` with `n = round((reel_end - reel_start) * 2)` frames and `d = n / 2` seconds:

```
ffmpeg -hide_banner -loglevel error -y
  -ss <src_start, 3 decimals> -t <d + 1.0, 3 decimals> -i <proxy path of item 0>
  -ss ...                      -t ...                   -i <proxy path of item 1>
  ...
  -filter_complex <graph>
  -map [ov] -map [ca]
  -c:v libx264 -preset veryfast -crf 28 -g 20 -r 2 -pix_fmt yuv420p
  -c:a aac -ac 1 -ar 16000 -b:a 32k
  -movflags +faststart
  <output>.part.mp4
```

The filter graph is these chains joined with `;` (`W`x`H` is 512x288 for landscape, 288x512 for portrait):

```
[i:v]fps=2,scale=W:H,setsar=1,tpad=stop_mode=clone:stop_duration=2,trim=end_frame=n,setpts=PTS-STARTPTS,format=yuv420p[v<i>]
[i:a]aresample=16000,aformat=channel_layouts=mono,apad,atrim=end_sample=<int(d * 16000)>,asetpts=PTS-STARTPTS[a<i>]
        ... one pair per item ...
[v0][a0][v1][a1]...concat=n=<number of items>:v=1:a=1[cv][ca]
[cv]<drawtext>[ov]
```

The `drawtext` filter burns `R<reel id, 5 digits> <MM:SS>` into the top-left corner. Build the string in Python **exactly** like this (the escaping is correct and tested; do not change it):

```python
draw = ("drawtext=%stext='R%05d %%{pts\\:gmtime\\:0\\:%%M\\\\\\:%%S}'"
        ":x=6:y=5:fontsize=20:fontcolor=white:box=1:boxcolor=black@0.9:boxborderw=6") % (font_part, reel_id)
```

`font_part` is `"fontfile=<path>:"` for the first of these files that exists, else `"font=monospace:"`:
`/System/Library/Fonts/Menlo.ttc`, `/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf`, `/usr/share/fonts/dejavu/DejaVuSansMono-Bold.ttf`.

Output path: `<abs work>/reels/<reel id as 5 digits>.mp4`. Write to `<output>.part.mp4`, and only after ffmpeg exits 0 and the output's duration is within 0.1 s of the reel's planned duration, rename it with `os.replace` and store `path`, `size`, `built_at` and `error = NULL`. On any failure store `path = NULL` and `error` (the last 300 characters of ffmpeg's stderr, or a short reason such as `missing proxy for clip 12`), remove the `.part.mp4`, and carry on with the other reels. Check that every item's proxy file exists before running ffmpeg. Use a timeout of 600 seconds per ffmpeg call.

## locate(conn, reel_id, t)

Maps a reel clock time to the clip on screen. Returns `{"clip_id", "seq", "src_time", "reel_start", "reel_end"}` for the item with `reel_start <= t < reel_end`, where `src_time = src_start + (t - reel_start)`. If `t` is at or up to 1.0 second past the end of the reel's last item, return the last item with `src_time = src_end`. Return `None` for a negative `t`, a later `t`, or an unknown reel.

## Implementation notes

- Render reels in a `concurrent.futures.ThreadPoolExecutor(jobs)`. Do every SQLite read and write from the main thread; workers get plain dicts and return plain dicts.
- Commit after each rendered reel. Print a progress line to stderr every 20 reels.
- Standard library only. Never write outside the work directory.

## Done means

Run this and make every test pass. Do not edit the tests.

```
python3 -m unittest discover -s tests -p "test_reels.py" -v
```

Then commit only your file:

```
git add dailies/reels.py
git commit --author="Muse Code (muse-ember-1.0) <muse-code@invalid>" -m "B3 reels: pack proxies into slated watch reels with a manifest"
```

If the commit fails because of `index.lock`, wait 3 seconds and try again (up to 5 times).

Never edit any other file. If you believe a test, `db.py` or the spec is wrong, stop and report it. The first line of your final answer must be `STATUS: COMMITTED <hash>` or `STATUS: BLOCKED <reason>`, followed by at most 8 lines. Never claim a result you did not run.
