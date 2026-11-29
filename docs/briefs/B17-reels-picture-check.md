# Brief B17 — `reels`: check the picture, not the padded sound

You are changing one module of Dailies. Read `docs/SPEC.md`, `dailies/db.py`, `dailies/reels.py` and `tests/test_reels.py` first. Then edit **`dailies/reels.py`**. That is the only file you may edit.

## The problem, found on the real archive

`dailies reels` built 512 of 515 reels. The other three failed with `duration mismatch: 163.700 vs 163.500` (and 95.132 vs 95.000, 145.190 vs 145.000). Re-rendering one of them showed the **video stream is exactly on plan** (95.000 s, 190 frames) and only the **audio stream runs 0.132 s long**. The check reads the file's overall (`format`) duration, which is the longer of the two, so it rejected reels whose picture is perfect. The burned-in reel clock lives on the picture, and every timecode Ember returns is read off that clock, so the picture is what has to match the plan. A sound track that runs a fraction of a second past the last frame does no harm.

## Change

1. Add `duration_ok(video: float | None, audio: float | None, planned: float) -> bool`: False when `video` is None; otherwise True only when `abs(video - planned) <= 0.1` and, if `audio` is not None, `abs(audio - planned) <= 0.5`.
2. Replace the duration check after rendering: probe the rendered part file's **video stream** duration and **audio stream** duration separately (one `ffprobe -v error -show_entries stream=codec_type,duration -of json <file>` call; a stream whose duration is missing counts as None), and accept the reel when `duration_ok(video, audio, planned)` is true. If probing fails or there is no video stream, keep today's `output does not probe cleanly` error. When the check fails, the error text becomes `duration mismatch: video <v> audio <a> vs <planned>` (three decimals; `none` for a missing audio duration).
3. Nothing else changes: same plan, same ffmpeg command, same file names, same rows.

## Done means

Run this and make every test pass. Do not edit the tests.

```
python3 -m unittest discover -s tests -p "test_reels.py" -v
```

Then commit only your file (the `-- dailies/reels.py` at the end matters: another session may share the index):

```
git add dailies/reels.py
git commit --author="Muse Code (muse-ember-1.0) <muse-code@invalid>" -m "B17 reels: check the picture against the plan; let padded sound run a little long" -- dailies/reels.py
```

If the commit fails because of `index.lock`, wait 3 seconds and try again (up to 5 times).

Never edit any other file. Never make a network call. If you believe a test, `db.py` or the spec is wrong, stop and report it. The first line of your final answer must be `STATUS: COMMITTED <hash>` or `STATUS: BLOCKED <reason>`, followed by at most 8 lines. Never claim a result you did not run.
