# Dailies

> Nobody watches their dailies anymore. Ember does.

Dailies points [Muse Ember](https://dev.meta.ai/docs/muse-ember) at a drive full of footage. It watches and listens to every clip, writes a timecoded log, and from then on the footage answers questions and cuts its own selects reels.

Built for the Muse Ember Hackathon (Nov 23 – Dec 2, 2026): one person, ten dollars of Meta Model API credit.

**Status: in progress.** Numbers below are filled in as each stage runs on the real drive.

## The problem

Storage got cheap, so people who shoot video keep everything. Attention did not get cheap, so nobody looks at it again. The drive this was built on holds 5,052 video files, 77 hours: camera originals, graded copies, renders, exports. Finding one shot in it means scrubbing by hand.

Muse Ember reads video and audio natively for $0.10 per million input tokens. At that price it is cheaper to have every clip watched than to keep paying for the hours lost looking for it.

## What it does

```
dailies scan    DRIVE --work W     find every video file, probe it, dedupe         free, local
dailies mezz    --work W           one small watch proxy per clip                  free, local
dailies reels   --work W           pack proxies into 3-minute reels with a clock   free, local
dailies watch   --work W           Ember logs every reel                           Muse Ember
dailies ask "..." --work W         find moments, then check them on the reel       Muse Ember
dailies cut     --work W --answer N   cut the answer from the camera originals     free, local
dailies receipt --work W           what was watched and what it cost               free, local
```

`watch` returns, for every clip: what kind of shot it is, a one-line summary, the setting, who is on camera (by clothing and role, never by name or face), problems an editor should know about, timed moments, and every spoken line with its timecode.

`ask` takes a question in plain words ("the fish being released", "what he says about the pool party"). Ember turns it into keyword groups, the local index returns candidates, Ember picks the real matches, and then Ember looks at those reels again to confirm each one before it is shown.

`cut` turns the answer into one playable file, cut from the original camera files.

## Three things that make it work on ten dollars

**1. A clock in the corner.** Models are poor at reporting when something happens in a video. So each watch reel has `R00042 02:13` burned into the corner, and Ember is asked to read the time off the picture. A manifest maps every second of every reel back to a source file and a position in it. Each timecode Ember returns is checked against the manifest; one that falls outside its clip is dropped.

**2. Reels, not clips.** The median clip on the drive is 11 seconds long. Thousands of tiny requests would waste the budget on overhead, so clips are packed into uniform three-minute reels: about 12,000 input tokens each, the same size every time.

**3. Follow-ups that hit the cache.** Ember's cached input price is 1/25 of the normal one, but a second request about the same reel only gets it when it is sent as a continuation of the first: the identical first message, a short assistant turn, then the new instruction. Sent that way, 98.7% of a follow-up's input is served from cache on the very first follow-up (measured; the probe scripts are in `trace/probes/`). Dailies uses this twice: a second pass over each reel that takes down every spoken line, and the verification step in `ask`.

## The budget is enforced in code

- `dailies/governor.py` reserves the worst-case price of every request before it is sent and settles the real price after. A request that could push spending past the cap is refused before it leaves the machine. A request whose outcome is unknown (a timeout) is counted at its full reservation.
- Requests over 190,000 input tokens are refused, because Ember bills requests above 200,000 at three times the rate.
- `dailies/meta.py` can only call `muse-ember-1.0`. Any other model id raises an error.
- Every call is a row in a ledger. `dailies receipt` prints it; `trace/` holds the exported copy.

## Who wrote what

- Everything in this repository was written during the hackathon window. First commit: 2026-11-29. No code from any earlier project is used. Runtime requirements: Python 3.10+ (standard library only) and `ffmpeg`/`ffprobe`.
- Commits authored by `Muse Code (muse-ember-1.0)` were written by Muse Code running on Muse Ember, one module per brief. The briefs are in `docs/briefs/`, the session logs and exported trajectories in `trace/muse/`, and their cost in `trace/muse-usage.jsonl`.
- Commits carrying a `Co-Authored-By: Claude` line are the specification (`docs/SPEC.md`), the schema (`dailies/db.py`), the prompts (`dailies/prompts.py`), the acceptance tests, the briefs, and the probe scripts.
- Every model call the product makes goes to `muse-ember-1.0`.

## Privacy

Footage never leaves the machine except as the small watch reels sent to the Meta Model API in standard mode. Nothing from the footage is committed here: no video, no proxies, no catalog, no file names. People are described by clothing and role only; Dailies never identifies anyone by face.

## Run the tests

```
python3 -m unittest discover -s tests -v
```

They need `ffmpeg` and make no network calls.
