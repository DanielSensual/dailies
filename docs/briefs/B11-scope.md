# Brief B11 — `dailies scope`

You are building one module of Dailies. Read `docs/SPEC.md`, `dailies/db.py`, `dailies/cli.py`, `dailies/watch.py` (only `store_log`), `tests/helpers.py` and `tests/test_scope.py` first. Then write **`dailies/scope.py`**. That is the only file you may create or edit.

## Why it exists

The person who owns the footage decides which of it Muse Ember may watch: their own shoots yes, client work no. That decision is privacy, so it must be a real command, stored in the catalog, and it must survive every later scan. A clip outside the scope gets `skip_reason = 'excluded'`, and every later stage (`mezz`, `reels`, `watch`) already ignores clips whose `skip_reason` is not NULL.

Rules live in the `scope_rules` table (see `db.py`): `id`, `action` (`include` or `exclude`), `pattern`, `note`, `added_at`.

## Matching

- `is_glob(pattern) -> bool`: True when the pattern contains `*`, `?` or `[`.
- `matches(pattern, path) -> bool`:
  - a glob matches with `fnmatch.fnmatchcase(path, pattern)` (so `*` also crosses `/`);
  - any other pattern is a file or folder: it matches when `path == pattern` or `path.startswith(pattern + "/")`. So `/v/Dances` matches `/v/Dances/a.mp4` but never `/v/Dancesx/a.mp4`.
- `in_scope(rules, path) -> bool`, where `rules` is a list of dicts with at least `action` and `pattern`, in id order: the **last** rule whose pattern matches decides (`include` → True, `exclude` → False). When no rule matches: True if the list has no `include` rule at all, otherwise False. So the first include rule turns the scope into an allowlist, and with no rules everything is in scope.

## Rules

- `add_rule(conn, action, pattern, note=None, *, commit=True) -> int`: `action` must be `include` or `exclude`, else `ValueError`. Normalise the pattern: `os.path.expanduser` first. A glob must then start with `/` or `*`, else `ValueError` (a relative glob is ambiguous). A non-glob pattern becomes `os.path.abspath(...)` (this also drops a trailing `/`). Insert with `added_at = db.now()`, commit unless `commit=False`, return the new id.
- `rules(conn) -> list[dict]`: every rule as a dict with `id`, `action`, `pattern`, `note`, `added_at`, ordered by id.
- `remove_rule(conn, rule_id, *, commit=True) -> bool`: delete it; False when there was no such rule.

## `apply(conn, *, dry_run=False) -> dict`

Brings every clip's `skip_reason` and `dup_of` in line with the rules.

1. Load the rules. Read every clip: `id`, `path`, `content_key`, `duration`, `skip_reason`, `dup_of`.
2. A clip whose `skip_reason` is anything other than NULL, `duplicate` or `excluded` (`too_short`, `graphics`, `unreadable`) is left exactly as it is.
3. Every other clip that is not `in_scope` gets `skip_reason = 'excluded'`; its `dup_of` is left as it is.
4. The in-scope ones are deduplicated among themselves: group by `content_key` (a clip whose `content_key` is NULL is a group of its own), sort each group by `path`; the first gets `skip_reason = NULL, dup_of = NULL`, every other gets `skip_reason = 'duplicate', dup_of = <id of the first>`. This is scan's rule restricted to the scope, so an own copy of a file is watched even when a client copy of the same file sorts first.
5. Reels. A reel is *stale* when one of its `reel_items` belongs to a clip that is now `excluded`. For each stale reel, in id order:
   - if it has a `watches` row with `status = 'ok'`, it was already watched: keep the reel, add its id to `watched_stale`, and delete the excluded clips' rows for that reel from `logs`, `moments` and `search` (match on `reel_id` and `clip_id`). `purged_logs` counts the deleted `logs` rows.
   - otherwise remove it so it can never be uploaded: delete its rows from `uploads`, `watches`, `passes`, `logs`, `moments`, `search` and `reel_items` (by `reel_id`) and from `reels` (by `id`), and delete the file at `reels.path` when it exists and lies inside the work directory. The work directory is the folder that holds the catalog: `os.path.dirname` of the `file` column of the `PRAGMA database_list` row named `main`. Add the id to `reels_removed`. The clips in it go back to the pool and `dailies reels` packs them again.
   - Never touch `ledger`.
