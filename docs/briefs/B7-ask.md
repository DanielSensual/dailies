# Brief B7 — `dailies ask`

You are building one module of Dailies. Read `docs/SPEC.md`, `dailies/db.py`, `dailies/prompts.py`, `dailies/search.py`, `dailies/watch.py`, `dailies/meta.py`, `dailies/governor.py`, `tests/helpers.py` and `tests/test_ask.py` first. Then write **`dailies/ask.py`**. That is the only file you may create or edit.

## What ask does

The editor types a question in plain words. `ask` finds the matching moments in footage that `watch` already logged, and then has Muse Ember **look at the reel again** to confirm each one. Because the reel was already watched with the same schema and effort, that second look is served from Ember's cache at 1/25 of the input price.

Two modes:

- **index** (default): plan keywords -> search the local index -> let the model judge the candidates -> verify the picks on their reels.
- **rewatch**: skip the index and put the question to every watched reel. For questions the written logs cannot answer. It shows its price first.

All prompts and schemas come from `dailies/prompts.py`. Every model call goes through the governor: reserve, call, settle, exactly as `watch.py` does (reply received -> `status="ok"` with its usage; `MetaError` not retryable -> `"failed"`; retryable or any other exception -> `"unknown"`).

## Public API (the tests call these)

```python
def ask(work: str, question: str, *, client=None, governor=None, cap_usd: float = 9.0, top: int = 12,
        verify: bool = True, verify_reels: int = 8, rewatch: bool = False,
        rewatch_kinds: list[str] | None = None, max_cost: float = 0.25, yes: bool = False,
        jobs: int = 8) -> dict: ...
def format_answer(result: dict) -> str: ...
def add_parser(subparsers) -> None: ...   # registers the "ask" subcommand, sets func=run
def run(args) -> int: ...
```

`client` defaults to `MetaClient()` and `governor` to `Governor(work, cap_usd)`; close the governor only if `ask` created it.

### The result dict (both modes)

```python
{"answer_id": int | None, "question": str, "mode": "index" | "rewatch", "plan": dict | None,
 "candidates": int, "results": [result, ...], "calls": int,
 "input_tokens": int, "cached_tokens": int, "output_tokens": int, "cost_usd": float, "seconds": float,
 "stopped_for_budget": bool, "needs_confirmation": bool, "estimate": dict | None}
```

`calls` counts model replies received. The token totals are summed from those replies' `usage` (`cached_tokens` from `input_tokens_details`). `cost_usd` is the governor's `spent()` after minus before.

Each **result** is:

```python
{"rank": int, "source": "index" | "rewatch", "verified": True | False | None, "kind": str, "text": str, "why": str,
 "clip_id": int, "path": str, "relpath": str, "duration": float, "src_time": float,
 "reel_id": int, "seq": int, "reel_time": float}
```

When the run finishes (and was not a price preview) insert a row into `answers` (`question`, `mode`, `result` = `json.dumps` of the whole result dict, `cost_usd`, `created_at = db.now()`), put its id in `answer_id` (set it before dumping), and commit.

### Reel calls (used by verification and by rewatch)

For one reel, with `items` = its `reel_items` rows as dicts in `seq` order and `file_id` from its `uploads` row:

```python
reservation = governor.reserve("ask", ref, watch.estimate_tokens(reel duration), 1500)
reply = client.respond(
    [{"type": "input_file", "file_id": file_id},
     {"type": "input_text", "text": prompts.ask_prompt(items, question)}],
    max_output_tokens=1500, effort=prompts.EFFORT, schema=prompts.SCHEMA,
    schema_name=prompts.SCHEMA_NAME, cache_key="dailies-r%05d" % reel_id)
```

`ref` is `f"verify:reel:{reel_id}"` in index mode and `f"rewatch:reel:{reel_id}"` in rewatch mode. The same schema, effort and cache key as `watch` are what make the cache hit; do not change them.

Read `reply["json"]["hits"]`. Each hit `{"n", "tc", "text"}` belongs to the item with `seq = n - 1`. `t = watch.parse_tc(tc)`. Drop the hit when the item does not exist, `t` is `None`, the text is empty, or `t` is more than 1.0 second outside the item's `reel_start`..`reel_end`. Otherwise clamp `t` into the range: `reel_time = t`, `src_time = src_start + (t - reel_start)`.

Run reel calls in a `ThreadPoolExecutor(jobs)`. Worker threads must not touch SQLite: read everything they need first, on the main thread. If a reservation raises `BudgetExceeded` or `TierExceeded`, set `stopped_for_budget`, start no more reel calls, and keep whatever results already exist.

### Index mode

