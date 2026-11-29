# Review notes, build round 2 (Nov 29, Opus 5.5 director)

Briefs B11 to B16. Every module was written by Muse Code on `muse-ember-1.0` from a brief and acceptance tests written first; the director reviewed each diff and ran the whole suite after each step.

## What the tests caught before any spend

- **Two processes could overspend the cap.** The governor checked the totals and inserted the reservation in two steps. With the page and a terminal sharing one work directory, six processes racing against a cap with room for ten reservations got twelve. `test_processes_cannot_overspend` reproduced it on the old code; `test_check_and_insert_is_one_transaction` makes it deterministic. B12 moved the check and the insert into one `BEGIN IMMEDIATE` transaction.
- **A second process wiped the first one's in-flight reservations.** On start-up the governor turned every `reserved` row into `unknown`. B12 now converts only rows older than 15 minutes; younger ones keep counting.
- **Scope vs duplicates.** Scan's dedupe makes the lowest path the original. When a client copy of a file sorts before the owner's own copy, the own copy was marked `duplicate` and would never be watched. B11 deduplicates among in-scope clips only, and `cli.py` re-applies the scope after every scan, because scan's dedupe would otherwise undo it.

## Decisions

- **B15 (`serve.py`) was committed by the director, unchanged.** Muse Code wrote the whole server in session B15, but its sandbox refused to bind a socket on 127.0.0.1, so it could not run `tests/test_serve.py` and, as the brief says, did not commit untested code. A follow-up session with the sandbox network opened was not allowed, so the director ran the tests outside the sandbox (16 of 16 pass on the first try) and committed Muse's file as written, with Muse as author and the reason in the commit message. Brief B15b was written but never run.
- **Rehearsal directory.** The bake-off set's reels 11–14 belong to the cache-lifetime probe that was still running (follow-ups at 30, 60, 120 and 180 minutes). Watching them again would refresh their cache and spoil the measurement, so rehearsals use `/Volumes/NINJVP/_dailies_rehearsal`: a copy of the bake-off catalog without reels 12–14 and with an empty ledger, sharing the same media files. Its spend is imported like the bake-off's (`--ledger-db`).
- **Scope rules are the record.** The hand-applied scope from the planning session (`scope.json`, `scope_roots.txt` in the work directory) is now a list of rules in the catalog's `scope_rules` table; `dailies scope` lists them.

- **Three reels failed on real footage, and the check was wrong, not the reels.** `reels` built 512 of 515; the other three were rejected for a 0.13–0.20 s "duration mismatch". Re-rendering one showed the picture exactly on plan (95.000 s, 190 frames) and only the sound 0.132 s long. The burned-in clock lives on the picture, so B17 checks the video stream to 0.1 s and lets the sound run up to 0.5 s long. All 515 then built.
- **Too slow to show.** The rehearsal (`docs/review/rehearsal.md`) found a 7-shot cut took 76 s and each preview about 15 s, because the 4K HEVC originals were decoded in software. B18: hardware decoding with a software fallback (measured 4–6 times faster), previews of an answer rendered right after it is shown, and a label that fits a portrait canvas.
- **The scope became rules.** The planning session's hand-applied scope was turned into 28 include rules (dry run first: nothing newly included, nothing removed). Applying them moved 179 out-of-scope duplicates to `excluded` and brought back 2 own clips (segments of a dance video) that had been marked duplicates of byte-identical copies in an excluded folder. They were proxied and reeled: 1,145 clips, 17.25 h, 516 reels.

## Cost of this round's build

| brief | module | calls | cost |
|---|---|---|---|
| B11 | scope | 11 | $0.0195 |
| B12 | governor across processes | 13 | $0.0152 |
| B13 | cut size and label | 20 | $0.0124 |
| B14 | accuracy | 8 | $0.0167 |
| B15 | serve | 17 | $0.0408 |
| B16 | mcp | 8 | $0.0200 |
| B17 | reels picture check | 11 | $0.0140 |
| B18 | speed (cut and serve) | 38 | $0.0302 |
| | **total** | **126** | **$0.1688** |

From `trace/muse-usage.jsonl` (token counts from each session's own usage events, priced at Muse Ember's list rates). The agent demo's two Muse Code sessions ($0.0092) are counted there too, under `AGENT`.