6. Unless `dry_run`, write the changed clips (only rows whose `skip_reason` or `dup_of` actually change) and the reel changes, then commit. With `dry_run` write nothing at all and return what would happen.

Return:

```python
{"rules": int,             # number of rules
 "in_scope": int,          # clips with skip_reason NULL afterwards
 "in_scope_hours": float,  # their total duration / 3600 (NULL duration counts as 0)
 "excluded": int,          # clips with skip_reason 'excluded' afterwards
 "duplicates": int,        # clips with skip_reason 'duplicate' afterwards
 "changed": int,           # clips whose skip_reason or dup_of changed
 "newly_excluded": int,    # clips that became 'excluded' (were not before)
 "newly_included": int,    # clips that were 'excluded' and no longer are
 "reels_removed": [int], "watched_stale": [int], "purged_logs": int}
```

`after_scan(work) -> dict | None`: open `db.connect(work)`; when there is at least one rule, return `apply(conn)`; otherwise return None. Close the connection. `dailies/cli.py` calls this after every successful `scan`, because scan's own dedupe can hand the original back to an excluded copy.

## `listing(conn) -> dict`

What Ember may see:

```python
{"rules": rules(conn),
 "groups": [{"label": str, "rule_id": int | None, "clips": int, "hours": float}, ...],
 "in_scope": int, "in_scope_hours": float, "excluded": int, "excluded_hours": float}
```

Groups cover the clips with `skip_reason IS NULL`. When there is at least one include rule, a clip belongs to the include rule that decided it (the last matching rule), labelled with that rule's pattern. With no include rules, group by the clip's `root` (label = root, `rule_id` None). Sort groups by hours, most first, then by label.

## CLI

```
python3 -m dailies scope --work WORK [--include PATH_OR_GLOB]... [--exclude PATH_OR_GLOB]...
                         [--remove RULE_ID]... [--note TEXT] [--apply] [--dry-run] [--list] [--json]
```

- Add every `--include` rule (in the order given), then every `--exclude` rule (in the order given), each with `--note`; then remove every `--remove` id. Use `commit=False` for these.
- If any rule was added or removed, or `--apply` was given: run `apply(conn, dry_run=args.dry_run)`. With `--dry-run`, roll the rule changes back afterwards (`conn.rollback()`), otherwise commit them.
- Output with `--json`: one JSON object `{"applied": <apply result or null>, "listing": <listing dict, or null after a dry run>}`.
- Plain output: when apply ran, one line `scope: <changed> clips changed (<newly_excluded> newly excluded, <newly_included> back in scope) | <in_scope> clips in scope, <in_scope_hours, 2 decimals> h | <excluded> excluded`, starting with `scope (dry run):` instead of `scope:` for a dry run, plus a line each for removed reels and watched stale reels when there are any. Then, unless it was a dry run, the listing: one line per rule (`  #<id> <action> <pattern>`), one line per group (`  <hours, 6.2f> h <clips, 5d> clips  <label>`) and a total line for in scope and excluded.
- With no options at all it just prints the listing.
- `ValueError` from a rule: message to stderr, exit 1. Otherwise exit 0.

## Notes

- Standard library only (`fnmatch`, `os`, `json`, `argparse`). No network.
- `apply` must be fast on 10,000 clips: read everything once, compute in Python, write only what changed.
- Open your own connection with `db.connect(work)` in `run` and `after_scan`, and close it.

## Done means

Run this and make every test pass. Do not edit the tests.

```
python3 -m unittest discover -s tests -p "test_scope.py" -v
```

Then commit only your file (the `-- dailies/scope.py` at the end matters: another session may share the index):

```
git add dailies/scope.py
git commit --author="Muse Code (muse-ember-1.0) <muse-code@invalid>" -m "B11 scope: the footage owner's include and exclude rules, applied to the catalog" -- dailies/scope.py
```

If the commit fails because of `index.lock`, wait 3 seconds and try again (up to 5 times).

Never edit any other file. Never make a network call. If you believe a test, `db.py`, `cli.py` or the spec is wrong, stop and report it. The first line of your final answer must be `STATUS: COMMITTED <hash>` or `STATUS: BLOCKED <reason>`, followed by at most 8 lines. Never claim a result you did not run.
