# Brief B4 — Meta Model API client and budget governor

You are building two modules of Dailies. Read `docs/SPEC.md`, `dailies/db.py`, `tests/helpers.py`, `tests/test_meta.py` and `tests/test_governor.py` first. Then write **`dailies/meta.py`** and **`dailies/governor.py`**. Those are the only files you may create or edit.

The whole project runs on ten dollars of API credit, and spending more disqualifies it. These two modules are what make overspending impossible, so correctness matters more than cleverness.

## `dailies/governor.py` — the budget governor

Every paid request is **reserved** at its worst-case price before it is sent and **settled** at its real price after the reply. A request that could push spending past the cap is refused before it leaves the machine.

```python
MODEL = "muse-ember-1.0"
MAX_INPUT_TOKENS = 190_000          # requests above 200K input tokens are billed at 3x; stay well under
PRICE_IN, PRICE_CACHED, PRICE_OUT = 0.10, 0.004, 0.50    # USD per million tokens

class BudgetExceeded(Exception): ...
class TierExceeded(Exception): ...

def cost(input_tokens: int, cached_tokens: int, output_tokens: int) -> float: ...

class Governor:
    def __init__(self, work: str, cap_usd: float = 9.00): ...
    def reserve(self, stage: str, ref: str, est_input_tokens: int, max_output_tokens: int) -> int: ...
    def settle(self, reservation_id: int, usage: dict | None, *, status: str = "ok",
               response_id: str | None = None, latency: float | None = None, error: str | None = None) -> float: ...
    def record(self, stage: str, ref: str, *, input_tokens: int, cached_tokens: int, output_tokens: int,
               reasoning_tokens: int = 0, note: str | None = None) -> float: ...
    def spent(self) -> float: ...
    def reserved(self) -> float: ...
    def remaining(self) -> float: ...
    def summary(self) -> dict: ...
    def close(self) -> None: ...
```

- `cost()` = `((input - cached) * PRICE_IN + cached * PRICE_CACHED + output * PRICE_OUT) / 1e6`. `cached_tokens` is a subset of `input_tokens`. Reasoning tokens are already included in output tokens.
- All state is the `ledger` table (see `db.py`). The governor owns one SQLite connection opened with `db.connect(work)` using `check_same_thread=False` semantics: open your own connection with `sqlite3.connect(db.db_path(work), check_same_thread=False)` **after** calling `db.connect(work).close()` to make sure the schema exists, set `row_factory = sqlite3.Row`, and guard **every** method with one `threading.Lock` so that reserve and settle are atomic across threads. Commit after every change.
- `reserve`: first, if `est_input_tokens > MAX_INPUT_TOKENS` raise `TierExceeded`. Then `worst = cost(est_input_tokens, 0, max_output_tokens)`. If `spent() + reserved() + worst > cap_usd + 1e-9` raise `BudgetExceeded`. Otherwise insert a ledger row with `status='reserved'`, `model=MODEL`, the estimates and `reserved_usd=worst`, and return its `id`. A refused request leaves no row.
- `settle` updates that row and returns the cost it recorded:
  - `status="ok"` with a `usage` dict from the API (`input_tokens`, `output_tokens`, `input_tokens_details.cached_tokens`, `output_tokens_details.reasoning_tokens`; missing parts count as 0): store the token counts and `cost_usd = cost(...)`.
  - `status="failed"` (the API rejected the request, nothing was billed): `cost_usd = 0`.
  - `status="unknown"` (timeout or crash, it may have been billed): `cost_usd = reserved_usd`, the pessimistic assumption.
  - In every case set `reserved_usd = 0`, and store `response_id`, `latency`, `error`.
- `record` inserts a row with `status='external'` for usage that happened outside the governor (for example a Muse Code build session) and returns its cost.
- `spent()` = sum of `cost_usd` over all rows. `reserved()` = sum of `reserved_usd` over rows with `status='reserved'`. `remaining()` = `cap_usd - spent() - reserved()`.
- On construction, any row still `status='reserved'` is left over from a run that died. Convert each to `status='unknown'` with `cost_usd = reserved_usd` and `reserved_usd = 0`. (So: only one Governor per work directory may be alive at a time.)
- `summary()` returns `{"<stage>": {"calls", "input_tokens", "cached_tokens", "output_tokens", "reasoning_tokens", "cost_usd"}, ..., "total": {same keys}, "cap_usd", "spent_usd", "reserved_usd", "remaining_usd"}`. `calls` counts rows whose status is not `reserved`.
- Every row's `ts` is `db.now()`.

## `dailies/meta.py` — the API client

