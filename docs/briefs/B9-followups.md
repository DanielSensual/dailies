# Brief B9 — follow-up passes that hit the cache

Read the module docstring of `dailies/prompts.py` first: it states what we measured about Muse Ember's prompt cache. In short, a second request about a reel is served from cache (1/25 of the input price) **only when it is sent as a continuation of the first watch**: the identical first user message, a short assistant turn, then the new instruction. `prompts.followup_messages(file_id, items, instruction)` builds exactly that list.

Then read `dailies/meta.py`, `dailies/watch.py`, `dailies/ask.py`, `dailies/db.py` (new `passes` table), and the tests `tests/test_meta.py`, `tests/test_watch.py`, `tests/test_ask.py`. The tests were updated for this brief and several fail right now; your job is to make them all pass.

You may edit only **`dailies/meta.py`**, **`dailies/watch.py`** and **`dailies/ask.py`**.

## 1. `meta.py`: send a full message list

Add a method that takes the whole `input` list instead of one user message:

```python
def respond_messages(self, messages: list[dict], *, max_output_tokens: int, effort: str = "minimal",
                     schema: dict | None = None, schema_name: str = "result",
                     cache_key: str | None = None, timeout: float = 300) -> dict: ...
```

It behaves exactly like `respond` (same body keys, retries and return value) except that `input` is `messages` as given. Make `respond(content, ...)` build `[{"type": "message", "role": "user", "content": content}]` and delegate to it, so there is one code path.

## 2. `watch.py`: a second pass for spoken lines

Right after a reel's first read succeeds, while that read is still in Ember's cache, ask the same reel for every spoken line. This gives the index the full dialogue for almost no input cost.

- New keyword argument `speech: bool = True` on `watch()`, and a CLI flag `--no-speech` that turns it off.
- The second pass runs in the same worker, immediately after the first reply, when `speech` is true, the first reply was `ok`, and at least one of its `clips` has `speech` equal to `"some"` or `"lots"`.
- Reserve it with `governor.reserve("watch", f"reel:{reel_id}:speech", estimate_tokens(duration) + 600, 4000)`, then call

  ```python
  client.respond_messages(
      prompts.followup_messages(file_id, items, prompts.speech_followup()),
      max_output_tokens=4000, effort=prompts.EFFORT, schema=prompts.SCHEMA,
      schema_name=prompts.SCHEMA_NAME, cache_key="dailies-r%05d" % reel_id)
  ```

  and settle it by the same rules as the first read (reply received -> `ok` with its usage; `MetaError` not retryable -> `failed`; retryable or any other exception -> `unknown`).
- A budget refusal of the second pass (`BudgetExceeded` / `TierExceeded`) sets `stopped_for_budget` and stops new reels, but the reel's first-pass log is kept and counts as watched.
- The main thread stores the first pass exactly as before, then the second pass:
  - Write a `passes` row (`INSERT OR REPLACE`) with `name = 'speech'`: `status` is `ok` when the reply's `json` is a dict with a list under `"hits"`, `invalid` when a reply arrived but is unusable, `error` when the request failed; plus `ledger_id`, `found` (number of hits returned), `stored`, `raw` (the reply JSON text, or the broken text), `error` (short message including the HTTP status for a `MetaError`) and `at = db.now()`.
  - For an `ok` pass, map each hit `{"n", "tc", "text"}` to its reel item exactly like first-pass quotes (item `seq = n - 1`; `parse_tc`; drop it when the item does not exist, the time is unreadable, the text is empty, or the time is more than 1.0 second outside the item's range; otherwise clamp and compute `src_time`).
  - If at least one line survives: delete the reel's existing `quote` rows from `moments` and its `quote` rows from `search`, then insert the surviving lines as `quote` rows in both (same columns as first-pass quotes). The second pass is the better transcript, so it replaces the first pass's quotes. If no line survives, leave the first-pass quotes alone.
- A reel with no speech gets no second pass and no `passes` row.
- `watch()`'s result gains two integers: `speech_passes` (second passes that ended `ok`) and `lines` (quote lines stored by them). `watched`, `invalid` and `failed` keep describing the first read only.
- The CLI summary line gains the lines count:
  `watch: 12 watched, 0 invalid, 1 failed, 3 already done | 418 spoken lines | 0.55 h of footage | $0.0213 this run | $0.0811 of $9.00 spent`

## 3. `ask.py`: reel calls become continuations

Every reel call (verification in index mode and the sweep in rewatch mode) changes from a single-message prompt to a continuation:

```python
reservation = governor.reserve("ask", ref, watch.estimate_tokens(reel duration) + 600, 1500)
reply = client.respond_messages(
    prompts.followup_messages(file_id, items, prompts.ask_followup(question)),
    max_output_tokens=1500, effort=prompts.EFFORT, schema=prompts.SCHEMA,
    schema_name=prompts.SCHEMA_NAME, cache_key="dailies-r%05d" % reel_id)
```

The rewatch price preview uses the same estimate: `t = watch.estimate_tokens(duration) + 600` in both `worst_usd` and `cached_usd`. `prompts.ask_prompt` no longer exists. Nothing else about `ask` changes.

## Done means

Run the whole suite and make every test pass. Do not edit any test.

```
python3 -m unittest discover -s tests -v
```

Then commit only your three files:

```
git add dailies/meta.py dailies/watch.py dailies/ask.py
git commit --author="Muse Code (muse-ember-1.0) <muse-code@invalid>" -m "B9 follow-ups: spoken-lines pass and ask verification as cached continuations"
```

If the commit fails because of `index.lock`, wait 3 seconds and try again (up to 5 times).

Never edit any other file. Never make a real network call. If you believe a test, `db.py`, `prompts.py` or the spec is wrong, stop and report it. The first line of your final answer must be `STATUS: COMMITTED <hash>` or `STATUS: BLOCKED <reason>`, followed by at most 8 lines. Never claim a result you did not run.
