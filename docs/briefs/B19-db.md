# Brief B19 — the catalog, `dailies/db.py`

Until now this one file was written by the director, not by you. Every other stage you built stands on it. Now you write it yourself: **`dailies/db.py`**, from this brief. That is the only file you may create or edit. The file is not in the working tree; do not look for an older copy in the git history. Read `docs/SPEC.md`, `tests/helpers.py` and `tests/test_db.py` first.

## Why it matters

The catalog is one SQLite file, `catalog.sqlite`, in the work directory. It holds what was found, what was built, every cent spent and every line Ember wrote about the footage. Catalogs from the recorded run (571 reels, 19.4 hours) exist on disk and must open unchanged, so the table names, the column names, their order, types, NOT NULL flags and defaults are fixed. How you write the module is yours to decide.

## The interface the other modules use

- `SCHEMA`: one string of SQL that creates everything below with `IF NOT EXISTS`, so running it on an existing catalog changes nothing and adds whatever is missing.
- `now() -> str`: the current UTC time as `YYYY-MM-DDTHH:MM:SSZ`.
- `db_path(work) -> str`: `<work>/catalog.sqlite`.
- `connect(work) -> sqlite3.Connection`: create the work directory when it is missing; open the catalog with a busy timeout of 60 seconds (several processes write to it at once); `row_factory = sqlite3.Row`; WAL journal mode; foreign keys ON; run `SCHEMA`; commit; return the connection.

## Tables

Every `INTEGER PRIMARY KEY` below is a plain rowid key (no AUTOINCREMENT). Types are exactly as written.

- **clips** (columns in this order): `id` INTEGER PRIMARY KEY, `path` TEXT NOT NULL, `root` TEXT NOT NULL, `relpath` TEXT NOT NULL, `size` INTEGER NOT NULL, `mtime` REAL NOT NULL, `content_key` TEXT, `dup_of` INTEGER, `duration` REAL, `width` INTEGER, `height` INTEGER, `rotation` INTEGER NOT NULL DEFAULT 0, `fps` REAL, `vcodec` TEXT, `acodec` TEXT, `has_audio` INTEGER NOT NULL DEFAULT 0, `created` TEXT, `make` TEXT, `model` TEXT, `kind` TEXT NOT NULL DEFAULT 'unknown', `skip_reason` TEXT, `probed_at` TEXT. `path` is UNIQUE. `dup_of` references `clips(id)`.
- **mezz** (columns in this order): `clip_id` INTEGER PRIMARY KEY, `path` TEXT, `width` INTEGER, `height` INTEGER, `fps` REAL, `duration` REAL, `size` INTEGER, `method` TEXT, `seconds` REAL, `error` TEXT, `built_at` TEXT. `clip_id` references `clips(id)`.
- **reels** (columns in this order): `id` INTEGER PRIMARY KEY, `orientation` TEXT NOT NULL, `group_dir` TEXT NOT NULL, `duration` REAL NOT NULL, `n_items` INTEGER NOT NULL, `path` TEXT, `size` INTEGER, `error` TEXT, `built_at` TEXT. 
- **reel_items** (columns in this order): `reel_id` INTEGER NOT NULL, `seq` INTEGER NOT NULL, `clip_id` INTEGER NOT NULL, `reel_start` REAL NOT NULL, `reel_end` REAL NOT NULL, `src_start` REAL NOT NULL, `src_end` REAL NOT NULL. Primary key is (`reel_id`, `seq`). `reel_id` references `reels(id)`, `clip_id` references `clips(id)`.
- **ledger** (columns in this order): `id` INTEGER PRIMARY KEY, `ts` TEXT NOT NULL, `stage` TEXT NOT NULL, `ref` TEXT, `model` TEXT NOT NULL, `status` TEXT NOT NULL, `est_input_tokens` INTEGER, `max_output_tokens` INTEGER, `reserved_usd` REAL NOT NULL DEFAULT 0, `input_tokens` INTEGER NOT NULL DEFAULT 0, `cached_tokens` INTEGER NOT NULL DEFAULT 0, `output_tokens` INTEGER NOT NULL DEFAULT 0, `reasoning_tokens` INTEGER NOT NULL DEFAULT 0, `cost_usd` REAL NOT NULL DEFAULT 0, `response_id` TEXT, `latency` REAL, `error` TEXT, `note` TEXT. No foreign keys: the ledger is never touched by anything but the governor.
- **uploads** (columns in this order): `reel_id` INTEGER PRIMARY KEY, `file_id` TEXT NOT NULL, `bytes` INTEGER, `uploaded_at` TEXT. `reel_id` references `reels(id)`.
- **watches** (columns in this order): `reel_id` INTEGER PRIMARY KEY, `status` TEXT NOT NULL, `ledger_id` INTEGER, `prompt_version` TEXT, `raw` TEXT, `error` TEXT, `watched_at` TEXT. `reel_id` references `reels(id)`.
- **logs** (columns in this order): `reel_id` INTEGER NOT NULL, `seq` INTEGER NOT NULL, `clip_id` INTEGER NOT NULL, `kind` TEXT, `summary` TEXT, `setting` TEXT, `people` TEXT, `speech` TEXT, `language` TEXT, `quality` TEXT, `sounds` TEXT, `screen_text` TEXT, `tags` TEXT. Primary key is (`reel_id`, `seq`). `reel_id` references `reels(id)`, `clip_id` references `clips(id)`.
- **moments** (columns in this order): `id` INTEGER PRIMARY KEY, `reel_id` INTEGER NOT NULL, `seq` INTEGER NOT NULL, `clip_id` INTEGER NOT NULL, `kind` TEXT NOT NULL, `reel_time` REAL NOT NULL, `src_time` REAL NOT NULL, `text` TEXT NOT NULL. `reel_id` references `reels(id)`, `clip_id` references `clips(id)`.
- **passes** (columns in this order): `reel_id` INTEGER NOT NULL, `name` TEXT NOT NULL, `status` TEXT NOT NULL, `ledger_id` INTEGER, `found` INTEGER NOT NULL DEFAULT 0, `stored` INTEGER NOT NULL DEFAULT 0, `raw` TEXT, `error` TEXT, `at` TEXT. Primary key is (`reel_id`, `name`). `reel_id` references `reels(id)`.
- **answers** (columns in this order): `id` INTEGER PRIMARY KEY, `question` TEXT NOT NULL, `mode` TEXT NOT NULL, `result` TEXT NOT NULL, `cost_usd` REAL NOT NULL DEFAULT 0, `created_at` TEXT. 
- **scope_rules** (columns in this order): `id` INTEGER PRIMARY KEY, `action` TEXT NOT NULL, `pattern` TEXT NOT NULL, `note` TEXT, `added_at` TEXT NOT NULL. 
- **labels** (columns in this order): `id` INTEGER PRIMARY KEY, `sample` TEXT NOT NULL, `claim` TEXT NOT NULL, `clip_id` INTEGER NOT NULL, `reel_id` INTEGER, `seq` INTEGER, `moment_id` INTEGER, `src_time` REAL, `text` TEXT NOT NULL, `verdict` TEXT, `note` TEXT, `marked_at` TEXT. `clip_id` references `clips(id)`.

