# Brief B1 — `dailies scan`

You are building one module of Dailies. Read `docs/SPEC.md`, `dailies/db.py`, `dailies/cli.py`, `tests/helpers.py` and `tests/test_scan.py` first. Then write **`dailies/scan.py`**. That is the only file you may create or edit.

## What scan does

Walk one or more footage folders, find every video file, probe it with `ffprobe`, and record one row per file in the `clips` table. It never modifies footage.

## Public API (the tests call these)

```python
def scan(roots: list[str], work: str, min_bytes: int = 1_048_576,
         exclude: list[str] | None = None, jobs: int = 8) -> dict: ...
def add_parser(subparsers) -> None: ...   # registers the "scan" subcommand, sets func=run
def run(args) -> int: ...
```

`scan()` returns a dict with integer keys `found`, `new`, `updated`, `unchanged`, `usable`, `duplicates` and float `hours`:

- `found`: video files seen in this run. `new` / `updated` / `unchanged`: how each was handled.
- `usable`: rows in the whole table with `skip_reason IS NULL`. `duplicates`: rows with `skip_reason = 'duplicate'`.
- `hours`: total duration of usable rows, in hours.

CLI: `python3 -m dailies scan ROOT [ROOT ...] --work WORK [--min-size-mb 1.0] [--exclude GLOB ...] [--jobs 8]`.
`--min-size-mb` is a float in MiB. On success print one summary line to stdout in exactly this shape and return 0:

```
scan: 8 clips (8 new, 0 updated, 0 unchanged) | usable 5 | duplicates 1 | 0.00 h
```

## Rules for finding files

- A video file has one of these extensions, case-insensitive: `.mp4 .mov .m4v .mxf .mts .m2ts .avi .mkv`.
- Skip any file or directory whose name starts with `.` (this covers macOS `._name` sidecar files).
- Never descend into a directory whose name ends with `.app`, `.framework`, `.photoslibrary` or `.fcpcache`, or is named `$RECYCLE.BIN`, `System Volume Information` or `node_modules`.
- Never descend into a directory that contains a file named `.dailies-skip`.
- Never descend into the work directory itself (compare absolute real paths).
- Skip files smaller than `min_bytes`.
- `exclude` is a list of `fnmatch` patterns matched case-insensitively against the path relative to the root, with `/` separators. Example: `b/*` skips everything under `b/`.
- Process files in sorted path order so results are deterministic.

## Rules for each file

- `path` is the absolute path, `root` the absolute root, `relpath` the path relative to root with `/` separators.
- If a row with this `path` exists and `size` and `mtime` are unchanged, do not probe again (count as `unchanged`). If they changed, probe again and update the same row, keeping its `id` (count as `updated`). Otherwise insert (count as `new`).
- `content_key` = `"<size>:<sha1 hex>"` where the sha1 covers the first 256 KiB followed by the last 256 KiB of the file (for files smaller than 512 KiB, hash the whole file once).
- Probe with `ffprobe -v error -print_format json -show_format -show_streams <path>`. Use the first video stream.
  - `duration`: `format.duration`, falling back to the video stream's `duration`.
  - `rotation`: from the stream's `side_data_list` entry that has a `rotation` field, else `tags.rotate`, else 0. Normalise with `int(round(value)) % 360`.
  - `width`, `height`: the **display** size. Swap the coded width and height when rotation is 90 or 270.
  - `fps`: `avg_frame_rate` as a float (`"30000/1001"` -> 29.97; `"0/0"` -> 0.0).
  - `vcodec`: video `codec_name`. `acodec`: first audio stream's `codec_name` or NULL. `has_audio`: 1 or 0.
  - `created`: `format.tags.creation_time` if present. `make` / `model`: `format.tags` keys `make`/`model` or `com.apple.quicktime.make`/`com.apple.quicktime.model` if present.
- If ffprobe fails, returns no video stream, or gives no duration: store the row with `skip_reason = 'unreadable'` and the media columns NULL (`has_audio` 0, `rotation` 0).
- `kind`, first match wins:
  1. `graphics` when `vcodec` is one of `qtrle`, `png`, `gif`, `apng`, or the video `pix_fmt` contains an alpha channel (starts with `yuva`, `rgba`, `argb`, `bgra`, `abgr`, `gbrap`). Also set `skip_reason = 'graphics'`.
  2. `screen` when the file name, lower-cased, starts with `screen recording` or `screenrecording`, or any parent directory name lower-cased is `screen-recordings` or `screen recordings`.
  3. `camera` when `make` or `model` is set, or the file name matches (case-insensitive) `^(C\d{4}|DJI_\d+|IMG_\d+|MVI_\d+|DSC_?\d+|GX\d+|GH\d+|GOPR\d+|[A-Z]+\d{8}_\d+)\.[a-z0-9]+$`, or any parent directory name lower-cased is `m4root`, `dcim`, `clip` or `private`.
  4. otherwise `unknown`.
- `skip_reason = 'too_short'` when the duration is under 1.0 second.

## Duplicates (after all files are processed)

For every `content_key` shared by more than one readable row: sort those rows by `path`; the first is the original. Every other row gets `dup_of = <original id>` and, if its `skip_reason` is NULL, `skip_reason = 'duplicate'`. A row that is no longer a duplicate gets `dup_of = NULL` and loses a `'duplicate'` skip_reason.

## Implementation notes

- Probe and hash in a `concurrent.futures.ThreadPoolExecutor(jobs)`; do every SQLite write from the main thread.
- Commit in batches so a large scan survives an interruption.
- Print a progress line to stderr about every 200 files.
- Standard library only.

## Done means

Run this and make every test pass. Do not edit the tests.

```
python3 -m unittest discover -s tests -p "test_scan.py" -v
```

Then commit only your file:

```
git add dailies/scan.py
git commit --author="Muse Code (muse-ember-1.0) <muse-code@invalid>" -m "B1 scan: catalog every clip with ffprobe, dedupe by content key"
```

If the commit fails because of `index.lock`, wait 3 seconds and try again (up to 5 times).

Never edit any other file. If you believe a test, `db.py` or the spec is wrong, stop and report it. The first line of your final answer must be `STATUS: COMMITTED <hash>` or `STATUS: BLOCKED <reason>`, followed by at most 8 lines. Never claim a result you did not run.
