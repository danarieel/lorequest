"""Tests for per-user runtime state defaults."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

# Imports from the source tree are intentionally resolved after adding src to sys.path.
import unittest

from lorequest.bot.session import UserRuntime  # noqa: E402


class UserRuntimeTests(unittest.TestCase):
    def test_mutable_state_is_not_shared_between_instances(self) -> None:
        first = UserRuntime(pack=None, llm=None)
        second = UserRuntime(pack=None, llm=None)

        first.used_facts.append("synthetic fact")
        first.history.append({"role": "user", "content": "synthetic"})
        first.phrase_bag.append("continue")

        self.assertEqual(second.used_facts, [])
        self.assertEqual(second.history, [])
        self.assertEqual(second.phrase_bag, [])
        self.assertIsNone(second.last_phrase)


if __name__ == "__main__":
    unittest.main()
