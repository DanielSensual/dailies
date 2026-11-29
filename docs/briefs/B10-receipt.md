# Brief B10 — `dailies receipt`

You are building one module of Dailies. Read `docs/SPEC.md`, `dailies/db.py`, `dailies/governor.py`, `tests/helpers.py` and `tests/test_receipt.py` first. Then write **`dailies/receipt.py`**. That is the only file you may create or edit.

## What receipt does

The project's whole budget is ten dollars, and the proof of what was spent is the ledger. `receipt` prints that proof the way a shop would: a narrow till receipt listing what was bought (clips watched, lines logged) and what it cost, stage by stage. It can also write the receipt as a web page and export the ledger as a public trace file. It makes no model calls and never changes the database.

## Public API (the tests call these)

```python
BUDGET_USD = 10.0
WIDTH = 44

def gather(work: str, cap_usd: float = 9.0) -> dict: ...
def render_text(data: dict) -> str: ...
def render_html(data: dict) -> str: ...
def export_trace(work: str, path: str) -> int: ...
def add_parser(subparsers) -> None: ...   # registers the "receipt" subcommand, sets func=run
def run(args) -> int: ...
```

CLI: `python3 -m dailies receipt --work WORK [--cap 9.0] [--html FILE] [--trace FILE]`. It prints the text receipt to stdout, writes the page and the trace when asked, and returns 0.

### `gather`

Reads the catalog (open it with `db.connect(work)`, close it) and returns:

| key | value |
|---|---|
| `files` | rows in `clips` |
| `usable` | clips with `skip_reason IS NULL` |
| `duplicates` | clips with `skip_reason = 'duplicate'` |
| `hours` | total duration of usable clips, in hours |
| `proxies` | `mezz` rows with `error IS NULL` |
| `reels` | rows in `reels` |
| `reels_watched` | `watches` rows with `status = 'ok'` |
| `hours_watched` | total duration of those reels, in hours |
| `clips_logged` | distinct `clip_id` in `logs` |
| `moments` | `moments` rows with `kind = 'moment'` |
| `lines` | `moments` rows with `kind = 'quote'` |
| `stages` | one dict per ledger stage, ordered by the stage's first ledger id: `stage`, `calls`, `input_tokens`, `cached_tokens`, `output_tokens`, `reasoning_tokens`, `cost_usd` |
| `calls`, `input_tokens`, `cached_tokens`, `output_tokens`, `total_usd` | the same sums over the whole ledger |
| `cached_share` | `cached_tokens / input_tokens` (0.0 when there is no input) |
| `cap_usd` | the argument |
| `budget_usd` | `BUDGET_USD` |
| `unspent_usd` | `BUDGET_USD - total_usd` |
| `per_hour_usd` | cost of the `watch` stage divided by `hours_watched` (0.0 when nothing was watched) |
| `models` | sorted distinct `model` values in the ledger |
| `first_ts`, `last_ts` | earliest and latest ledger `ts` (None when the ledger is empty) |

Ledger rows with `status = 'reserved'` are ignored everywhere. `calls` counts the remaining rows.

### `render_text`

Returns the receipt as text, every line at most `WIDTH` (44) characters. Rows are a label on the left and a value right-aligned to column 44. Use exactly these labels and formats (numbers with thousands separators unless shown otherwise):

```
============================================
                  DAILIES
   every clip on the drive, watched by
              muse-ember-1.0
============================================
video files found                      5,052
usable clips                           4,777
hours of footage                        76.9
reels watched                    1,512/1,540
moments logged                        18,220
spoken lines logged                    9,114
--------------------------------------------
                    calls   tokens       usd
build                  95     4.2M    0.1494
watch               2,112    21.3M    2.5121
ask                    41     0.6M    0.0312
--------------------------------------------
input tokens                      24,711,202
  served from cache                    31.2%
output tokens                      1,412,008
--------------------------------------------
TOTAL                                $2.6987
budget                                $10.00
hard stop                              $9.00
unspent                              $7.3013
per hour watched                     $0.0338
============================================
```

- The banner's third line names the model(s): the `models` list joined with `, ` (or `no calls yet` when it is empty), centred.
- `hours of footage` has one decimal. `reels watched` is `<reels_watched>/<reels>`.
- One row per stage, in `stages` order: the stage name, then three right-aligned columns: `calls`; `tokens` = that stage's `input_tokens` in millions with one decimal and an `M`; `usd` = `cost_usd` with four decimals. A stage name never contains spaces, so `line.split()` yields exactly four parts.
- `served from cache` is `cached_share` as a percentage with one decimal; its label is indented by two spaces.
- `TOTAL`, `unspent` and `per hour watched` have four decimals; `budget` and `hard stop` (the cap) have two.

### `render_html`

A complete, self-contained page starting with `<!doctype html>`: the text receipt inside a `<pre>`, styled to look like a paper till receipt (white paper, monospace type, a narrow centred column, a soft shadow, a dark page behind it). No scripts, no external files. Escape the text with `html.escape`.

### `export_trace`

Writes every non-reserved ledger row, in id order, as one JSON object per line with exactly these keys: `id`, `ts`, `stage`, `ref`, `model`, `status`, `input_tokens`, `cached_tokens`, `output_tokens`, `reasoning_tokens`, `cost_usd`, `response_id`, `latency`, `error`, `note`. Creates the parent directory if needed. Returns the number of rows written.

## Done means

Run this and make every test pass. Do not edit the tests.

```
python3 -m unittest discover -s tests -p "test_receipt.py" -v
```

Then commit only your file:

```
git add dailies/receipt.py
git commit --author="Muse Code (muse-ember-1.0) <muse-code@invalid>" -m "B10 receipt: the ledger as a till receipt, a page and a public trace"
```

If the commit fails because of `index.lock`, wait 3 seconds and try again (up to 5 times).

Never edit any other file. If you believe a test, `db.py` or the spec is wrong, stop and report it. The first line of your final answer must be `STATUS: COMMITTED <hash>` or `STATUS: BLOCKED <reason>`, followed by at most 8 lines. Never claim a result you did not run.
