# Brief B12 — one budget across processes

You are changing one module of Dailies. Read `docs/SPEC.md`, `dailies/db.py`, `dailies/governor.py` and `tests/test_governor.py` first. Then edit **`dailies/governor.py`**. That is the only file you may edit.

## The problem

The governor is the hard wall that keeps the whole project under its $10 budget. It works inside one process, but soon two processes will share one work directory: the local page (`dailies serve`) running a watch, and a `dailies ask` typed in a terminal. Two things break:

1. `reserve` reads the totals and then inserts, as two steps. Another process can insert between them, so both pass the check and together go over the cap. `test_processes_cannot_overspend` shows it today: six processes against a cap that allows ten reservations got twelve.
2. On start-up the governor turns *every* `reserved` row into `unknown`. A second process starting up would do that to the first one's calls that are still in flight.

## What to change

- Keep every public name, signature and behaviour that the existing tests use (`cost`, `MODEL`, `MAX_INPUT_TOKENS`, the prices, `BudgetExceeded`, `TierExceeded`, `reserve`, `settle`, `record`, `spent`, `reserved`, `remaining`, `summary`, `close`). Keep the thread lock.
- Constructor: `Governor(work, cap_usd=9.00, stale_after=900.0)`.
- Open the SQLite connection with `timeout=60`, `check_same_thread=False` and `isolation_level=None` (autocommit), then manage transactions yourself: every write (the start-up conversion, `reserve`, `settle`, `record`) runs inside `BEGIN IMMEDIATE` … `COMMIT`, with `ROLLBACK` if anything raises in between. Keep `PRAGMA journal_mode=WAL` and `PRAGMA foreign_keys=ON`.
- `reserve`: the tier check first, as now (no transaction needed). Then, under the thread lock, `BEGIN IMMEDIATE`, read spent and reserved, refuse with `BudgetExceeded` (after `ROLLBACK`) when the new worst case would pass the cap, otherwise insert the row and `COMMIT`. `BEGIN IMMEDIATE` takes SQLite's write lock before the read, so no other process can slip a reservation in between.
- Start-up: convert to `unknown` only the `reserved` rows whose `ts` is at least `stale_after` seconds old: `cutoff = (datetime.now(timezone.utc) - timedelta(seconds=stale_after)).strftime("%Y-%m-%dT%H:%M:%SZ")` (the same format as `db.now()`, so strings compare correctly), and convert rows with `ts <= cutoff`, exactly as today: `status='unknown'`, `cost_usd = reserved_usd`, `reserved_usd = 0`. Younger rows stay `reserved` and keep counting through `reserved()`, so a crash can never hide spend.
- `spent`, `reserved`, `remaining` and `summary` keep reading the database each time, so they see what other processes wrote.

## Done means

Run these and make every test pass. Do not edit the tests.

```
python3 -m unittest discover -s tests -p "test_governor.py" -v
python3 -m unittest discover -s tests -p "test_watch.py"
python3 -m unittest discover -s tests -p "test_ask.py"
```

Then commit only your file (the `-- dailies/governor.py` at the end matters: another session may share the index):

```
git add dailies/governor.py
git commit --author="Muse Code (muse-ember-1.0) <muse-code@invalid>" -m "B12 governor: one budget across processes (atomic reserve, only stale reservations expire)" -- dailies/governor.py
```

If the commit fails because of `index.lock`, wait 3 seconds and try again (up to 5 times).

Never edit any other file. Never make a network call. If you believe a test, `db.py` or the spec is wrong, stop and report it. The first line of your final answer must be `STATUS: COMMITTED <hash>` or `STATUS: BLOCKED <reason>`, followed by at most 8 lines. Never claim a result you did not run.
