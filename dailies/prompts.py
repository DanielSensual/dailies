"""Prompts and structured-output schemas for watching reels and asking follow-ups.

Caching rule for the next reader: the recorded run (571 reels) was read with
prompt version v3, and a later question about one of those reels is only served
from the prompt cache (at 1/25 of the input price) when the new request starts
with exactly the same tokens as the original watch -- same reasoning effort,
same output schema, same first user message. That is why the v3 wording is
frozen as data files (``dailies/prompt_text/*.v3.txt``): editing a single byte
of it would make every stored reel un-cacheable and orphan the recorded run.
``followup_messages`` therefore rebuilds the original first message byte-for-
byte (the same file handle plus the same watch prompt) and replays the canned
empty reply before the new instruction, so the shared prefix stays identical
and the follow-up rides the cache. A new wording means a new ``PROMPT_VERSION``
and new wording files, never an edit of the v3 ones.
"""

from __future__ import annotations

import math
import os
import re

PROMPT_VERSION = "v3"
EFFORT = "minimal"
SCHEMA_NAME = "dailies"
PLAN_NAME = "plan"
JUDGE_NAME = "judge"

EMPTY_REPLY = '{"clips": [], "hits": []}'

KINDS = ["interview", "talking_head", "broll", "event", "performance", "drone",
         "vlog", "screen", "slate", "graphics", "junk", "other"]

QUALITY = ["dark", "overexposed", "shaky", "out_of_focus", "flat_log",
           "sideways", "wind_noise", "clipped_audio", "accidental"]


def _str() -> dict:
    return {"type": "string"}


def _int() -> dict:
    return {"type": "integer"}


def _arr(items: dict) -> dict:
    return {"type": "array", "items": items}


def _enum(values: list) -> dict:
    return {"type": "string", "enum": list(values)}


def _obj(properties: dict, required: list) -> dict:
    return {"type": "object", "properties": properties, "required": list(required),
            "additionalProperties": False}


_TIMED = _obj({"tc": _str(), "text": _str()}, ["tc", "text"])

SCHEMA = _obj(
    {
        "clips": _arr(_obj(
            {
                "n": _int(),
                "kind": _enum(KINDS),
                "summary": _str(),
                "setting": _str(),
                "people": _str(),
                "speech": _enum(["none", "some", "lots"]),
                "language": _str(),
                "quality": _arr(_enum(QUALITY)),
                "moments": _arr(_TIMED),
                "quotes": _arr(_TIMED),
                "sounds": _arr(_str()),
                "text": _arr(_str()),
                "tags": _arr(_str()),
            },
            ["n", "kind", "summary", "setting", "people", "speech", "language",
             "quality", "moments", "quotes", "sounds", "text", "tags"],
        )),
        "hits": _arr(_obj(
            {"n": _int(), "tc": _str(), "text": _str()},
            ["n", "tc", "text"],
        )),
    },
    ["clips", "hits"],
)

PLAN_SCHEMA = _obj(
    {
        "groups": _arr(_arr(_str())),
        "kinds": _arr(_enum(KINDS)),
        "want": _enum(["any", "moments", "quotes", "clips"]),
    },
    ["groups", "kinds", "want"],
)

JUDGE_SCHEMA = _obj(
    {"picks": _arr(_obj({"id": _int(), "why": _str()}, ["id", "why"]))},
    ["picks"],
)


def _load(name: str) -> str:
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prompt_text",
                        f"{name}.{PROMPT_VERSION}.txt")
    with open(path, encoding="utf-8") as fh:
        return fh.read()


_WATCH = _load("watch")
_SPEECH_FOLLOWUP = _load("speech_followup")
_ASK_FOLLOWUP = _load("ask_followup")
_PLAN = _load("plan")
_JUDGE = _load("judge")

_PLACEHOLDER = re.compile(r"\{(count|lines|question|top)\}")


def _fill(template: str, values: dict) -> str:
    return _PLACEHOLDER.sub(lambda m: str(values[m.group(1)]), template)


def _clean(value) -> str:
    if value is None:
        return ""
    return str(value).strip()


def mmss(seconds) -> str:
    total = math.floor(float(seconds))
    minutes, secs = divmod(total, 60)
    return f"{minutes:02d}:{secs:02d}"


def clip_lines(items) -> str:
    return "\n".join(
        f"{int(item['seq']) + 1}. {mmss(item['reel_start'])}-{mmss(item['reel_end'])}"
        for item in items
    )


def watch_prompt(items) -> str:
    return _fill(_WATCH, {"count": len(items), "lines": clip_lines(items)})


def speech_followup() -> str:
    return _SPEECH_FOLLOWUP


def ask_followup(question) -> str:
    return _fill(_ASK_FOLLOWUP, {"question": _clean(question)})


def plan_prompt(question) -> str:
    return _fill(_PLAN, {"question": _clean(question)})


def candidate_lines(candidates) -> str:
    lines = []
    for i, cand in enumerate(candidates, start=1):
        kind = cand.get("kind")
        if kind is None:
            kind = ""
        lines.append(f"{i} | {kind} | {_clean(cand.get('summary'))} | {_clean(cand.get('text'))}")
    return "\n".join(lines)


def judge_prompt(question, candidates, top) -> str:
    return _fill(_JUDGE, {"question": _clean(question), "lines": candidate_lines(candidates),
                          "top": int(top)})


def followup_messages(file_id, items, instruction) -> list[dict]:
    return [
        {"type": "message", "role": "user", "content": [
            {"type": "input_file", "file_id": file_id},
            {"type": "input_text", "text": watch_prompt(items)},
        ]},
        {"type": "message", "role": "assistant", "content": [
            {"type": "output_text", "text": EMPTY_REPLY},
        ]},
        {"type": "message", "role": "user", "content": [
            {"type": "input_text", "text": instruction},
        ]},
    ]
