# Brief B16 — `dailies mcp`

You are building one module of Dailies. Read `docs/SPEC.md`, `dailies/db.py`, `dailies/governor.py`, `dailies/ask.py` (`ask()`), `dailies/search.py` (`clip_card`, `stats`), `dailies/cut.py` (`cut()`), `tests/helpers.py` and `tests/test_mcp.py` first. Then write **`dailies/mcp.py`**. That is the only file you may create or edit.

## What it is

An MCP server over stdio, so that any agent (Muse Code first of all) can use the owner's footage as a tool: find moments, read a clip's log, cut a reel, check the totals. It is a thin layer over `ask`, `search` and `cut`. The agent gets a small spending **allowance** per session that the budget governor enforces.

## The protocol (MCP, JSON-RPC 2.0 over stdio)

- One JSON object per line on stdin; one JSON object per line on stdout (no embedded newlines). Nothing else may ever be written to stdout: send any log line to stderr.
- A message with an `id` is a request and gets exactly one response `{"jsonrpc": "2.0", "id": <same id>, "result": ...}` or `{"jsonrpc": "2.0", "id": <same id>, "error": {"code": int, "message": str}}`. A message without an `id` is a notification and never gets a response.
- A line that is not valid JSON gets `{"jsonrpc": "2.0", "id": null, "error": {"code": -32700, "message": "Parse error"}}`.
- Methods:
  - `initialize` → `{"protocolVersion": v, "capabilities": {"tools": {"listChanged": false}}, "serverInfo": {"name": "dailies", "version": "0.1.0"}, "instructions": <one paragraph telling an agent what the tools are for, that results carry an answer_id for cut_reel, and the session allowance in dollars>}`. `v` is the client's `params.protocolVersion` when it is one of `2025-06-18`, `2025-03-26`, `2024-11-05`; otherwise `2025-06-18`.
  - `ping` → `{}`.
  - `tools/list` → `{"tools": [...]}`, each with `name`, `description` and `inputSchema` (a JSON Schema object with `type: "object"`, `properties`, `required`, `additionalProperties: false`).
  - `tools/call` with `params.name` and `params.arguments` → a tool result (below). An unknown tool name → error code `-32602`.
  - Any other method with an `id` → error code `-32601` (`Method not found`).
  - `notifications/initialized`, `notifications/cancelled` and any other notification → no response.
- A **tool result** is `{"content": [{"type": "text", "text": <readable summary>}], "structuredContent": <dict>, "isError": bool}`. A tool that fails (bad arguments, missing clip, no API key, nothing could be cut) returns `isError: true` with the reason in the text and `structuredContent: {"error": <reason>}`; that is not a protocol error.

## Public API (the tests call these)

```python
class McpServer:
    def __init__(self, work: str, *, client=None, cap_usd: float = 9.0, allowance_usd: float = 0.05): ...
    def handle(self, message: dict) -> dict | None: ...    # one request/notification -> its response, or None
    def serve(self, stdin, stdout) -> None: ...             # read lines until EOF, write responses, flush each one
    def close(self) -> None: ...                            # closes the governor
def add_parser(subparsers) -> None: ...   # registers the "mcp" subcommand, sets func=run
def run(args) -> int: ...
```

**Budget.** Create `Governor(work, cap_usd)`, remember `start_spent = governor.spent()`, then set `governor.cap_usd = min(cap_usd, start_spent + allowance_usd)`. Every paid call made through this server therefore stops at the allowance. `session_spent_usd` is always `governor.spent() - start_spent`.

**Client.** When `client` is None, create `MetaClient()` the first time a paid tool needs it and keep it. If that raises `ValueError`, the tool returns `isError: true` with a text that mentions `MODEL_API_KEY`. Free tools never need a client.

Open a fresh `db.connect(work)` per tool call and close it. Clips whose `skip_reason` is `'excluded'` are never reported in any form.

## Tools

Write the descriptions for an agent that has never seen this project: say what the tool does, what it costs, and what to pass to the next tool.

### `find_footage` (paid: about a tenth of a cent)

Arguments: `question` (string, required), `verify` (boolean, default true), `max_results` (integer 1..20, default 8).

Run `ask.ask(work, question, client=<client>, governor=<governor>, top=max_results, verify=verify, rewatch=False)`. Return `structuredContent`:

