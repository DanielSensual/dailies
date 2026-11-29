# Brief B13 — `cut`: a canvas that fits the answer, and an optional source label

You are changing one module of Dailies. Read `docs/SPEC.md`, `dailies/db.py`, `dailies/cut.py`, `dailies/reels.py` (only `FONT_PATHS`), `tests/helpers.py` and `tests/test_cut.py` first. Then edit **`dailies/cut.py`**. That is the only file you may edit.

## Why

Half of the footage is shot on phones, standing up. When most of an answer is portrait, a 16:9 stringout wastes two thirds of the frame on black bars. And when a cut is shown to someone, they should be able to see which file each shot came from.

Everything that works today must keep working: every existing test in `tests/test_cut.py` must still pass unchanged.

## Changes

1. **Orientation in the plan.** Every segment from `plan_cut` gets one more key, `"portrait"`: True when the clip's `height > width` (the `clips` table stores display size, already rotated). Read `width` and `height` in the same query that reads `path`, `relpath`, `duration`, `has_audio`.

2. **`auto_size(segments) -> str`**: `"1080x1920"` when strictly more than half of the segments are portrait, otherwise `"1920x1080"` (so a tie, and an empty list, are landscape).

3. **`size="auto"`** in `cut(...)`. The default of the `size` parameter becomes `"auto"`, and so does the default of the CLI's `--size`. With `"auto"`, pick the size with `auto_size` over the planned segments whose source file exists (the others are skipped anyway). Any other value is used as given (an unparsable value still falls back to `1920x1080`, as today). `cut()` returns one more key, `"size"`: the `WxH` string actually used (also when nothing could be cut).

4. **`label: bool = False`** in `cut(...)`, CLI flag `--label`. When true, burn a small label into the lower-left corner of every segment:
   - `label_text(segment) -> str`: the base name of the segment's `relpath`, two spaces, then the segment's `start` in the source as `MM:SS` (whole seconds, rounded down), or `H:MM:SS` from one hour. Examples: `{"relpath": "trip/DANIEL_0042.MP4", "start": 75.4}` → `"DANIEL_0042.MP4  01:15"`; `{"relpath": "long.mov", "start": 3725.0}` → `"long.mov  1:02:05"`.
   - Write each label to a text file in the cut's temporary folder (`label-<NNN>.txt`, NNN = the segment index, 3 digits) and draw it with `textfile=` so the file name never needs escaping inside the filter:
     `drawtext=fontfile=<font>:textfile=<path>:x=24:y=h-th-24:fontsize=<round(H/30)>:fontcolor=white:box=1:boxcolor=black@0.6:boxborderw=10`
     where `<font>` is the first path in `reels.FONT_PATHS` that exists (import it from `dailies.reels`) and `H` is the output height. If no font file exists, use `font=monospace` instead of `fontfile=...`. Escape both paths with the existing `_escape_lut` helper.
   - Insert the drawtext filter after the optional `lut3d` and before `format=yuv420p`, so the label itself is never graded.

5. **Sidecar.** The JSON sidecar gets two more keys: `"size"` (the `WxH` used) and `"label"` (bool).

6. **CLI.** `--size` default `auto`; add `--label` (store_true). The printed line stays `cut: <n> segments, <duration> s -> <out>`.

## Done means

Run this and make every test pass. Do not edit the tests.

```
python3 -m unittest discover -s tests -p "test_cut.py" -v
```

Then commit only your file (the `-- dailies/cut.py` at the end matters: another session may share the index):

```
git add dailies/cut.py
git commit --author="Muse Code (muse-ember-1.0) <muse-code@invalid>" -m "B13 cut: portrait canvas when most of the answer is portrait; optional source label" -- dailies/cut.py
```

If the commit fails because of `index.lock`, wait 3 seconds and try again (up to 5 times).

Never edit any other file. Never make a network call. If you believe a test, `db.py` or the spec is wrong, stop and report it. The first line of your final answer must be `STATUS: COMMITTED <hash>` or `STATUS: BLOCKED <reason>`, followed by at most 8 lines. Never claim a result you did not run.
