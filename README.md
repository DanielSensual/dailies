# Dailies

> Nobody watches their dailies anymore. Ember does.

Dailies points [Muse Ember](https://dev.meta.ai/docs/muse-ember) at a drive full of footage. It watches and listens to every clip, writes a timecoded log, and from then on the footage answers questions, cuts its own selects reels, and serves editing agents as memory.

Built for the Muse Ember Hackathon (Nov 23 – Dec 2, 2026): one person, ten dollars of Meta Model API credit.

**Status: in progress.** This README is filled in as each stage lands.

## Provenance

- Everything in this repository was written during the hackathon window. First commit: 2026-11-29.
- No code from any earlier project is used. The only runtime requirements are Python 3.10+ (standard library only) and `ffmpeg`/`ffprobe`.
- Who wrote what is in the git history: commits authored by `Muse Code (muse-ember-1.0)` were written by Muse Code running on Muse Ember from the briefs in `docs/briefs/`; commits carrying a `Co-Authored-By: Claude` line are the specification, the acceptance tests, and review fixes.
- Every model call the product makes goes to `muse-ember-1.0`. Each one is recorded in `trace/`.

## Pipeline

| Stage | Command | Cost |
|---|---|---|
| Catalog every clip on a drive | `dailies scan` | free, local |
| Build small watch proxies | `dailies mezz` | free, local |
| Pack proxies into slated watch reels | `dailies reels` | free, local |
| Ember watches every reel | `dailies watch` | Muse Ember |
| Ask the footage a question | `dailies ask` | Muse Ember |
| Cut the answers into a reel | `dailies cut` | free, local |
| Print the receipt | `dailies receipt` | free, local |

See `docs/SPEC.md` for the data model.
