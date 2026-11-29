# Brief B8 — `dailies cut`

You are building one module of Dailies. Read `docs/SPEC.md`, `dailies/db.py`, `dailies/ask.py` (it writes the `answers` rows you read), `tests/helpers.py` and `tests/test_cut.py` first. Then write **`dailies/cut.py`**. That is the only file you may create or edit.

## What cut does

`ask` saves its results as an answer: a ranked list of moments, each a clip and a time in that clip. `cut` turns an answer into one playable video, a stringout, by cutting a few seconds around every moment **from the original camera files** and joining them. It makes no model calls.

## Public API (the tests call these)

```python
def plan_cut(conn, answer_id: int, *, pre: float = 1.0, post: float = 4.0, max_items: int = 20,
             only_verified: bool = False) -> list[dict]: ...
def cut(work: str, answer_id: int, out: str | None = None, *, pre: float = 1.0, post: float = 4.0,
        max_items: int = 20, only_verified: bool = False, size: str = "1920x1080",
        lut: str | None = None) -> dict: ...
def add_parser(subparsers) -> None: ...   # registers the "cut" subcommand, sets func=run
def run(args) -> int: ...
```

CLI: `python3 -m dailies cut --work WORK --answer ID [--out FILE] [--pre 1.0] [--post 4.0] [--max 20] [--only-verified] [--size 1920x1080] [--lut FILE.cube]`.
Print one line to stdout and return 0:

```
cut: 2 segments, 6.0 s -> /path/to/answer-7.mp4
```

Return 1, with a message on stderr, when the answer does not exist or nothing could be cut.

## `plan_cut`

Reads `answers.result` (JSON with a `results` list, see `ask.py`) and returns the segments to cut, as a list of dicts with keys `clip_id`, `path`, `relpath`, `start`, `end`, `text`, `rank`, `has_audio` (bool), `flat` (bool). Returns `[]` when the answer does not exist.

1. Take the results in `rank` order. Skip a result whose `verified` is `False`. With `only_verified`, keep only results whose `verified` is `True`.
2. Look the clip up in `clips` by `clip_id` (skip the result if it is not there). `path`, `relpath`, `duration` and `has_audio` come from the `clips` row, not from the answer.
3. The range: for a result of kind `clip`, `start = src_time` and `end = start + pre + post`; for any other kind, `start = src_time - pre` and `end = src_time + post`. Clamp `start` to at least 0 and `end` to at most the clip's duration. Drop ranges shorter than 1.0 second.
4. Merge: if a range overlaps, or comes within 1.0 second of, an earlier segment **of the same clip**, widen that segment to cover both and keep the earlier segment's `text` and `rank`. Keep merging until no two segments of a clip overlap.
5. Order segments by `rank` and keep the first `max_items`.
6. `flat` is true when any `logs` row of that clip lists `"flat_log"` in its `quality` JSON array.

Round `start` and `end` to 3 decimals.

## `cut`

1. `segments = plan_cut(...)`. A segment whose source file does not exist is **skipped** (remember it with reason `source missing`). A segment whose ffmpeg call fails is skipped too (reason = last 200 characters of stderr).
2. Output path: `out` if given, else `<abs work>/cuts/answer-<id>.mp4`. Intermediate files go in `<abs work>/cuts/tmp-<id>/` and are deleted at the end.
3. Each remaining segment is cut and conformed with one ffmpeg call (argument list, no shell). `W`x`H` comes from `size`, `d = end - start`:

```
ffmpeg -hide_banner -loglevel error -y
  -ss <start, 3 decimals> -t <d, 3 decimals> -i <source path>
  [-f lavfi -t <d> -i anullsrc=r=48000:cl=stereo]        only when the clip has no audio
  -vf scale=W:H:force_original_aspect_ratio=decrease,pad=W:H:(ow-iw)/2:(oh-ih)/2:black,setsar=1,fps=24000/1001[,lut3d=file=<lut>],format=yuv420p
  -map 0:v:0 -map <0:a:0 or 1:a:0>
  -t <d>
  -c:v libx264 -preset veryfast -crf 18
  -c:a aac -ar 48000 -ac 2 -b:a 160k
  <tmp dir>/seg-<index, 3 digits>.mp4
```

   The `lut3d` filter is added only when `lut` is given **and** the segment is `flat`. In the filter string, escape `\`, `:` and `'` in the LUT path with a backslash.
4. Join the segment files with the concat demuxer and stream copy: write a list file with one `file '<absolute path>'` line per segment, then
   `ffmpeg -hide_banner -loglevel error -y -f concat -safe 0 -i <list> -c copy -movflags +faststart <output>.part.mp4`, and `os.replace` it to the output path.
5. Write a sidecar next to the output, same name with `.json`: `{"answer_id", "question", "out", "duration", "segments": [...], "skipped": [...]}`. Each rendered segment keeps its plan keys plus `out_start`, the second at which it begins in the output (the running sum of earlier segment lengths, 3 decimals). Each skipped entry has `clip_id`, `relpath` and `reason`.
6. Return `{"out": path or None, "segments": number rendered, "skipped": number skipped, "duration": sum of rendered segment lengths in seconds}`. When nothing was rendered, write no output file and no sidecar and return `out = None`.

Use a timeout of 600 seconds per ffmpeg call. Never modify a source file. Never write outside the work directory except to an explicit `out` path.

## Done means

Run this and make every test pass. Do not edit the tests.

```
python3 -m unittest discover -s tests -p "test_cut.py" -v
```

Then commit only your file:

```
git add dailies/cut.py
git commit --author="Muse Code (muse-ember-1.0) <muse-code@invalid>" -m "B8 cut: turn an answer into a stringout from the camera originals"
```

If the commit fails because of `index.lock`, wait 3 seconds and try again (up to 5 times).

Never edit any other file. If you believe a test, `db.py` or the spec is wrong, stop and report it. The first line of your final answer must be `STATUS: COMMITTED <hash>` or `STATUS: BLOCKED <reason>`, followed by at most 8 lines. Never claim a result you did not run.
