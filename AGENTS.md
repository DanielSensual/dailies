# AGENTS.md — Dailies

Rules for any coding agent working in this repository.

- Read `docs/SPEC.md` first. `dailies/db.py` is the source of truth for the schema.
- Python 3.10+, standard library only. `ffmpeg` and `ffprobe` are on PATH.
- Work only inside this repository. Never read or write anywhere else on the machine, and never touch `/Volumes`.
- Each brief in `docs/briefs/` names the one file you own. Do not edit tests, `db.py`, `cli.py`, `tests/helpers.py` or the docs.
- Tests: `python3 -m unittest discover -s tests -v`. Temp files go under `.tmp/` (the helpers do this).
- Never add a network call to `scan`, `mezz` or `reels`. Only `watch` and `ask` talk to the Meta Model API, and only to `muse-ember-1.0`.
- Never commit secrets. The API key comes from the `MODEL_API_KEY` environment variable.
