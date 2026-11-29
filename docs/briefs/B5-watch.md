# Brief B5 — `dailies watch`

You are building one module of Dailies. Read `docs/SPEC.md`, `dailies/db.py`, `dailies/prompts.py`, `dailies/meta.py`, `dailies/governor.py`, `dailies/reels.py`, `tests/helpers.py` and `tests/test_watch.py` first. Then write **`dailies/watch.py`**. That is the only file you may create or edit.

## What watch does

This is the stage that spends money. For every rendered reel it uploads the file, asks Muse Ember to log it, and stores the answer so the footage becomes searchable. Every request goes through the budget governor: reserved before it is sent, settled after. The prompt and the output schema live in `dailies/prompts.py`; use them as they are.

## Public API (the tests call these)

```python
def parse_tc(text) -> float | None: ...
def estimate_tokens(duration: float) -> int: ...          # int(duration * 90) + 3000
def store_log(conn, reel_id: int, payload: dict) -> dict: ...
def watch(work: str, *, client=None, governor=None, cap_usd: float = 9.0, jobs: int = 8,
          limit: int | None = None, max_output_tokens: int = 8000, force: bool = False,
          retry_invalid: bool = False) -> dict: ...
def add_parser(subparsers) -> None: ...   # registers the "watch" subcommand, sets func=run
def run(args) -> int: ...
```

CLI: `python3 -m dailies watch --work WORK [--cap 9.0] [--jobs 8] [--limit N] [--max-output-tokens 8000] [--force] [--retry-invalid]`.
`run` builds `MetaClient()` inside a `try`; if that raises `ValueError` (no API key) print the message to stderr, mentioning `MODEL_API_KEY`, and return 1 **before** creating a Governor or touching the ledger. Otherwise print one summary line to stdout and return 0:

```
watch: 12 watched, 0 invalid, 1 failed, 3 already done | 0.55 h of footage | $0.0213 this run | $0.0811 of $9.00 spent
```

## `parse_tc(text)`

Find the first clock time in the string and return it in seconds as a float, else `None`. Accept `MM:SS`, `M:SS` and `H:MM:SS` anywhere in the string (for example `"00:20"` -> 20.0, `"1:05"` -> 65.0, `"01:02:03"` -> 3723.0, `" 00:00-00:12 "` -> 0.0, `"R00016 02:13"` -> 133.0). Seconds or minutes fields of 60 or more make it invalid (`"02:75"` -> `None`). Anything that is not a string, or has no clock time, returns `None`.

## `watch()`

`client` defaults to `MetaClient()` and `governor` to `Governor(work, cap_usd)`. Close the governor at the end only if `watch` created it.

**Candidates**: reels with `path IS NOT NULL` and `error IS NULL`, lowest id first, that have no `watches` row, or whose `watches.status` is `error`, or is `invalid` when `retry_invalid`, or any reel when `force`. Reels that are not candidates count as `skipped`. `limit` caps the number of candidates taken.

**One reel** (this part runs in a worker thread; it must not touch SQLite):

1. If the reel has no `uploads` row, call `client.upload(reel path)` to get a file id.
2. `reservation = governor.reserve("watch", f"reel:{reel_id}", estimate_tokens(reel duration), max_output_tokens)`. If this raises `BudgetExceeded` or `TierExceeded`, return a result that says so; nothing was sent.
3. Call
   ```python
   client.respond(
       [{"type": "input_file", "file_id": file_id},
        {"type": "input_text", "text": prompts.watch_prompt(items)}],
       max_output_tokens=max_output_tokens, effort=prompts.EFFORT, schema=prompts.SCHEMA,
       schema_name=prompts.SCHEMA_NAME, cache_key="dailies-r%05d" % reel_id)
   ```
   The reel always comes first and the text second. `items` are the reel's `reel_items` rows as dicts in `seq` order.
4. Settle the reservation:
   - reply received: `governor.settle(reservation, reply["usage"], status="ok", response_id=reply["id"], latency=reply["latency"])`. A reply is paid for even when its JSON is unusable.
   - `MetaError` with `retryable` false: `settle(reservation, None, status="failed", error=...)`.
   - `MetaError` with `retryable` true, or any other exception: `settle(reservation, None, status="unknown", error=...)`. The request may have been billed, so the governor counts the full reservation.
   - An upload failure happens before any reservation: there is nothing to settle.

