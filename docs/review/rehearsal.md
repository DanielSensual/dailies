# Rehearsal on real footage, Nov 29 (about 16:00 ET)

Set: `/Volumes/NINJVP/_dailies_rehearsal`, a copy of the bake-off catalog (Daniel's own footage: a Fourth of July beach day on an Osmo, a podcast long take, two dance clips). 16 reels, 0.68 hours, 20 clips; 9 reels had been watched in the bake-off, 7 were left. Run through the page in the app's browser at 1440x900, with the server started as `python3 -m dailies serve --work /Volumes/NINJVP/_dailies_rehearsal --port 8790 --cap 0.20`. All numbers below are from that directory's ledger or from the API responses.

## Watch, from the page

| | |
|---|---|
| reels watched | 7 (0.287 h of footage) |
| spoken-lines passes | 7, 135 lines kept |
| cost | $0.0115 (first read and second pass) |
| wall-clock | 27.5 s, eight reels at a time |
| per hour of footage | $0.040 |

The tiles went amber while their reel was in flight and lit in colour as each log came back; the meter and the ticker updated live; the receipt slid in at the end.

## Questions

| question | mode | results | re-checked on the reel | cost | input from cache | time |
|---|---|---|---|---|---|---|
| someone holding a seashell on the beach | index | 7 | 7 of 7 | $0.0008 | 96% | 5.8 s |
| someone laughing | look again (16 reels) | 12 | all | $0.0035 | 97% | 9.1 s |
| a fish being reeled in | index | 2 | 2 of 2 | $0.0005 | 92% | 4.5 s |

"Look again" showed its price before spending anything: "about $0.0035 with the cache, at most $0.0398". It then cost $0.0035, with cache entries more than an hour old still hitting.

One result checked by eye: "She holds shell to camera while walking" at 01:06 of `DJI_20260704105039_0030_D.MP4` plays exactly that.

## Cut

"Cut these" on the seashell answer: 7 shots, 33.0 s, portrait 1080x1920 chosen automatically, source file and time burned in. It took 76 s with software decoding of the 4K HEVC originals, and the label ran off the edge of the portrait canvas. Brief B18 added hardware decoding (one 5-second segment: 12.2 s → 2.7 s; one 8-second preview: 16.5 s → 2.6 s, measured), rendering of an answer's previews right after the answer, and a label sized from the shorter side. After B18 a fresh preview of the long take took about 4 s.

## Timecodes

`dailies accuracy` over every reply in this directory: 376 of 376 timecodes valid (parsed and inside their clip). Small set; the recorded run gives the real number.

## The agent

`docs/AGENT.md`. Request: "Make me a 20-second vertical reel from my Fourth of July beach footage: the fishing first, then the seashells. Use the dailies tools, then tell me where the video is and which source clips you used."

- First try: `footage_stats` worked; `find_footage` failed because Muse Code did not pass `MODEL_API_KEY` into the MCP server's environment. The agent said so and stopped instead of inventing a reel. Fixed with a launcher script (`/Volumes/NINJVP/_dailies_agent/dailies-mcp.sh`) that reads the key from the env file itself.
- Second try: two `find_footage` calls, one `cut_reel` with its own ordered picks across both answers. Result: `cuts/answer-11.mp4`, 1080x1920, 20.04 s, 4 shots, fishing then shells, sources listed with times. A frame from each shot confirms the content. The Osmo shots are stored sideways (Ember's log flags them `sideways`), so they sit letterboxed in the vertical frame.
- Cost: the agent's own model calls $0.0049 (5 calls), its two searches about $0.0013. The first try cost $0.0043.

## Page issues found and fixed

- Header wrapped over the first row of tiles at narrow widths; the clip counter counted reel segments instead of clips; the opening card flashed over the wall on every reload; the ticker covered the bottom row; the "being watched" look was too close to "watched". All fixed in `dailies/web/index.html`.
- Port 8765 is taken on this Mac by an unrelated, long-running `http.server`; the run uses `--port 8790`.

## Rehearsal spend

$0.0176 in this directory's ledger (watch $0.0115, questions and the agent's searches $0.0061), plus the agent's own model calls ($0.0092 for both tries). All imported into the main ledger.
