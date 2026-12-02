"""Acceptance tests for `dailies/prompts.py` (brief B21). No network.

The recorded run (571 reels, Nov 30) was read with prompt version v3. Every follow-up about
those reels is only served from Ember's cache when the request starts with exactly the same
tokens, so the v3 wording, schemas and message shape are pinned here by hash.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dailies import prompts  # noqa: E402

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "prompts_v3.json")
ITEMS = [{"seq": 0, "reel_start": 0.0, "reel_end": 61.4}, {"seq": 1, "reel_start": 61.4, "reel_end": 180.0}]
CANDS = [{"kind": "broll", "summary": " A chef plates pasta. ", "text": "steam rises"},
         {"kind": "interview", "summary": None, "text": None}]


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def dumped(value) -> str:
    return json.dumps(value, sort_keys=True)


class PromptsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        with open(FIXTURE, encoding="utf-8") as fh:
            cls.want = json.load(fh)

    def test_constants(self) -> None:
        for name, value in self.want["constants"].items():
            self.assertEqual(getattr(prompts, name), value, name)

    def test_schemas_are_the_recorded_ones(self) -> None:
        for name in ("SCHEMA", "PLAN_SCHEMA", "JUDGE_SCHEMA"):
            self.assertEqual(sha(dumped(getattr(prompts, name))), self.want["sha256"][name], name)

    def test_schemas_are_strict(self) -> None:
        def walk(node) -> None:
            if isinstance(node, dict):
                if node.get("type") == "object":
                    self.assertIs(node.get("additionalProperties"), False)
                    self.assertEqual(sorted(node["required"]), sorted(node["properties"]))
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)
        for name in ("SCHEMA", "PLAN_SCHEMA", "JUDGE_SCHEMA"):
            walk(getattr(prompts, name))

    def test_prompt_texts_are_the_recorded_ones(self) -> None:
        got = {
            "watch_prompt": prompts.watch_prompt(ITEMS),
            "speech_followup": prompts.speech_followup(),
            "ask_followup": prompts.ask_followup("  a chef laughing "),
            "plan_prompt": prompts.plan_prompt(" drone shots of water "),
            "judge_prompt": prompts.judge_prompt(" someone says budget ", CANDS, 5),
        }
        for name, text in got.items():
            self.assertEqual(sha(text), self.want["sha256"][name], name)

    def test_followup_starts_with_the_first_watch_message(self) -> None:
        messages = prompts.followup_messages("file_abc", ITEMS, "do X")
        self.assertEqual(sha(dumped(messages)), self.want["sha256"]["followup_messages"])
        first = messages[0]["content"]
        self.assertEqual(first[0], {"type": "input_file", "file_id": "file_abc"})
        self.assertEqual(first[1]["text"], prompts.watch_prompt(ITEMS))
        self.assertEqual(messages[-1]["content"][0]["text"], "do X")

    def test_clock_and_lines(self) -> None:
        self.assertEqual(prompts.mmss(0), "00:00")
        self.assertEqual(prompts.mmss(61.9), "01:01")
        self.assertEqual(prompts.mmss(3599.99), "59:59")
        self.assertEqual(prompts.mmss(3600), "60:00")
        self.assertEqual(prompts.clip_lines(ITEMS), "1. 00:00-01:01\n2. 01:01-03:00")
        self.assertEqual(prompts.clip_lines([]), "")

    def test_candidate_lines(self) -> None:
        self.assertEqual(prompts.candidate_lines(CANDS),
                         "1 | broll | A chef plates pasta. | steam rises\n2 | interview |  | ")

    def test_questions_with_braces_do_not_break_formatting(self) -> None:
        self.assertIn("{weird} {0}", prompts.ask_followup("{weird} {0}"))
        self.assertIn("{weird} {0}", prompts.plan_prompt("{weird} {0}"))
        self.assertIn("{weird} {0}", prompts.judge_prompt("{weird} {0}", CANDS, 3))


if __name__ == "__main__":
    unittest.main()