A thin standard-library client for the Meta Model API. It can only ever call Muse Ember.

```python
MODEL = "muse-ember-1.0"
BASE_URL = "https://api.meta.ai/v1"

class MetaError(Exception):
    status: int        # HTTP status, or 0 when the request never got an HTTP reply
    body: str          # response body text (may be empty)
    retryable: bool    # True for 429, 5xx and network failures

class MetaClient:
    def __init__(self, api_key: str | None = None, base_url: str = BASE_URL, transport=None,
                 sleep=time.sleep, model: str = MODEL, max_attempts: int = 5): ...
    def respond(self, content: list[dict], *, max_output_tokens: int, effort: str = "minimal",
                schema: dict | None = None, schema_name: str = "result",
                cache_key: str | None = None, timeout: float = 300) -> dict: ...
    def upload(self, path: str, timeout: float = 600) -> str: ...
    def count_tokens(self, content: list[dict], timeout: float = 60) -> int: ...
```

- `model` must equal `MODEL`; anything else raises `ValueError`. `api_key` defaults to the `MODEL_API_KEY` environment variable; if neither is set raise `ValueError`. Never print or log the key.
- `transport` is a callable `transport(method, url, headers, body, timeout) -> (status, headers, body_bytes)` that raises `OSError` when the network fails. The default transport uses `urllib.request` and must return (not raise) for HTTP error statuses: catch `urllib.error.HTTPError` and return its code, headers and body. `urllib.error.URLError` is already an `OSError`.
- Every request sends `Authorization: Bearer <key>`.
- **Retries** (shared by all three methods): up to `max_attempts` tries. Retry on status 429, any 5xx, and `OSError`. Before each retry call `sleep(delay)` where `delay = min(30, 0.5 * 2 ** attempt_index) + random.uniform(0, 0.25)`, and if the reply had a `Retry-After` header (any letter case) with a number, `delay = max(delay, that number)`. Any other status of 400 or above raises `MetaError(retryable=False)` at once. When the tries run out raise `MetaError(retryable=True)` with the last status (0 for a network failure).
- `respond` POSTs JSON to `<base_url>/responses` with exactly these keys:
  `model`, `input` = `[{"type": "message", "role": "user", "content": content}]`, `max_output_tokens`, `reasoning` = `{"effort": effort}`, `store` = `false`; plus `prompt_cache_key` = `cache_key` and `prompt_cache_retention` = `"24h"` only when `cache_key` is given; plus `text` = `{"format": {"type": "json_schema", "name": schema_name, "schema": schema, "strict": true}}` only when `schema` is given. Header `Content-Type: application/json`.
  It returns `{"text", "json", "usage", "id", "status", "latency", "headers"}`: `text` is every `output_text` part of every `message` item in the reply's `output`, concatenated; `json` is `json.loads(text)` when a schema was given and the text parses, else `None`; `usage` is the reply's usage dict (or `{}`); `latency` is seconds for the successful attempt; `headers` is the reply headers with lower-cased names. A reply whose `status` is `incomplete` is returned normally, not raised.
- `upload` POSTs `multipart/form-data` to `<base_url>/files` with two parts: a field `purpose` = `user_data`, and a file part `name="file"; filename="<base name>"` with a `Content-Type` chosen from the extension (`.mp4` video/mp4, `.mp3` audio/mpeg, `.wav` audio/wav, `.jpg`/`.jpeg` image/jpeg, `.png` image/png, otherwise application/octet-stream). Build the body by hand with a random boundary, CRLF line endings, and the closing `--<boundary>--`. Returns the `id` from the JSON reply.
- `count_tokens` POSTs `{"model": MODEL, "input": [the same message wrapper]}` to `<base_url>/responses/input_tokens` and returns `input_tokens` as an int.

## Done means

Run these and make every test pass. Do not edit the tests.

```
python3 -m unittest discover -s tests -p "test_governor.py" -v
python3 -m unittest discover -s tests -p "test_meta.py" -v
```

Then commit only your two files:

```
git add dailies/meta.py dailies/governor.py
git commit --author="Muse Code (muse-ember-1.0) <muse-code@invalid>" -m "B4 meta + governor: Ember-only API client and a hard budget wall"
```

If the commit fails because of `index.lock`, wait 3 seconds and try again (up to 5 times).

Never edit any other file. Never make a real network call. If you believe a test, `db.py` or the spec is wrong, stop and report it. The first line of your final answer must be `STATUS: COMMITTED <hash>` or `STATUS: BLOCKED <reason>`, followed by at most 8 lines. Never claim a result you did not run.