## Indexes

- `clips_content_key` on `clips(content_key)`
- `labels_sample` on `labels(sample)`
- `logs_clip` on `logs(clip_id)`
- `moments_clip` on `moments(clip_id)`
- `moments_reel` on `moments(reel_id)`
- `reel_items_clip` on `reel_items(clip_id)`

## Full-text search

A virtual table `search` using FTS5 with the columns `body`, then `kind`, `clip_id`, `reel_id`, `seq`, `src_time` all UNINDEXED, and `tokenize = 'porter unicode61'` (so a search for "dance" finds "dancing").

## Notes

- Standard library only. No network.
- Say in the module's docstring that this file is the source of truth for the schema, and give each table a one-line SQL comment saying what it holds; you know what each stage stores because you wrote the stages.

## Done means

Run this and make every test pass. Do not edit the tests.

```
python3 -m unittest discover -s tests -p "test_db.py" -v
python3 -m unittest discover -s tests -p "test_scope.py"
python3 -m unittest discover -s tests -p "test_governor.py"
python3 -m unittest discover -s tests -p "test_search.py"
```

Then commit only your file (the `-- dailies/db.py` at the end matters):

```
git add dailies/db.py
git commit --author="Muse Code (muse-ember-1.0) <muse-code@invalid>" -m "B19 db: the catalog schema and connection, rewritten by Muse Code" -- dailies/db.py
```

If the commit fails because of `index.lock`, wait 3 seconds and try again (up to 5 times).

Never edit any other file. Never make a network call. If you believe a test or the spec is wrong, stop and report it. The first line of your final answer must be `STATUS: COMMITTED <hash>` or `STATUS: BLOCKED <reason>`, followed by at most 8 lines. Never claim a result you did not run.