1. **Plan.** Text-only call: content `[{"type": "input_text", "text": prompts.plan_prompt(question)}]`, `schema=prompts.PLAN_SCHEMA`, `schema_name=prompts.PLAN_NAME`, `effort=prompts.EFFORT`, `max_output_tokens=800`, `cache_key="dailies-plan"`. Reserve it with ref `"plan"`, estimated input `len(prompt text) // 3 + 400` and max output 800. If the reply's `json` is not a dict with a list under `groups`, fall back to `{"groups": [[w] for each word of the question longer than three letters, lower-cased, in order, at most 8], "kinds": [], "want": "any"}` (words are `re.findall(r"\w+", question.lower())`). `plan` in the result is the plan actually used, with exactly the keys `groups`, `kinds`, `want`.
2. **Search.** `search.search(conn, groups, kinds=plan kinds or None, want=plan want, limit=60)`. If that returns nothing and kinds were given, search again without kinds. If still nothing and `want` is not `any`, search again with `want="any"` and no kinds. `candidates` in the result is how many were found. With no candidates, skip steps 3 and 4.
3. **Judge.** Text-only call with `prompts.judge_prompt(question, candidates, top)`, `schema=prompts.JUDGE_SCHEMA`, `schema_name=prompts.JUDGE_NAME`, `effort=prompts.EFFORT`, `max_output_tokens=1200`, `cache_key="dailies-judge"`; reserve with ref `"judge"`, estimated input `len(prompt text) // 3 + 400`, max output 1200. Candidate ids are 1-based positions in the candidate list. Keep picks whose `id` is an `int` in range, first occurrence only, in the order given, at most `top`. If the reply's `json` is not a dict with a list under `picks`, fall back to the first `top` candidates with `why = ""`. Each kept pick becomes a result with `source = "index"`, `verified = None`, `why` from the pick, `text` = the candidate's `text`, and the candidate's `kind`, `clip_id`, `path`, `relpath`, `duration`, `src_time`, `reel_id`, `seq`, `reel_time`.
4. **Verify** (when `verify` is true and there are results). Take the distinct reels of the results in order of first appearance, at most `verify_reels`, and keep those that have an `uploads` row. Make one reel call for each. Then, for each reel that answered:
   - a result on that reel becomes `verified = True` if some hit has the same `seq` and either the result's `kind` is `clip` or `abs(hit reel_time - result reel_time) <= 8.0`; otherwise `verified = False`;
   - a hit that is not within 8.0 seconds of any index result with the same `reel_id` and `seq` becomes a new result with `source = "rewatch"`, `verified = True`, `kind = "moment"`, `why = ""`, `text` = the hit's text, and the clip's `path`, `relpath`, `duration` read from `clips`.
   Results on reels that were not called, or whose call failed, stay `verified = None`.
5. **Order and rank.** First the index results with `verified True` (in pick order), then the `rewatch` results (by `reel_id`, then `reel_time`), then index results with `verified None`, then those with `verified False`. Number `rank` from 1.

### Rewatch mode (`rewatch=True`)

No plan call (`plan` is `None`, `candidates` is 0).

1. Reels: every reel whose `watches.status` is `ok` and that has an `uploads` row, lowest id first. If `rewatch_kinds` is given, only reels that have at least one `logs` row whose `kind` is in the list.
2. Price it: with `t = watch.estimate_tokens(duration)` for each reel, `worst_usd = sum(governor.cost(t, 0, 1500))` and `cached_usd = sum(governor.cost(t, t, 300))` (`governor.cost` is the module-level function). `estimate = {"reels": n, "worst_usd": ..., "cached_usd": ...}`. If `yes` is false and `worst_usd > max_cost`: return now with `needs_confirmation = True`, no results, no calls, no ledger rows and no `answers` row.
3. Otherwise make a reel call for every reel. Every surviving hit becomes a result with `source = "rewatch"`, `verified = True`, `kind = "moment"`, `why = ""`, ordered by `reel_id` then `reel_time`.
4. If there are more than `top` results, make one judge call over them (as in index mode, with each result's clip summary taken from `logs`) and keep only its picks, in its order, with their `why`. With `top` or fewer, no judge call.

`estimate` is `None` in index mode. `needs_confirmation` is `False` except in the price preview.

### `format_answer(result)`

Plain text for the terminal.

- First line: `ask #<answer_id>: "<question>"  $<cost, 4 decimals> · <calls> calls · <P>% of input from cache` where `P` is `round(100 * cached_tokens / input_tokens)` (0 when there was no input).
- Then one line per result: ` <rank>. <tag> <relpath> @ <clock>  <kind> — <text>`, where the tag is `[seen]` for `verified True`, `[index]` for `None`, `[unconfirmed]` for `False`, and the clock is `src_time` as `MM:SS` (or `H:MM:SS` from one hour).
- With no results, a line saying nothing was found.
- For a price preview, instead of results: `rewatch would put this question to <n> reels: about $<cached_usd> if cached, at most $<worst_usd>. Re-run with --yes to spend it.`
- Last line, when there are results: `cut these with: dailies cut --answer <answer_id>`.

### CLI

`python3 -m dailies ask "QUESTION" --work WORK [--top 12] [--no-verify] [--rewatch] [--kinds drone,broll] [--max-cost 0.25] [--yes] [--json] [--cap 9.0] [--jobs 8]`

`--kinds` is the comma-separated `rewatch_kinds`. As in `watch`, build `MetaClient()` inside a `try` first; on `ValueError` print the message (mentioning `MODEL_API_KEY`) to stderr and return 1 before creating a Governor. Print `json.dumps(result, indent=1)` with `--json`, else `format_answer(result)`. Return 2 for a price preview, otherwise 0.

## Implementation notes

- Standard library only. Never call `MetaClient` or `Governor` at import time. Never print the API key.
- Open your own connection with `db.connect(work)` and close it.

## Done means

Run this and make every test pass. Do not edit the tests.

```
python3 -m unittest discover -s tests -p "test_ask.py" -v
```

Then commit only your file:

```
git add dailies/ask.py
git commit --author="Muse Code (muse-ember-1.0) <muse-code@invalid>" -m "B7 ask: plan, search, judge, then verify on the cached reel"
```

If the commit fails because of `index.lock`, wait 3 seconds and try again (up to 5 times).

Never edit any other file. Never make a real network call. If you believe a test, `db.py`, `prompts.py` or the spec is wrong, stop and report it. The first line of your final answer must be `STATUS: COMMITTED <hash>` or `STATUS: BLOCKED <reason>`, followed by at most 8 lines. Never claim a result you did not run.
