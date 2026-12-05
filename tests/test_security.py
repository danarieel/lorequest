"""Synthetic security and persistence regression tests."""
from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from lorequest.config import load_settings  # noqa: E402
from lorequest.core.llm import LLM  # noqa: E402
from lorequest.core.pack import Pack, PackError  # noqa: E402
from lorequest.core.redaction import redact_sensitive  # noqa: E402
from lorequest.core.store import Store, StoreError  # noqa: E402


class SettingsSecurityTests(unittest.TestCase):
    def assert_invalid_config(self, config: dict, expected_message: str) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            config_path = Path(temporary) / "config.json"
            config_path.write_text(json.dumps(config), encoding="utf-8")
            previous = Path.cwd()
            try:
                os.chdir(temporary)
                with patch.dict(os.environ, {"TELEGRAM_TOKEN": "123456:synthetic-token"}, clear=True):
                    with self.assertRaises(SystemExit) as raised:
                        load_settings([])
            finally:
                os.chdir(previous)

        self.assertIn(expected_message, str(raised.exception))

    def test_allowed_ids_must_be_an_array_before_conversion(self) -> None:
        self.assert_invalid_config({"allowed_ids": 123}, "allowed_ids must be a JSON array")

    def test_boolean_user_ids_are_rejected(self) -> None:
        self.assert_invalid_config({"owner_id": True}, "owner_id must be an integer")
        self.assert_invalid_config({"allowed_ids": [True]}, "allowed_ids must contain integers")

    def test_optional_string_settings_reject_non_string_values(self) -> None:
        self.assert_invalid_config({"api_key": 123}, "api_key must be a string")
        self.assert_invalid_config({"api_key": None}, "api_key must be a string")

    def test_fresh_install_defaults_to_owner_only(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            previous = Path.cwd()
            try:
                os.chdir(temporary)
                with patch.dict(os.environ, {"TELEGRAM_TOKEN": "123456:synthetic-token"}, clear=True):
                    settings = load_settings([])
            finally:
                os.chdir(previous)

        self.assertEqual(settings.access, "owner")
        self.assertEqual(settings.create, "owner")


    def test_environment_overrides_dotenv_values(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            Path(temporary, ".env").write_text(
                "TELEGRAM_TOKEN=123456:dotenv-token",
                encoding="utf-8",
            )
            previous = Path.cwd()
            try:
                os.chdir(temporary)
                with patch.dict(
                    os.environ,
                    {"TELEGRAM_TOKEN": "654321:environment-token"},
                    clear=True,
                ):
                    settings = load_settings([])
            finally:
                os.chdir(previous)

        self.assertEqual(settings.token, "654321:environment-token")
        self.assertEqual(settings.token_source, "environment variable")

    def test_config_example_uses_restrictive_defaults(self) -> None:
        config = json.loads((ROOT / "config.example.json").read_text(encoding="utf-8"))
        self.assertEqual(config["access"], "owner")
        self.assertEqual(config["create"], "owner")


class StoreSecurityTests(unittest.TestCase):
    def test_corrupt_state_is_preserved_and_reported(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "state.json"
            original = "{not valid json"
            path.write_text(original, encoding="utf-8")
            store = Store(path)

            with self.assertRaises(StoreError):
                store.load()

            self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_non_object_and_invalid_sections_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "state.json"
            store = Store(path)
            for payload in ('[]', '{"stages": []}', '{"names": {"7": 42}}'):
                path.write_text(payload, encoding="utf-8")
                with self.subTest(payload=payload), self.assertRaises(StoreError):
                    store.load()

    def test_forget_user_removes_all_user_scoped_sections(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = Store(Path(temporary) / "state.json")
            for section, setter in (
                ("stages", store.save_stage),
                ("packs", store.set_pack),
                ("langs", store.set_lang),
                ("names", store.set_name),
                ("models", store.set_model),
            ):
                setter(101, "private-value")
                setter(202, "keep-value")

            store.forget_user(101)
            state = store.load()
            for section in ("stages", "packs", "langs", "names", "models"):
                self.assertNotIn("101", state[section])
                self.assertEqual(state[section]["202"], "keep-value")

    def test_write_is_valid_json_and_leaves_no_temporary_file(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "state.json"
            store = Store(path)
            store.save_stage(101, "landing")

            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["stages"]["101"], "landing")
            self.assertEqual(list(Path(temporary).glob("*.tmp")), [])


class LLMConfigurationTests(unittest.TestCase):
    def test_reviewer_does_not_recursively_construct_itself(self) -> None:
        pack = Pack.load(ROOT / "packs" / "template")
        llm = LLM(pack, "http://localhost/v1", "writer", reviewer_model="reviewer")

        self.assertEqual(llm.reviewer.model, "reviewer")
        self.assertIs(llm.reviewer.reviewer, llm.reviewer)



    def test_player_name_validation_is_request_scoped(self) -> None:
        pack = Pack.load(ROOT / "packs" / "template")
        llm = LLM(pack, "http://localhost/v1", "writer")
        self.assertTrue(llm.valid("A sufficiently long response mentioning Alice.", "alice"))
        self.assertTrue(llm.valid("A sufficiently long response mentioning Bob.", "bob"))
        self.assertFalse(llm.valid("A sufficiently long response mentioning Alice.", "bob"))


class PackValidationSecurityTests(unittest.TestCase):
    def setUp(self) -> None:
        source = ROOT / "packs" / "template" / "pack.yaml"
        self.data = yaml.safe_load(source.read_text(encoding="utf-8"))
        self.root = source.parent

    def test_non_mapping_location_is_rejected(self) -> None:
        data = copy.deepcopy(self.data)
        data["locations"][0] = "not-a-location"
        with self.assertRaises(PackError):
            Pack(data, self.root)

    def test_non_list_options_are_rejected(self) -> None:
        data = copy.deepcopy(self.data)
        data["locations"][0]["options"] = "one, two"
        with self.assertRaises(PackError):
            Pack(data, self.root)

    def test_invalid_regex_is_reported_as_pack_error(self) -> None:
        data = copy.deepcopy(self.data)
        data["easter_eggs"] = [{"reply": "synthetic", "patterns": ["["]}]
        with self.assertRaises(PackError):
            Pack(data, self.root)


    def test_falsey_invalid_optional_sections_are_rejected(self) -> None:
        for section, value in (
            ("facts", 0),
            ("easter_eggs", 0),
            ("validation", 0),
            ("free_chat", 0),
            ("hints", 0),
            ("secret_ending", {}),
        ):
            data = copy.deepcopy(self.data)
            data[section] = value
            with self.subTest(section=section), self.assertRaises(PackError):
                Pack(data, self.root)

    def test_falsey_non_list_easter_egg_triggers_are_rejected(self) -> None:
        data = copy.deepcopy(self.data)
        data["easter_eggs"] = [{"reply": "synthetic", "triggers": 0, "patterns": ["^hello$"]}]
        with self.assertRaises(PackError):
            Pack(data, self.root)

    def test_image_traversal_is_rejected(self) -> None:
        data = copy.deepcopy(self.data)
        data["locations"][0]["image"] = "../outside.png"
        with self.assertRaises(PackError):
            Pack(data, self.root)


class RedactionTests(unittest.TestCase):
    def test_credentials_and_common_pii_are_masked(self) -> None:
        source = (
            "Authorization: Bearer syntheticBearerToken123456 "
            "TELEGRAM_TOKEN=123456:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi "
            "OPENAI_API_KEY=sk-proj-syntheticKey0123456789 "
            "contact=user@example.test phone=+1 (202) 555-0199"
        )
        redacted = redact_sensitive(source)

        self.assertNotIn("syntheticBearerToken123456", redacted)
        self.assertNotIn("123456:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi", redacted)
        self.assertNotIn("sk-proj-syntheticKey0123456789", redacted)
        self.assertNotIn("user@example.test", redacted)
        self.assertNotIn("202) 555-0199", redacted)
        self.assertIn("[REDACTED]", redacted)
        self.assertIn("[EMAIL_REDACTED]", redacted)
        self.assertIn("[PHONE_REDACTED]", redacted)

if __name__ == "__main__":
    unittest.main()
