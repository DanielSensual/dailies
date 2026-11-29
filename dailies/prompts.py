"""Prompts and the output schema for every Muse Ember call Dailies makes.

How the prompt cache behaves with video (measured, see trace/probes/):

- A reel's first read is billed at the full input rate.
- A later request reuses that read only if it starts with exactly the same tokens:
  the same reasoning effort, the same output schema, and the same first user message
  (the reel, then the watch instruction).
- So every follow-up about a reel is sent as a CONTINUATION of that first exchange:
  the identical first user message, a short assistant turn, then the new instruction.
  Sent that way, 98.7% of a follow-up's input is served from cache on the very first
  follow-up, at 1/25 of the input price. A fresh single-message prompt about the same
  reel gets no discount at all.

That is why one schema carries both the first-watch log ("clips") and the answers to
follow-up jobs ("hits"), and why `followup_messages` rebuilds the first message exactly.
"""

from __future__ import annotations

PROMPT_VERSION = "v3"
EFFORT = "minimal"
SCHEMA_NAME = "dailies"

KINDS = ["interview", "talking_head", "broll", "event", "performance", "drone", "vlog",
         "screen", "slate", "graphics", "junk", "other"]
QUALITY = ["dark", "overexposed", "shaky", "out_of_focus", "flat_log", "sideways",
           "wind_noise", "clipped_audio", "accidental"]

_TIMED = {
    "type": "object", "additionalProperties": False, "required": ["tc", "text"],
    "properties": {"tc": {"type": "string"}, "text": {"type": "string"}},
}
_STRINGS = {"type": "array", "items": {"type": "string"}}

SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["clips", "hits"],
    "properties": {
        "clips": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["n", "kind", "summary", "setting", "people", "speech", "language",
                         "quality", "moments", "quotes", "sounds", "text", "tags"],
            "properties": {
                "n": {"type": "integer"},
                "kind": {"type": "string", "enum": KINDS},
                "summary": {"type": "string"},
                "setting": {"type": "string"},
                "people": {"type": "string"},
                "speech": {"type": "string", "enum": ["none", "some", "lots"]},
                "language": {"type": "string"},
                "quality": {"type": "array", "items": {"type": "string", "enum": QUALITY}},
                "moments": {"type": "array", "items": _TIMED},
                "quotes": {"type": "array", "items": _TIMED},
                "sounds": _STRINGS,
                "text": _STRINGS,
                "tags": _STRINGS,
            },
        }},
        "hits": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["n", "tc", "text"],
            "properties": {"n": {"type": "integer"}, "tc": {"type": "string"}, "text": {"type": "string"}},
        }},
    },
}


