# Dailies

> Nobody watches their dailies anymore. Ember does.

Dailies points [Muse Ember](https://dev.meta.ai/docs/muse-ember) at a drive full of footage. It watches and listens to every clip, writes a timecoded log, and from then on the footage answers questions, cuts its own reels, and works as a tool for other agents.

Built for the Muse Ember Hackathon (Nov 23 – Dec 2, 2026): one person, ten dollars of Meta Model API credit.

**Status:** the full run happened on Nov 30, screen-recorded: 19.4 hours of footage watched in 20 minutes for $0.89 (below). Numbers marked *rehearsal* come from an earlier 16-reel test set.

## The problem

Storage got cheap, so people who shoot video keep everything. Attention did not get cheap, so nobody looks at it again. The main drive this was built on holds 5,052 video files, 78 hours, most of it client work. Add the owner's folders on a second drive and a laptop, and 1,275 distinct clips, 19.4 hours, are their own footage: dance nights, talks, trips, music videos, a cooking show. Only those are watched; Dailies is told never to touch the rest. Finding one shot in it meant scrubbing by hand.

Muse Ember reads video and audio natively for $0.10 per million input tokens. At that price it is cheaper to have every clip watched than to keep paying for the hours lost looking for it.

## What it does

```
dailies scan     DRIVE --work W          find every video file, probe it, dedupe          free, local
dailies scope    --work W --include DIR  decide what Ember may see (the rest is excluded)  free, local
dailies mezz     --work W                one small watch proxy per clip                   free, local
dailies reels    --work W                pack proxies into 3-minute reels with a clock    free, local
dailies watch    --work W                Ember logs every reel, then every spoken line    Muse Ember
dailies ask "..." --work W               find moments, then check them on the reel        Muse Ember
dailies cut      --work W --answer N     cut the answer from the camera originals         free, local
dailies serve    --work W                the page: watch it happen, ask, play, cut        (uses the above)
dailies mcp      --work W                the footage as tools for any agent (MCP, stdio)  (uses the above)
dailies accuracy --work W                timecode checks and a hand-checked sample        free, local
dailies receipt  --work W                what was watched and what it cost                free, local
```

`watch` returns, for every clip: what kind of shot it is, a one-line summary, the setting, who is on camera (by clothing and role, never by name or face), problems an editor should know about, timed moments, and every spoken line with its timecode.

`ask` takes a question in plain words ("the fish being released", "what he says about the pool party"). Ember turns it into keyword groups, the local index returns candidates, Ember picks the real matches, and then Ember looks at those reels again to confirm each one before it is shown. With "look again" it puts the question to every watched reel instead, for things the written log can't answer, and shows the price first.

`cut` turns an answer into one playable file from the original camera files: portrait when most of the shots are, with an optional burned-in source label. Given a LUT (`--lut`), it grades log footage as it cuts: a clip gets the LUT when the camera's own metadata says S-Log3 (Sony writes it next to every clip), or, with no such record, when Ember flagged the clip as flat log footage while watching. Other makes, such as a drone's flat profile, are left alone.

## The page

`dailies serve` opens a local page (127.0.0.1 only): every clip as a tile, dim until Ember has watched it, amber while it is being watched, lit when its log comes back; a meter that counts the spend in tenths of a cent against the $10; a box to ask the footage; results that play from the camera originals; a button that cuts them; the receipt. It is a way to watch the footage, not a dashboard.

## Agents

`dailies mcp` is an MCP server over stdio with four tools: `find_footage`, `clip_details`, `cut_reel`, `footage_stats`. Each session gets a spending allowance (default five cents) that the budget governor enforces. On the demo set, Muse Code running on Muse Ember was given one sentence ("Make me a 30-second reel from the cooking episode: the host's intro to camera first, then the chicken going into the food processor, then the hot sauce going in"), searched four times, combined its three picks into one `cut_reel` call and checked the result with `ffprobe`: a graded 30-second reel from the camera originals, for under a cent. Trajectory: `trace/muse/AGENT-kitchen.trajectory.json` (the rehearsal run is `AGENT.trajectory.json`); how to run it: `docs/AGENT.md`.

## Three things that make it work on ten dollars

**1. A clock in the corner.** Models are poor at reporting when something happens in a video. So each watch reel has `R00042 02:13` burned into the corner, and Ember is asked to read the time off the picture. A manifest maps every second of every reel back to a source file and a position in it. Each timecode Ember returns is checked against the manifest; one that falls outside its clip is dropped. *Full run:* 13,543 of 13,567 timecodes (99.8%) passed.

**2. Reels, not clips.** The median clip is 11 seconds long. Thousands of tiny requests would waste the budget on overhead, so clips are packed into reels of up to three minutes at 512x288, two frames per second, with sound: about 11,500 input tokens for a full reel. A three-minute reel takes three to seven seconds to watch.

**3. Follow-ups that hit the cache.** Ember's cached input price is 1/25 of the normal one, but a second request about the same reel only gets it when it is sent as a continuation of the first: the identical first message, a short assistant turn, then the new instruction. Sent that way, 96 to 98 percent of a follow-up's input is served from cache (measured; the probe scripts are in `trace/probes/`). It also lasts: one follow-up per reel, sent 30, 60, 120 and 180 minutes after the reel was first watched, came back 98.6, 98.5, 98.6 and 96.6 percent cached (`trace/probes/cache_ttl_continuation.jsonl`). Dailies uses this three times: a second pass over each reel that takes down every spoken line, the check `ask` runs before showing a result, and "look again". On the demo set, a question put to all 179 reels again cost $0.0255 with 98 percent of the input from cache, an hour or more after the watch (rehearsal: 16 reels, $0.0035, 97 percent).

## The full run (Nov 30)

Ember watched every in-scope clip once, with sound, in one sitting, while the screen was recorded (`docs/RUN.md`):

| | |
|---|---|
| footage | 1,275 clips, 19.4 hours, in 571 reels |
| time | 20 minutes 28 seconds, eight reels at a time |
| cost | $0.8943 for both passes (the log, then every spoken line in the 396 reels with speech): 4.6 cents per hour of footage |
| logged | 5,427 moments and 6,082 spoken lines, each with a timecode; 1,258 of the 1,275 clips got a log entry (the 17 without one are 5 to 58 seconds long, five minutes in all) |
| timecodes | 13,543 of 13,567 (99.8%) fell inside their clip |
| failures | none: 0 failed reels, 0 invalid |

The receipt is `trace/receipt.html`; every call, with its tokens and price, is in `trace/ledger.jsonl`.

## The demo set

For the video, the owner then narrowed what the page shows to talks, a podcast and one cooking episode: 304 clips, 6.7 hours, 179 reels. It runs on a copy of the catalog, because narrowing a scope drops the logs of whatever it excludes, and the full run's logs are kept. On that set:

| | |
|---|---|
| a question, re-checked on the reels | "what I say about my time in the Marines": 7 moments, $0.0008, 95% of input from cache, 6.6 s. "the chicken and roasted corn dip, from start to finish": 36 moments, all 36 confirmed on the reels, $0.0017, 6.6 s |
| a graded cut | those 36 moments became 20 shots and 108 seconds, cut from the 4K camera originals and graded with the owner's LUT, in about three minutes, free |
| "look again" over 179 reels | "a microphone clipped to someone's shirt", something the written logs never mention: the page showed the price first (about $0.0381, at most $0.4153), then found 12 moments, all 12 re-checked on the reels, for $0.0255 with 98% of input from cache, in 3 minutes 48 seconds, an hour or more after those reels were watched |
| the agent making a reel | Muse Code on Muse Ember, given one sentence ("Make me a 30-second reel from the cooking episode: the host's intro to camera first, then the chicken going into the food processor, then the hot sauce going in"), searched four times (rephrasing one search that found nothing), cut a 30-second, three-shot reel from the camera originals with `cut_reel`, then checked the file itself with `ffprobe`: 8 model calls, 87% of input from cache, $0.0057, plus $0.0036 for its searches. One call failed on its way (`clip_details` with a file number instead of a clip id) and it carried on. Trajectory: `trace/muse/AGENT-kitchen.trajectory.json` |

## Measured in the rehearsal

| | |
|---|---|
| watching, with the spoken-lines pass | 7 reels, 0.29 h of footage, $0.0115, 27.5 s ($0.040 per hour) |
| a question, verified on the reels | $0.0005 – $0.0008, 92–96% of input from cache, 4.5–5.8 s |
| "look again" over 16 reels | $0.0035, 97% from cache, 9.1 s |
| the agent making a reel | $0.0049 for its own model calls, about $0.0013 for its searches |

Details: `docs/review/rehearsal.md`.

## The budget is enforced in code

- `dailies/governor.py` reserves the worst-case price of every request before it is sent and settles the real price after. A request that could push spending past the cap is refused before it leaves the machine. A request whose outcome is unknown (a timeout) is counted at its full reservation.
- The check and the reservation are one database transaction, so the page, a terminal and an agent can share one work directory without racing past the cap together (a test showed six processes getting twelve reservations where the cap allowed ten before this was fixed).
- Requests over 190,000 input tokens are refused, because Ember bills requests above 200,000 at three times the rate.
- `dailies/meta.py` can only call `muse-ember-1.0`. Any other model id raises an error.
- Every call is a row in a ledger. Spend made outside a work directory (calibration, the Muse Code build sessions, rehearsals, probes) is imported into it with `tools/import_external.py`, so the cap counts every cent. `dailies receipt` prints the ledger; `trace/` holds the exported copy.

## Who wrote what

- Everything in this repository was written during the hackathon window. First commit: 2026-11-29. No code from any earlier project is used. Runtime requirements: Python 3.10+ (standard library only) and `ffmpeg`/`ffprobe`.
- Commits authored by `Muse Code (muse-ember-1.0)` were written by Muse Code running on Muse Ember, one module per brief. The briefs are in `docs/briefs/`, the session logs and exported trajectories in `trace/muse/`, and their cost in `trace/muse-usage.jsonl`. One exception in how it was committed: Muse Code wrote `dailies/serve.py` (brief B15) but its sandbox could not open a network socket to run the server's tests, so it did not commit; the director ran the tests outside the sandbox and committed the file unchanged, under Muse Code's name, with that explanation in the commit message.
- Commits carrying a `Co-Authored-By: Claude` line are the specification (`docs/SPEC.md`), the acceptance tests, the briefs, the page (`dailies/web/index.html`), the wording of the v3 prompts (`dailies/prompt_text/`), the tools in `tools/`, the probe scripts and the review notes in `docs/review/`. After the full run, three fixes in Muse Code's modules were also Claude's, each with its tests: the camera-metadata rule for grading in `cut.py`, scope-aware totals in `serve.py`, and "look again" staying inside the scope in `ask.py`.
- Until December 2 the schema (`dailies/db.py`), the command line shell (`dailies/cli.py`) and the prompt module (`dailies/prompts.py`) were Claude's as well. On December 2 Muse Code rewrote all three from briefs B19 to B21, with the old files removed from its working tree, against new acceptance tests; it did not read the old versions (the trajectories show what it opened). The catalog's shape and the v3 prompt wording could not change, because the recorded run depends on them, so the schema is pinned by `tests/fixtures/schema.json` and the wording was moved, byte for byte, into `dailies/prompt_text/`. Every Python module in the `dailies/` package is now Muse Code's; Claude's part of the package code is the later fixes inside those modules (about 120 lines across `ask.py`, `cut.py`, `mcp.py`, `receipt.py` and `serve.py`). The earlier versions are in the history.
- Every model call the product makes goes to `muse-ember-1.0`.

## Privacy

The owner decides what Ember may see (`dailies scope`); clips outside the scope are never packed into a reel, never uploaded and never served by the page or the agent tools, and "look again" never asks a reel that holds nothing in scope. Footage never leaves the machine except as the small watch reels sent to the Meta Model API in standard mode. Nothing from the footage is committed here: no video, no proxies, no catalog. The only footage file names in the repository are the camera's own (`DJI_20260704…`) for the five rehearsal clips the agent used, in its trajectory and in the rehearsal notes. People are described by clothing and role only; Dailies never identifies anyone by face.

## Run the tests

```
python3 -m unittest discover -s tests -v
```

183 tests, about two minutes. They need `ffmpeg`, make no network calls, and a few of them start a local server on 127.0.0.1.
