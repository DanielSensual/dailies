# Brief B6 — `dailies/search.py`, the local index

You are building one module of Dailies. Read `docs/SPEC.md`, `dailies/db.py`, `dailies/watch.py` (its `store_log` fills the tables you read), `tests/helpers.py` and `tests/test_search.py` first. Then write **`dailies/search.py`**. That is the only file you may create or edit.

## What search does

After `watch`, everything Muse Ember said about the footage sits in three places: `logs` (one row per clip segment), `moments` (timed moments and quotes) and `search` (an FTS5 full-text index over both). This module is the read side: keyword lookup that returns everything a caller needs to show or cut a result. It makes **no model calls** and never writes.

## Public API (the tests call these)

```python
def fts_query(groups: list[list[str]]) -> str: ...
def search(conn, groups: list[list[str]], *, kinds: list[str] | None = None,
           want: str = "any", limit: int = 60) -> list[dict]: ...
def clip_card(conn, clip_id: int) -> dict | None: ...
def stats(conn) -> dict: ...
```

This module has no CLI subcommand: do not add `add_parser` or `run`.

### `fts_query(groups)`

Builds a safe FTS5 `MATCH` expression. `groups` is a list of keyword groups: a row must contain every word of at least one group.

- Lower-case each term and split it into words on anything that is not a letter or digit (`re.findall(r"\w+", term.lower())`, then drop `_`-only pieces).
- Wrap every word in double quotes so FTS5 treats it as a plain word, never as an operator.
- Join the words of one group with ` AND ` and wrap the group in parentheses. Drop groups with no words.
- Join groups with ` OR `. Return `""` when nothing is left.

Example: `[["fish", "release"], ["seashells"]]` -> `("fish" AND "release") OR ("seashells")`.

### `search(conn, groups, kinds=None, want="any", limit=60)`

Runs `fts_query(groups)` against the `search` table and returns a list of dicts, best match first (order by `bm25(search)` ascending, then by search rowid). Returns `[]` when the query is empty. Each dict has:

| key | meaning |
|---|---|
| `kind` | `clip`, `moment` or `quote` (the search row's kind) |
| `text` | the search row's body |
| `score` | `bm25(search)` as a float (lower is better) |
| `clip_id`, `reel_id`, `seq`, `src_time` | from the search row (`src_time` as float, the rest as int) |
| `reel_time` | where it sits on the reel clock: the reel item's `reel_start + (src_time - src_start)` |
| `clip_kind`, `summary` | `kind` and `summary` of the `logs` row with the same `reel_id` and `seq` |
| `path`, `relpath`, `duration`, `catalog_kind` | `path`, `relpath`, `duration` and `kind` of the `clips` row |

Filters: `want` is `any`, `moments` (only kind `moment`), `quotes` (only `quote`) or `clips` (only `clip`). `kinds`, when given and not empty, keeps only rows whose `logs.kind` is in the list. Apply filters in SQL before `LIMIT`.

FTS5 stores the UNINDEXED columns as text or as the type they were inserted with; convert explicitly so callers always get ints and floats.

### `clip_card(conn, clip_id)`

Everything known about one clip, or `None` if the clip does not exist:

```python
{"clip_id", "path", "relpath", "duration", "width", "height", "catalog_kind",
 "parts": [ {"reel_id", "seq", "src_start", "src_end", "kind", "summary", "setting", "people",
             "speech", "language", "quality", "sounds", "screen_text", "tags"}, ... ],   # ordered by src_start
 "moments": [ {"kind", "src_time", "reel_id", "reel_time", "text"}, ... ]}              # ordered by src_time
```

`parts` joins `reel_items` with `logs`; `quality`, `sounds`, `screen_text` and `tags` are decoded from JSON into lists. A long clip is split across several reels, so it has several parts.

### `stats(conn)`

```python
{"clips_logged": distinct clip ids in logs, "reels_logged": distinct reel ids in logs,
 "hours_logged": total duration of those reels in hours (float),
 "moments": rows in moments with kind 'moment', "quotes": rows with kind 'quote',
 "kinds": {logs.kind: number of logs rows}}
```

## Implementation notes

- Standard library only. Read-only: no INSERT, UPDATE or DELETE, no commits.
- Use SQL parameters for every value. The only string you build into SQL is the list of `?` placeholders.

## Done means

Run this and make every test pass. Do not edit the tests.

```
python3 -m unittest discover -s tests -p "test_search.py" -v
```

Then commit only your file:

```
git add dailies/search.py
git commit --author="Muse Code (muse-ember-1.0) <muse-code@invalid>" -m "B6 search: keyword lookup over Ember's logs with source timecodes"
```

If the commit fails because of `index.lock`, wait 3 seconds and try again (up to 5 times).

Never edit any other file. If you believe a test, `db.py` or the spec is wrong, stop and report it. The first line of your final answer must be `STATUS: COMMITTED <hash>` or `STATUS: BLOCKED <reason>`, followed by at most 8 lines. Never claim a result you did not run.
