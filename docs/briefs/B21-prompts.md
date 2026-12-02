# Brief B21 — `dailies/prompts.py`

Until now this file was written by the director. Now you write it: **`dailies/prompts.py`**. That is the only file you may create or edit. It is not in the working tree; do not look for an older copy in the git history. Read `docs/SPEC.md`, `tests/test_prompts.py`, the five files in `dailies/prompt_text/`, and how `dailies/watch.py` and `dailies/ask.py` use `prompts.` first.

## What is fixed and why

The recorded run read 571 reels with prompt version `v3`. A later question about one of those reels is only served from your prompt cache (at 1/25 of the input price) when the request starts with exactly the same tokens as the first read: same reasoning effort, same output schema, same first user message. So the v3 wording is frozen. It now lives as data in `dailies/prompt_text/<name>.v3.txt` (`watch`, `speech_followup`, `ask_followup`, `plan`, `judge`); the director wrote that wording before the run and you must not change a byte of it. The files have no trailing newline. `tests/test_prompts.py` pins the rendered prompts and the schemas by SHA-256.

Everything else about the module is yours: how the wording is loaded, how the schemas are built, the docstring that explains the cache rule to the next reader.

## Constants

- `PROMPT_VERSION = "v3"`, `EFFORT = "minimal"`, `SCHEMA_NAME = "dailies"`, `PLAN_NAME = "plan"`, `JUDGE_NAME = "judge"`.
- `EMPTY_REPLY = '{"clips": [], "hits": []}'` (exactly this string).
- `KINDS = ["interview", "talking_head", "broll", "event", "performance", "drone", "vlog", "screen", "slate", "graphics", "junk", "other"]`
- `QUALITY = ["dark", "overexposed", "shaky", "out_of_focus", "flat_log", "sideways", "wind_noise", "clipped_audio", "accidental"]`

## Schemas (JSON Schema dicts for structured output)

Every object in every schema has `"additionalProperties": False` and lists **all** of its properties in `"required"`. The tests compare `json.dumps(schema, sort_keys=True)`, so key order does not matter but list order does: `required` lists are in the order given here.

- `SCHEMA`: an object with `clips` and `hits` (required in that order).
  - `clips`: array of objects with, in this order of `required`: `n` (integer), `kind` (string, enum `KINDS`), `summary` (string), `setting` (string), `people` (string), `speech` (string, enum `["none", "some", "lots"]`), `language` (string), `quality` (array of strings with enum `QUALITY`), `moments`, `quotes`, `sounds`, `text`, `tags`.
    - `moments` and `quotes`: arrays of a *timed* object: `tc` (string) and `text` (string), required `["tc", "text"]`.
    - `sounds`, `text`, `tags`: arrays of plain strings.
  - `hits`: array of objects `n` (integer), `tc` (string), `text` (string), required `["n", "tc", "text"]`.
- `PLAN_SCHEMA`: object, required `["groups", "kinds", "want"]`: `groups` is an array of arrays of strings; `kinds` an array of strings with enum `KINDS`; `want` a string with enum `["any", "moments", "quotes", "clips"]`.
- `JUDGE_SCHEMA`: object, required `["picks"]`: `picks` is an array of objects `id` (integer) and `why` (string), required `["id", "why"]`.

A plain string is `{"type": "string"}`, an integer `{"type": "integer"}`, an array `{"type": "array", "items": ...}`, an enum string `{"type": "string", "enum": [...]}`. No other keys (no descriptions, no titles).

## Functions

- `mmss(seconds) -> str`: the clock burned into a reel, `MM:SS`, rounded **down** to a whole second; minutes keep counting past 59 (`3600` → `60:00`).
- `clip_lines(items) -> str`: one line per reel item (dicts or rows with `seq`, `reel_start`, `reel_end`), `<seq + 1>. <mmss(reel_start)>-<mmss(reel_end)>`, joined with `\n`.
- `watch_prompt(items) -> str`: the `watch` wording with `{count}` = number of items and `{lines}` = `clip_lines(items)`.
- `speech_followup() -> str`: the `speech_followup` wording as it is.
- `ask_followup(question) -> str`: the `ask_followup` wording with `{question}` = the question stripped of surrounding whitespace.
- `plan_prompt(question) -> str`: the `plan` wording with `{question}` stripped.
- `candidate_lines(candidates) -> str`: one line per candidate, numbered from 1: `<i> | <kind> | <summary> | <text>`, where summary and text are stripped and None counts as an empty string; joined with `\n`.
- `judge_prompt(question, candidates, top) -> str`: the `judge` wording with `{question}` stripped, `{lines}` = `candidate_lines(candidates)`, `{top}` = `int(top)`.
- `followup_messages(file_id, items, instruction) -> list[dict]`: the `input` list for a follow-up job on a reel that was already watched, exactly three messages:
  1. `{"type": "message", "role": "user", "content": [{"type": "input_file", "file_id": file_id}, {"type": "input_text", "text": watch_prompt(items)}]}` — the first watch, rebuilt exactly;
  2. `{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": EMPTY_REPLY}]}`;
  3. `{"type": "message", "role": "user", "content": [{"type": "input_text", "text": instruction}]}`.

A question from a user may contain `{` and `}`; they must come through unchanged and must never raise.

## Notes

- Standard library only. No network. Find the wording files relative to this module's own file, read them as UTF-8, and fail loudly at import if one is missing. Never read anything under `tests/`.
- The module docstring should explain, for the next reader, the cache rule above in your own words.

## Done means

Run this and make every test pass. Do not edit the tests.

```
python3 -m unittest discover -s tests -p "test_prompts.py" -v
python3 -m unittest discover -s tests -p "test_watch.py"
python3 -m unittest discover -s tests -p "test_ask.py"
```

Then commit only your file (the `-- dailies/prompts.py` at the end matters):

```
git add dailies/prompts.py
git commit --author="Muse Code (muse-ember-1.0) <muse-code@invalid>" -m "B21 prompts: schemas, prompt builders and the cached follow-up shape, rewritten by Muse Code" -- dailies/prompts.py
```

If the commit fails because of `index.lock`, wait 3 seconds and try again (up to 5 times).

Never edit any other file. Never make a network call. If you believe a test or the spec is wrong, stop and report it. The first line of your final answer must be `STATUS: COMMITTED <hash>` or `STATUS: BLOCKED <reason>`, followed by at most 8 lines. Never claim a result you did not run.
