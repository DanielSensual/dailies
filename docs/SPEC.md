# Dailies — specification

## Ground rules for all code

- Python 3.10+, **standard library only**. No third-party packages, ever.
- `ffmpeg` and `ffprobe` are on `PATH`; call them with `subprocess` and argument lists (never `shell=True`).
- Every stage is **resumable and idempotent**: running it twice does no extra work and never duplicates rows.
- Every stage works from one **work directory** (`--work`). It holds `catalog.sqlite` and every file Dailies creates. Dailies never writes anywhere else and never modifies, moves or deletes source footage.
- All state lives in SQLite through `dailies/db.py`. Do not create other state files.
- Each module exposes `add_parser(subparsers)` and `run(args) -> int` for the CLI, plus plain Python functions that the tests call directly.
- Print short progress lines to stderr. Print the final summary to stdout.
- Exit code 0 on success, 1 on failure. One bad clip is recorded as an error on that clip and never stops the run.
- Tests use `unittest` and the helpers in `tests/helpers.py`. Run all tests with `python3 -m unittest discover -s tests -v`.

## Pipeline

```
scan   -> clips table (one row per video file found)
mezz   -> one small proxy per clip ("mezzanine"): 512x288 or 288x512, 2 fps, all-intra, mono 16 kHz audio
reels  -> mezzanines packed into ~3 minute watch reels with a burned-in reel clock, plus a manifest
watch  -> Muse Ember watches each reel and returns a structured log (later brief)
```

## Work directory layout

```
<work>/catalog.sqlite
<work>/mezz/<id // 1000, 3 digits>/<id, 6 digits>.mp4      e.g. mezz/004/004217.mp4
<work>/reels/<reel id, 5 digits>.mp4                        (later brief)
```

## Tables

Defined in `dailies/db.py`; that file is the source of truth.

### clips

| column | meaning |
|---|---|
| id | integer primary key, stable across re-scans for an unchanged path |
| path | absolute path, unique |
| root | the scan root it was found under (absolute) |
| relpath | path relative to root |
| size, mtime | from `os.stat` |
| content_key | `"<size>:<sha1 hex of first 256 KiB + last 256 KiB>"` |
| dup_of | id of the first clip (lowest path, sorted) with the same content_key, else NULL |
| duration | seconds (float) |
| width, height | **display** size, after applying rotation |
| rotation | 0, 90, 180 or 270 |
| fps | average frame rate (float) |
| vcodec, acodec | codec names from ffprobe; acodec NULL when there is no audio |
| has_audio | 1 or 0 |
| created | `creation_time` tag if present, else NULL |
| make, model | camera tags if present, else NULL |
| kind | `camera`, `screen`, `graphics` or `unknown` |
| skip_reason | NULL = usable. Otherwise one of `duplicate`, `too_short`, `unreadable`, `graphics`, `excluded` |
| probed_at | ISO timestamp |

### mezz

| column | meaning |
|---|---|
| clip_id | primary key, references clips.id |
| path | absolute path of the proxy, NULL on error |
| width, height, fps, duration, size | of the proxy file |
| method | `keyframes` or `full` |
| seconds | wall time the build took |
| error | NULL on success, else a short message |
| built_at | ISO timestamp |

## Scope (brief B11)

The owner of the footage decides what Muse Ember may watch. Rules live in `scope_rules` (`action` = `include` or `exclude`, `pattern` = an absolute file or folder path, or a glob). The last matching rule decides; with at least one include rule the scope is an allowlist. `dailies scope` applies the rules: a clip outside the scope gets `skip_reason = 'excluded'`, duplicates are resolved among in-scope clips only (an own copy is watched even when a client copy of the same file sorts first), and a reel that holds an excluded clip is removed before it can be uploaded. `cli.py` re-applies the rules after every successful `scan`.

### labels

A small hand-checked sample of Ember's claims (`sample` name, `claim` = `summary`, `moment` or `quote`, the clip, the time, the text exactly as logged) and the owner's `verdict` (`right`, `off_time` or `wrong`). Used to publish precision.