```python
{"answer_id": int, "question": str, "cost_usd": float, "stopped_for_budget": bool,
 "results": [{"rank": int, "clip_id": int, "file": <relpath>, "at": <src_time rounded to 0.1>, "clock": <src_time as MM:SS, or H:MM:SS from one hour>,
              "kind": str, "text": str, "verified": True | False | None, "duration": <clip duration>, "portrait": bool}, ...]}
```

(`portrait`: the clip's `height > width`, read from `clips`.) The text lists the results one per line with rank, file, clock, the verified mark and the text, and ends with a line naming the `answer_id` to pass to `cut_reel`. When `stopped_for_budget` is true, the text must say so plainly, using the word "budget", and that the results are keyword matches from the logs that were not re-checked.

### `clip_details` (free)

Arguments: `clip_id` (integer, required). From `search.clip_card`. `structuredContent`:

```python
{"clip_id", "file": <relpath>, "duration", "width", "height", "portrait": bool,
 "parts": [{"summary", "kind", "setting", "people", "quality", "tags", "src_start", "src_end"}, ...],
 "moments": [{"kind", "at", "clock", "text"}, ...]}     # in src_time order, at = src_time rounded to 0.1
```

Missing or excluded clip → `isError: true`.

### `cut_reel` (free: local ffmpeg)

Arguments: `answer_id` (integer) **or** `picks` (array of `{"answer_id": integer, "rank": integer}`, in the order the reel should play), never both and never neither; plus `title` (string), `size` (string, default `"auto"`: portrait canvas when most shots are portrait), `label` (boolean, default false: burn the source file name and time into each shot), `max_items` (integer, default 12), `pre` (number, default 1.0), `post` (number, default 4.0).

- With `answer_id`: it must exist in `answers`; cut it.
- With `picks`: for each pick, load that answer's stored result JSON and the result with that `rank` (missing answer or rank → `isError`). Copy those results in pick order and renumber their `rank` from 1. Insert a new `answers` row: `question = title or "agent selection"`, `mode = "agent"`, `result = json.dumps({"question": ..., "mode": "agent", "results": [...]})`, `cost_usd = 0`, `created_at = db.now()`. Cut that new answer.
- Cut with `cut.cut(work, answer_id, size=size, label=label, max_items=max_items, pre=pre, post=post)`. When it produced no file → `isError: true`.
- `structuredContent`: `{"answer_id": <the answer that was cut>, "out": <absolute path of the MP4>, "duration", "segments", "skipped", "size"}`; text: `Cut <segments> shots, <duration, 1 decimal> s -> <out>`.

### `footage_stats` (free)

No arguments. `structuredContent`: everything from `search.stats(conn)` (`clips_logged`, `reels_logged`, `hours_logged`, `moments`, `quotes`, `kinds`) plus `clips_in_scope` (clips with `skip_reason` NULL), `hours_in_scope`, `spent_usd` (`governor.spent()`), `budget_usd` (10.0), `session_spent_usd`, `session_allowance_usd` (the `allowance_usd` argument). Text: a few readable lines.

## CLI

`python3 -m dailies mcp --work WORK [--cap 9.0] [--allowance 0.05]`

Build the server (without a client: it is created lazily as above), print one line to stderr (`mcp: dailies ready on stdio, allowance $<allowance>`), `serve(sys.stdin, sys.stdout)` until EOF, `close()`, return 0.

## Done means

Run this and make every test pass. Do not edit the tests.

```
python3 -m unittest discover -s tests -p "test_mcp.py" -v
```

Then commit only your file (the `-- dailies/mcp.py` at the end matters: another session may share the index):

```
git add dailies/mcp.py
git commit --author="Muse Code (muse-ember-1.0) <muse-code@invalid>" -m "B16 mcp: the footage as tools for any agent, with a spending allowance" -- dailies/mcp.py
```

If the commit fails because of `index.lock`, wait 3 seconds and try again (up to 5 times).

Never edit any other file. Never make a real network call (the tests use a fake client). If you believe a test, `db.py` or the spec is wrong, stop and report it. The first line of your final answer must be `STATUS: COMMITTED <hash>` or `STATUS: BLOCKED <reason>`, followed by at most 8 lines. Never claim a result you did not run.
