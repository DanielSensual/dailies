# Brief B2b — two fixes to `dailies mezz` found on real footage

Read `docs/briefs/B2-mezz.md`, `dailies/mezz.py` and `tests/test_mezz.py`. Edit only **`dailies/mezz.py`**.

The first real run built 1,108 proxies and failed on 2 clips. Both failures are bugs in our rules, not in the clips.

## Fix 1 — an audio track that cannot be read

One 18-minute file has an audio stream that yields no packets, so ffmpeg stops with "Nothing was written into output file, because at least one of its streams received no packets". Every attempt failed the same way.

New rule: after the existing attempts have all failed for a clip **that has audio**, run the same list of attempts once more with a silent track in place of the source audio, exactly as for a clip with no audio (`-f lavfi -i anullsrc=r=16000:cl=mono` and `-map 1:a:0`). The first success wins. A clip with no audio is unchanged.

## Fix 2 — the duration check was too strict

A proxy runs at 2 frames per second, so its last frame can end up to half a second after the source ends. The check `max(0.3, 1% of duration)` rejected a correct 27.5 s proxy of a 27.101 s clip.

Add a public function and use it for the check:

```python
def duration_ok(proxy_duration: float, source_duration: float) -> bool:
    """True when the proxy's duration is within max(0.6 s, 1% of the source) of the source."""
```

## Done means

```
python3 -m unittest discover -s tests -p "test_mezz.py" -v
```

All tests pass, including the two new ones (`test_unreadable_audio_falls_back_to_silence`, `test_duration_tolerance`). Do not edit the tests. Then:

```
git add dailies/mezz.py
git commit --author="Muse Code (muse-ember-1.0) <muse-code@invalid>" -m "B2b mezz: fall back to silent audio, allow a half-second-long proxy"
```

If the commit fails because of `index.lock`, wait 3 seconds and try again (up to 5 times). Never edit any other file. The first line of your final answer must be `STATUS: COMMITTED <hash>` or `STATUS: BLOCKED <reason>`, followed by at most 6 lines. Never claim a result you did not run.
