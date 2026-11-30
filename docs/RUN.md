# The recorded run

The first full watch of the real archive happens once, on camera, because re-staging it costs money and the video is built around it. This is the checklist. Everything before step 8 is free.

Work directory: `/Volumes/NINJVP/_dailies`. Repository: `~/Projects/dailies`. Every command below runs from the repository.

## 0. The day before

- [ ] All tests pass: `python3 -m unittest discover -s tests` (155 tests, about two minutes, no network).
- [ ] The rehearsal on `/Volumes/NINJVP/_dailies_rehearsal` went through: page, watch, ask, cut, receipt (see `docs/review/rehearsal.md`).
- [ ] Both drives plugged in and mounted: `NINJVP` and `Extreme SSD`. The scope includes folders on both and in `~/Movies`.

## 1. Before recording (about 15 minutes, free)

1. Close everything heavy. No other ffmpeg job, no dev server, no browser automation. Keep the Mac awake: every long command below already runs under `caffeinate -i`. Port 8790 must be free: `lsof -nP -iTCP:8790 -sTCP:LISTEN` should print nothing. If it shows the rehearsal page (`dailies serve --work /Volumes/NINJVP/_dailies_rehearsal`), stop it with `kill <PID>`.
2. Load the key into this terminal only:

   ```bash
   set -a; . ~/.config/ghostai/meta-api.env; set +a
   ```

3. Bring every cent spent outside the main work directory into its ledger, so the $9 hard stop counts all of it:

   ```bash
   python3 tools/muse_usage.py && python3 tools/import_external.py --work /Volumes/NINJVP/_dailies --calibration trace/calibration.jsonl --muse trace/muse-usage.jsonl --ledger-db /Volumes/NINJVP/_dailies_bakeoff/catalog.sqlite --ledger-db /Volumes/NINJVP/_dailies_rehearsal/catalog.sqlite --usage-jsonl trace/probes/cache_ttl.jsonl --usage-jsonl trace/probes/cache_ttl_continuation.jsonl
   ```

   After the run, the demo set is a copy of this catalog (`/Volumes/NINJVP/_dailies_demo`). Add `--ledger-db "/Volumes/NINJVP/_dailies_demo/catalog.sqlite@2026-11-30T19:39:00Z"` so only what was spent there after the copy is counted.

   The last line reads `ledger total $X of $9.00`. Open dev.meta.ai → Usage, filter to Muse Ember: the two numbers should agree to within a cent (the Usage page can lag by some minutes). If they disagree by more, stop and find out why before spending anything.

4. Check what Ember is allowed to see:

   ```bash
   python3 -m dailies scope --work /Volumes/NINJVP/_dailies
   ```

   Only own footage may be listed. Anything else: `--exclude <folder>` it now, never during the run.

5. Check the reels are all built: `python3 -m dailies reels --work /Volumes/NINJVP/_dailies --jobs 3 --kinds camera,unknown` should report nothing left to build.

6. Start the page and leave it running in its own terminal:

   ```bash
   caffeinate -i python3 -m dailies serve --work /Volumes/NINJVP/_dailies --port 8790
   ```

   (Port 8790 because an older `http.server` on this Mac already holds the default 8765.)

7. Open `http://127.0.0.1:8790/` in Chrome, once, and wait until every tile shows a dim picture (the first visit renders about 1,200 stills, two at a time; a few minutes). Then reload. Full screen (`⌃⌘F`), hide the bookmarks bar, zoom 100%.

## 2. Recording

8. Start the screen recording (whole screen, 1080p or more, 30 fps). Say the opening line on camera if you record yourself at the same time.
9. Click **Start watching**. From here the page shows:
   - tiles in amber while their reel is being watched (eight reels at a time), lighting up in colour as each reel's log comes back;
   - the clock in the top right corner (real time, so the cut can't be accused of faking it);
   - the meter climbing in tenths of a cent, with the price per hour of footage under it once the first reels are in;
   - the last lines Ember wrote, along the bottom.
10. What to expect, from the bake-off (3–7 seconds per three-minute reel, about $0.002 per reel with the spoken-lines pass): **515 reels, 17 hours of footage, roughly 15 to 25 minutes, roughly $0.70 to $1.30.** Treat these as estimates; the real numbers are what the receipt says afterwards.
11. When to stop early: press **Stop** if the meter passes **$3.00**, or if more than one tile in twenty turns red (failed reels), or if the Mac starts to struggle. Reels already in flight finish and are paid for; nothing else starts. The governor refuses everything past $9.00 on its own regardless.
12. When the last reel lands the receipt slides in by itself. Keep recording for five seconds on it.

## 3. Right after (free unless noted)

13. Stop the recording. Save it somewhere safe before anything else.
14. Export the public trace and the receipt page:

   ```bash
   python3 -m dailies receipt --work /Volumes/NINJVP/_dailies --html trace/receipt.html --trace trace/ledger.jsonl
   ```

15. Failed or invalid reels, if any: `python3 -m dailies watch --work /Volumes/NINJVP/_dailies --retry-invalid` picks them up (a few cents at most). Not on camera.
16. Questions for the video (each about a tenth of a cent; the page shows the price). Ask them in the page while recording again. Good ones are things only the footage can answer: something said ("what he says about the pool party"), something seen ("two people dancing on a road", "the fish being released"), a feeling ("the moment everyone laughs"). Then **Cut these** on the best answer: the cut comes from the camera originals, portrait or landscape to match.

    No need to rush 16–18. In a probe (one reel per interval), follow-ups sent between 30 minutes and three hours after a reel's watch were still about 97 percent cached. Past three hours is unmeasured: if the cache has gone, "look again" costs several times more, and the page shows that price before anything is spent.

17. "Look again" (re-watch) once on camera: the page shows the price before anything is spent. Keep it to one question; it puts the question to every reel.
18. The agent: see `docs/AGENT.md` for the one-line request and the command (Muse Code on Muse Ember with the Dailies tools; capped at five cents of tool spend).
19. Accuracy (about 20 minutes of your time): `python3 -m dailies accuracy --work /Volumes/NINJVP/_dailies --sample 40`, then **Check Ember** in the page: watch each claim's clip and press 1 (right), 2 (right thing, wrong time) or 3 (wrong). `python3 -m dailies accuracy --work /Volumes/NINJVP/_dailies` prints the numbers for the README.
20. Re-run step 3's import, then the receipt again, and take the Usage page screenshot for the submission (filter: Muse Ember, Nov 23 – Dec 2).
