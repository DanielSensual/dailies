# Brief B14 — `dailies accuracy`

You are building one module of Dailies. Read `docs/SPEC.md`, `dailies/db.py` (tables `labels`, `logs`, `moments`, `reel_items`, `watches`, `passes`, `clips`), `dailies/watch.py` (`parse_tc`, and how `store_log` and the speech pass validate a timecode), `tests/helpers.py` and `tests/test_accuracy.py` first. Then write **`dailies/accuracy.py`**. That is the only file you may create or edit.

## Why

The project publishes how often Muse Ember is right, and the numbers must come from a check, not from a feeling. Two measurements:

1. **Timecodes.** Every moment, quote and spoken line Ember returns carries a clock time read off the picture. `watch` keeps a timecode only when it parses and falls inside its clip's range (with one second of slack). How many passed that check is computed from the raw replies already stored in the catalog. Free, and covers every reply.
2. **Precision.** The footage owner checks a small random sample of logged claims against the real footage and marks each one. The sample and the marks live in the `labels` table.

## Public API (the tests call these)

```python
VERDICTS = ("right", "off_time", "wrong")
def tc_validation(conn) -> dict: ...
def sample(conn, n: int = 40, *, name: str = "v1", seed: int = 7) -> list[dict]: ...
def labels(conn, name: str = "v1") -> list[dict]: ...
def mark(conn, label_id: int, verdict: str | None, note: str | None = None) -> dict | None: ...
def report(conn, name: str = "v1") -> dict: ...
def format_report(rep: dict) -> str: ...
def add_parser(subparsers) -> None: ...   # registers the "accuracy" subcommand, sets func=run
def run(args) -> int: ...
```

### `tc_validation(conn)`

Read every `watches` row with `status = 'ok'` and every `passes` row with `status = 'ok'`; parse `raw` with `json.loads` (skip rows whose raw is not a JSON object). For the reel, load its `reel_items` by `seq`.

- A watch reply: for each entry in `clips` with an integer `n`, every element of its `moments` and `quotes` lists is one checked timecode.
- A pass reply: every element of `hits` (each has its own `n`) is one checked timecode.
- For each checked timecode: if there is no reel item with `seq = n - 1` → `bad_clip`; else `t = watch.parse_tc(tc)`; `t is None` → `unparseable`; `t < reel_start - 1.0` or `t > reel_end + 1.0` → `out_of_range`; otherwise `valid`.

Return `{"checked", "valid", "unparseable", "out_of_range", "bad_clip", "share", "by_pass": {"watch": {"checked", "valid", "share"}, "speech": {"checked", "valid", "share"}}}`, where `share = valid / checked` (None when nothing was checked). `by_pass["speech"]` counts `passes` rows (any `name`), `by_pass["watch"]` counts `watches` rows.

### `sample(conn, n, name, seed)`

If labels with this `name` already exist, return `labels(conn, name)` and change nothing.

Otherwise build three pools of claims, leaving out every clip whose `skip_reason` is `'excluded'` (out-of-scope footage must never be shown, not even for checking):

- `summary`: every `logs` row with a non-empty `summary`, ordered by `reel_id, seq`. `src_time` is the reel item's `src_start`; `moment_id` is None; `text` is the summary.
- `moment`: every `moments` row with `kind = 'moment'`, ordered by `id`. `moment_id` = its id; `src_time` and `text` from the row.
- `quote`: the same for `kind = 'quote'`.

Quotas: `n // 4` summaries, `n // 4` quotes, the rest moments. With `rng = random.Random(seed)`, pick `rng.sample(pool, min(quota, len(pool)))` from each pool in the order summary, moment, quote; then put the picks together in that order and `rng.shuffle` them. Insert one `labels` row per pick (`sample = name`, `claim`, `clip_id`, `reel_id`, `seq`, `moment_id`, `src_time`, `text`; `verdict`, `note`, `marked_at` NULL) in that shuffled order, commit, and return `labels(conn, name)`.

### `labels(conn, name)`

Every label of the sample, ordered by `id`, as dicts with the table's columns plus `relpath` and `duration` (from `clips`) and `item_start`, `item_end` (the `src_start` and `src_end` of the reel item `reel_id, seq`). An unknown name gives `[]`.

### `mark(conn, label_id, verdict, note=None)`

`verdict` must be one of `VERDICTS` or None, else `ValueError`. Set `verdict`, `note`, and `marked_at = db.now()` (or NULL when `verdict` is None), commit, and return the label as `labels` would show it. None when there is no such label.

### `report(conn, name)`

```python
{"sample": name, "total": <labels in the sample>, "marked": <labels with a verdict>,
 "by_claim": {"summary": part, "moment": part, "quote": part}, "overall": part,
 "timecodes": tc_validation(conn)}
```

Each `part` is `{"marked", "right", "off_time", "wrong", "precision", "precision_low", "precision_high", "content_precision"}`: `precision = right / marked`; `content_precision = (right + off_time) / marked` (the thing is there, maybe at another time); `precision_low` and `precision_high` are the 95% Wilson score interval for `right` out of `marked` with `z = 1.96`, clamped to 0..1:

```
p = k / n; d = 1 + z*z/n; c = (p + z*z/(2*n)) / d; h = z * sqrt(p*(1-p)/n + z*z/(4*n*n)) / d; low, high = c - h, c + h
```

With nothing marked, the three precision numbers and `content_precision` are None.

### `format_report(rep)`

Plain text for the terminal, a few lines: one line per claim kind and one overall line with marked count, precision as a percentage with its interval (or `not marked yet`), and content precision; then one line starting `timecodes:` with valid/checked and the share as a percentage. The words `precision` and `timecodes` must appear.

### CLI

`python3 -m dailies accuracy --work WORK [--sample N] [--name v1] [--seed 7] [--mark LABEL_ID VERDICT] [--note TEXT] [--json]`

- `--sample N` creates the sample (or returns the existing one).
- `--mark ID VERDICT` marks one label (`VERDICT` may be `none` to clear it). A `ValueError` prints the message to stderr and exits 1.
- Then print the report: `json.dumps(report)` with `--json`, else `format_report`. Exit 0.

## Notes

- Standard library only. No network. Open your own connection with `db.connect(work)` in `run`, close it.

## Done means

Run this and make every test pass. Do not edit the tests.

```
python3 -m unittest discover -s tests -p "test_accuracy.py" -v
```

Then commit only your file (the `-- dailies/accuracy.py` at the end matters: another session may share the index):

```
git add dailies/accuracy.py
git commit --author="Muse Code (muse-ember-1.0) <muse-code@invalid>" -m "B14 accuracy: timecode validation from the raw replies, a checked sample, precision with intervals" -- dailies/accuracy.py
```

If the commit fails because of `index.lock`, wait 3 seconds and try again (up to 5 times).

Never edit any other file. Never make a network call. If you believe a test, `db.py` or the spec is wrong, stop and report it. The first line of your final answer must be `STATUS: COMMITTED <hash>` or `STATUS: BLOCKED <reason>`, followed by at most 8 lines. Never claim a result you did not run.
