"""Boundary tests for untrusted LLM-generated quest structures."""
from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from lorequest.core.generator import (  # noqa: E402
from lorequest.core.generator import (  # noqa: E402
    GenRequest,
    GenerationError,
    ask_json,
    validate_frame,
    validate_review,
    validate_scene,
)

class GeneratedOutputValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.request = GenRequest(
            topic="a mystery in an abandoned observatory",
            scenes=2,
            hero="Alex",
            language="en",
        )
        self.frame = {
            "title": "The Hidden Signal",
            "narrator_name": "The Keeper",
            "voice": "A calm and thoughtful narrator with a dry sense of humor.",
            "premise": "The hero enters an abandoned observatory and searches for a missing signal.",
            "final_text": "The hero finds the source of the signal and returns home with an answer.",
            "cast": ["Alex", "The Keeper", "The Observatory"],
            "outline": [
                "The hero finds a hidden entrance to the observatory.",
                "The hero discovers the source of the mysterious signal.",
            ],
            "fewshot": [
                {"choice": "Open the door", "reply": "Alex, you open the door carefully."},
                {"choice": "Check the radio", "reply": "Alex, the radio crackles in response."},
            ],
        }
        self.scene = {
            "title": "The Quiet Room",
            "body": "The room is quiet and a small radio begins to crackle near the dusty window.",
            "question": "What do you do next?",
            "options": ["Open the window", "Check the radio", "Search the desk"],
            "custom_label": "Write your own action",
            "custom_prompt": "Describe your next move, Alex.",
            "context": "A radio is receiving a weak signal from somewhere nearby.",
            "instruction": "Keep the reaction calm and observant.",
            "fallback": "Alex, the room seems to respond to your careful move.",
            "image_prompt": "A quiet room with an old radio near the window.",
            "bridge_premise": "",
        }

    def test_frame_rejects_more_than_three_fewshot_examples(self) -> None:
        self.frame["fewshot"] *= 2

        error = validate_frame(self.frame, self.request)

        self.assertIn("2-3 examples", error)

    def test_scene_rejects_non_string_bridge(self) -> None:
        self.scene["bridge_premise"] = ["not", "a", "string"]

        error = validate_scene(self.scene, self.request, 1)

        self.assertIn("must be a string", error)

    def test_final_scene_requires_empty_bridge(self) -> None:
        self.scene["bridge_premise"] = "This should not be used by the final scene."

        error = validate_scene(self.scene, self.request, 2)

        self.assertIn("must be empty", error)


    def test_validation_errors_are_redacted_before_logging(self) -> None:
        class FakeLLM:
            async def chat_json(self, *args, **kwargs):
                return "{}"

        async def run() -> None:
            with self.assertLogs("lorequest.generator", level="WARNING") as captured:
                with self.assertRaises(GenerationError):
                    await ask_json(
                        FakeLLM(),
                        "system",
                        "synthetic input",
                        {},
                        lambda data: "invalid hero 1234567890",
                        "synthetic test",
                    )
            output = "\\n".join(captured.output)
            self.assertIn("[PHONE_REDACTED]", output)
            self.assertNotIn("1234567890", output)

        asyncio.run(run())

    def test_review_rejects_boolean_scene_index(self) -> None:
        data = {"ok": False, "issues": [{"scene": True, "problem": "Invalid scene index"}]}

        error = validate_review(data, 2)

        self.assertIn("needs", error)

    def test_review_rejects_more_than_three_issues(self) -> None:
        data = {
            "ok": False,
            "issues": [
                {"scene": 1, "problem": "Problem number one"},
                {"scene": 1, "problem": "Problem number two"},
                {"scene": 2, "problem": "Problem number three"},
                {"scene": 2, "problem": "Problem number four"},
            ],
        }

        error = validate_review(data, 2)

        self.assertIn("at most 3", error)

    def test_review_rejects_contradictory_success_with_issues(self) -> None:
        data = {"ok": True, "issues": [{"scene": 1, "problem": "A real issue"}]}

        error = validate_review(data, 2)

        self.assertIn("cannot be true", error)


if __name__ == "__main__":
    unittest.main()