def mmss(seconds: float) -> str:
    """Seconds as the MM:SS clock burned into a reel (rounded down to a whole second)."""
    total = int(seconds)
    return "%02d:%02d" % (total // 60, total % 60)


def clip_lines(items: list[dict]) -> str:
    """One line per reel item: `<number>. MM:SS-MM:SS`, numbered from 1 in reel order."""
    return "\n".join(
        "%d. %s-%s" % (int(item["seq"]) + 1, mmss(item["reel_start"]), mmss(item["reel_end"]))
        for item in items
    )


WATCH_TEMPLATE = """You are logging raw footage for a film editor. This video is a watch reel: {count} clip(s) played back to back. A clock is burned into the top-left corner as R<reel number> MM:SS. The clips sit at these clock times:

{lines}

Watch and listen to the whole reel. Fill "clips" with one entry per clip, in the same order, with "n" set to the clip number above. Leave "hits" as an empty list.

For each clip:
- kind: the best fit from the allowed list. "junk" is an accidental or unusable recording. "slate" is a clapper or a spoken take label.
- summary: one plain sentence saying what happens.
- setting: where it is, in a few words.
- people: who is on camera, by role and clothing only. Never guess a name; use a name only if it is spoken or written on screen. Empty string if nobody.
- speech: none, some or lots. language: codes for the spoken languages such as "en", "es" or "en+es"; empty string if none.
- quality: problems an editor should know about, from the allowed list; empty list if the clip is fine. "sideways" means the picture is rotated 90 degrees. "flat_log" means washed-out, ungraded log footage.
- moments: things an editor would want to find later: an action, an arrival, a reaction, a reveal, a camera move, a change of shot. At most 8 per clip. A static shot where nothing changes gets one moment or none. Each has "tc", the clock time when it starts as MM:SS, and "text" in at most 14 words.
- quotes: spoken lines worth keeping, word for word in the language spoken, each with the clock time "tc" when the line starts. Prefer complete sentences that make sense on their own. At most 10 per clip. Only words you clearly hear.
- sounds: non-speech audio you hear, such as music, applause, laughter, wind, traffic.
- text: readable signs, titles or captions in the picture. Never the burned-in clock.
- tags: 3 to 8 lowercase search keywords.

Every "tc" must be a clock time read from the picture that falls inside that clip's range. Report only what you actually see and hear. If you are not sure, leave it out."""


EMPTY_REPLY = '{"clips": [], "hits": []}'

SPEECH_FOLLOWUP = """Second job on the same reel. Leave "clips" as an empty list. Fill "hits" with every spoken line you can clearly hear, in order, one entry per sentence or complete thought. Each has "n", the clip number; "tc", the clock time when the line starts as MM:SS, read from the picture and inside that clip's range; and "text", the words exactly as spoken, in the language spoken. Leave out filler sounds and anything you cannot make out. Do not describe the picture. At most 60 lines."""

ASK_FOLLOWUP = """Another job on the same reel. The editor is looking for: {question}

Leave "clips" as an empty list. Fill "hits" with every moment that truly matches what the editor is looking for, at most 12. Each hit has "n", the clip number; "tc", the clock time when the match starts as MM:SS, read from the picture and inside that clip's range; and "text", at most 16 words saying exactly what matches. If nothing matches, return an empty list. Do not stretch: a near miss is not a hit."""


def watch_prompt(items: list[dict]) -> str:
    """The first-watch instruction for a reel with these items (rows of reel_items, in seq order)."""
    return WATCH_TEMPLATE.format(count=len(items), lines=clip_lines(items))


def speech_followup() -> str:
    """Instruction for the second pass: every spoken line, with its clock time."""
    return SPEECH_FOLLOWUP


def ask_followup(question: str) -> str:
    """Instruction that puts an editor's question to a reel that was already watched."""
    return ASK_FOLLOWUP.format(question=question.strip())


def followup_messages(file_id: str, items: list[dict], instruction: str) -> list[dict]:
    """The `input` list for a follow-up job on a reel.

    The first message is rebuilt exactly as `watch` sent it, so the request starts with
    the same tokens as the first read and is served from Ember's cache.
    """
    return [
        {"type": "message", "role": "user", "content": [
            {"type": "input_file", "file_id": file_id},
            {"type": "input_text", "text": watch_prompt(items)},
        ]},
        {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": EMPTY_REPLY}]},
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": instruction}]},
    ]


# --- Text-only calls used by `dailies ask` -------------------------------------------------

PLAN_NAME = "plan"
PLAN_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["groups", "kinds", "want"],
    "properties": {
        "groups": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}},
        "kinds": {"type": "array", "items": {"type": "string", "enum": KINDS}},
        "want": {"type": "string", "enum": ["any", "moments", "quotes", "clips"]},
    },
}

PLAN_TEMPLATE = """You turn a film editor's request into a keyword search over footage logs.

Every clip has a log: a one-sentence summary, the setting, the people (by clothing and role), tags, sounds, on-screen text, timed moments (short descriptions of what happens) and timed quotes (spoken lines, word for word). The search matches whole words with stemming, so "dance" also finds "dancing". A group is a set of words that must all appear in the same log entry. An entry matches when any one group matches.

The editor is looking for: {question}

Return:
- groups: 3 to 8 keyword groups, most specific first. Use the words a logger would have written: concrete nouns and verbs, one to three words per group. Put synonyms in separate groups. If the editor wants something that was said, use words from the likely spoken line.
- kinds: restrict to these clip kinds only when the request clearly names one (for example "drone shots" means ["drone"]); otherwise an empty list.
- want: "quotes" for something that was said, "moments" for something that happens, "clips" for whole clips or shots, otherwise "any"."""

JUDGE_NAME = "judge"
JUDGE_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["picks"],
    "properties": {"picks": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["id", "why"],
        "properties": {"id": {"type": "integer"}, "why": {"type": "string"}},
    }}},
}

JUDGE_TEMPLATE = """A film editor is looking for: {question}

These are candidate entries from the footage logs, one per line, as: id | kind | what the clip is | the entry

{lines}

Pick the entries that truly match what the editor is looking for, best first, at most {top}. Skip near misses, and skip an entry that repeats a moment you already picked. For each pick return its "id" and "why" in at most 12 words. If nothing matches, return an empty list."""


def plan_prompt(question: str) -> str:
    return PLAN_TEMPLATE.format(question=question.strip())


def candidate_lines(candidates: list[dict]) -> str:
    """Number the candidates from 1: `id | kind | clip summary | entry text`."""
    return "\n".join(
        "%d | %s | %s | %s" % (i + 1, c["kind"], (c.get("summary") or "").strip(), (c.get("text") or "").strip())
        for i, c in enumerate(candidates)
    )


def judge_prompt(question: str, candidates: list[dict], top: int) -> str:
    return JUDGE_TEMPLATE.format(question=question.strip(), lines=candidate_lines(candidates), top=int(top))
