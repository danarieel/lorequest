"""Unit tests for deterministic quest-generation prompt construction."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from lorequest.core.generator import GenRequest  # noqa: E402
from lorequest.core.generator_prompts import (  # noqa: E402
from lorequest.core.generator import GenRequest  # noqa: E402
from lorequest.core.generator_prompts import (  # noqa: E402
    OPTIONS_PER_SCENE,
    SCENE_FIELDS,
    build_brief_messages,
    build_frame_messages,
    build_issues_messages,
    build_review_messages,
    build_scene_messages,
    build_scene_plan_messages,
    frame_schema,
    review_schema,
    scene_schema,
)

class PromptSchemaTests(unittest.TestCase):
    def test_frame_schema_matches_requested_scene_count(self) -> None:
        schema = frame_schema(4)

        self.assertEqual(schema["type"], "object")
        self.assertEqual(schema["properties"]["outline"]["minItems"], 4)
        self.assertEqual(schema["properties"]["outline"]["maxItems"], 4)
        self.assertEqual(set(schema["required"]), set(schema["properties"]))

    def test_scene_schema_requires_all_fields_and_exact_option_count(self) -> None:
        schema = scene_schema()
        options = schema["properties"]["options"]

        self.assertEqual(set(schema["required"]), set(SCENE_FIELDS))
        self.assertEqual(options["minItems"], OPTIONS_PER_SCENE)
        self.assertEqual(options["maxItems"], OPTIONS_PER_SCENE)

    def test_review_schema_requires_machine_readable_review(self) -> None:
        schema = review_schema()

        self.assertEqual(set(schema["required"]), {"ok", "issues"})
        self.assertEqual(
            set(schema["properties"]["issues"]["items"]["required"]),
            {"scene", "problem"},
        )


class PromptBuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.request = GenRequest(
            topic="создай квест про заброшенную обсерваторию",
            scenes=3,
            hero="Алекс",
            tone="mystery",
            language="ru",
        )
        self.frame = {
            "title": "Сигнал с крыши",
            "premise": "Герой ищет источник сигнала.",
            "cast": ["Алекс", "обсерватория", "радио"],
            "narrator_name": "Хранитель",
            "voice": "Спокойный и наблюдательный.",
            "outline": ["Найти вход", "Починить радио", "Ответить на сигнал"],
        }
        self.scenes = [
            {
                "title": "Запертая дверь",
                "body": "Вход заблокирован.",
                "question": "Как поступить?",
                "options": ["Осмотреть замок", "Позвать смотрителя", "Искать окно"],
            }
        ]

    def test_brief_prompt_contains_normalized_theme_and_constraints(self) -> None:
        system, user = build_brief_messages(self.request)

        self.assertIn("Russian", system)
        self.assertIn("заброшенную обсерваторию", user)
        self.assertIn("exactly 3 scenes", user)
        self.assertIn("Алекс", user)

    def test_frame_prompt_includes_optional_design_brief(self) -> None:
        system, user = build_frame_messages(self.request, "Synthetic design brief")

        self.assertIn("JSON object", system)
        self.assertIn("Synthetic design brief", user)
        self.assertIn("outline", user)

    def test_scene_plan_prompt_preserves_previous_scene_context(self) -> None:
        _, user = build_scene_plan_messages(
            self.request,
            self.frame,
            2,
            "The radio starts receiving a signal.",
        )

        self.assertIn("Plan scene 2 of 3", user)
        self.assertIn("The radio starts receiving a signal.", user)

    def test_scene_prompt_includes_plan_and_review_fixes(self) -> None:
        _, user = build_scene_messages(
            self.request,
            self.frame,
            2,
            "The radio starts receiving a signal.",
            plan="Synthetic scene plan",
            fixes="Clarify the transition.",
        )

        self.assertIn("Synthetic scene plan", user)
        self.assertIn("Clarify the transition.", user)
        self.assertIn("exactly 3 different actions", user)

    def test_review_prompt_contains_all_supplied_scenes(self) -> None:
        _, user = build_review_messages(self.request, self.frame, self.scenes)

        self.assertIn("Запертая дверь", user)
        self.assertIn("Осмотреть замок", user)
        self.assertIn("Review this quest critically", user)

    def test_issues_prompt_uses_one_based_scene_numbers(self) -> None:
        _, user = build_issues_messages("Scene 2 has a continuity issue.", 3)

        self.assertIn("1-based number", user)
        self.assertIn("At most 3 issues", user)


if __name__ == "__main__":
    unittest.main()
