"""Tests for per-user runtime state defaults."""
from __future__ import annotations

import sys
import unittest
from types import SimpleNamespace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from lorequest.bot.session import RuntimeRegistry, UserRuntime  # noqa: E402
from lorequest.core.llm import LLM  # noqa: E402
from lorequest.core.pack import Pack  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
PACK = Pack.load(ROOT / "packs" / "template")


def make_llm() -> LLM:
    return LLM(PACK, "http://localhost/v1", "synthetic-model")

class UserRuntimeTests(unittest.TestCase):
    def test_mutable_state_is_not_shared_between_instances(self) -> None:
        first = UserRuntime(pack=PACK, llm=make_llm())
        second = UserRuntime(pack=PACK, llm=make_llm())

        first.used_facts.append("synthetic fact")
        first.history.append({"role": "user", "content": "synthetic"})
        first.phrase_bag.append("continue")

        self.assertEqual(second.used_facts, [])
        self.assertEqual(second.history, [])
        self.assertEqual(second.phrase_bag, [])
        self.assertIsNone(second.last_phrase)


    def test_runtime_registry_caches_users_independently(self) -> None:
        class FakeStore:
            def pack_of(self, user_id: int) -> None:
                return None

            def model_of(self, user_id: int) -> None:
                return None

        class FakePackRegistry:
            def load(self, pack_id: str):
                return None

        settings = SimpleNamespace(
            model="synthetic-model",
            base_url="http://localhost/v1",
            api_key="",
            review_model="",
        )
        sessions = RuntimeRegistry(
            pack=PACK,
            llm=make_llm(),
            settings=settings,
            store=FakeStore(),
            registry=FakePackRegistry(),
        )
        first = sessions.for_user(101)
        second = sessions.for_user(202)

        self.assertIs(sessions.for_user(None), sessions.default)
        self.assertIs(sessions.for_user(101), first)
        self.assertIsNot(first, second)
        first.used_facts.append("private fact")
        self.assertEqual(second.used_facts, [])

if __name__ == "__main__":
    unittest.main()