**Main thread**: take each worker result as it finishes and write it to the database, committing after each reel.

- A new upload: `INSERT OR REPLACE INTO uploads (reel_id, file_id, bytes, uploaded_at)`. Store it even if the model call then fails, so the next run reuses it.
- `watches` row (`INSERT OR REPLACE`): `status` is `ok` when the reply's `json` is a dict with a list under `"clips"`; `invalid` when a reply arrived but its JSON is unusable (`raw` = the reply text); `error` when the upload or the request failed (`error` = a short message that includes the HTTP status for a `MetaError`). For `ok`, `raw` = `json.dumps` of the reply's `json`. Always set `ledger_id` (the reservation id, or NULL if none was made), `prompt_version = prompts.PROMPT_VERSION` and `watched_at = db.now()`.
- For an `ok` reply call `store_log(conn, reel_id, reply["json"])`.
- Budget refusal: write nothing for that reel, set `stopped_for_budget`, and stop starting new reels. Reels already in flight finish normally.

Use a `concurrent.futures.ThreadPoolExecutor(jobs)` and keep at most `jobs` reels in flight: submit `jobs` reels, and each time one finishes submit the next, unless the budget stop is set. Print a progress line to stderr every 20 reels with reels done, dollars spent this run and dollars remaining.

**Returns** a dict: integers `watched` (ok), `invalid`, `failed` (error), `skipped`; bool `stopped_for_budget`; floats `cost_usd` (the governor's `spent()` after minus before), `footage_hours` (sum of the durations of `ok` reels, in hours) and `seconds` (wall time).

## `store_log(conn, reel_id, payload)`

Turns one reel's reply into rows. It first deletes that reel's existing rows from `logs`, `moments` and `search`, so a re-watch replaces instead of duplicating. Returns `{"clips": n, "moments": n, "quotes": n, "dropped": n}` and commits.

For each entry in `payload["clips"]`: `n` is the 1-based clip number, so it belongs to the reel item with `seq = n - 1`. An entry with no matching item, or a second entry for the same item, is dropped (count it).

- `logs` row: `kind`, `summary`, `setting`, `people`, `speech`, `language` as given, and `quality`, `sounds`, `screen_text` (from the entry's `text` list) and `tags` stored as JSON arrays (`json.dumps`).
- Each entry in `moments` becomes a `moments` row with `kind = 'moment'`; each entry in `quotes` a row with `kind = 'quote'`. `t = parse_tc(entry["tc"])`. Drop the entry (count it) when `t` is `None`, when its text is empty, or when `t` is more than 1.0 second outside the item's `reel_start`..`reel_end`. Otherwise clamp `t` into that range, store `reel_time = t` and `src_time = item src_start + (t - item reel_start)`.
- `search` rows (the full-text index): one row per stored log with `kind = 'clip'`, `src_time = item src_start` and `body` = the summary, setting, people, tags, sounds and screen text joined with spaces (not the kind and not the quality flags); and one row per stored moment or quote with `kind = 'moment'` or `'quote'`, its `src_time`, and `body` = its text. Every search row also carries `clip_id`, `reel_id` and `seq`.

Be forgiving about shape: a missing or non-list field counts as empty, and a non-dict entry is dropped.

## Implementation notes

- Standard library only. The only network access is through the `client` object.
- Never call `MetaClient` or `Governor` at import time.
- Never log or print the API key.

## Done means

Run this and make every test pass. Do not edit the tests.

```
python3 -m unittest discover -s tests -p "test_watch.py" -v
```

Then commit only your file:

```
git add dailies/watch.py
git commit --author="Muse Code (muse-ember-1.0) <muse-code@invalid>" -m "B5 watch: Ember logs every reel through the budget governor"
```

If the commit fails because of `index.lock`, wait 3 seconds and try again (up to 5 times).

Never edit any other file. Never make a real network call. If you believe a test, `db.py`, `prompts.py` or the spec is wrong, stop and report it. The first line of your final answer must be `STATUS: COMMITTED <hash>` or `STATUS: BLOCKED <reason>`, followed by at most 8 lines. Never claim a result you did not run.
