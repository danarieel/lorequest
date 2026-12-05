"""Regression tests for bugs found during the repository audit."""
from pathlib import Path
import os
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from lorequest.core.llm import LLM
from lorequest.core.pack import Pack
from lorequest.core.store import Store, StoreError
from lorequest.config import load_settings


def test_security_sensitive_defaults_are_owner_only():
    with tempfile.TemporaryDirectory() as tmp:
        previous = Path.cwd()
        try:
            os.chdir(tmp)
            with patch.dict(os.environ, {"TELEGRAM_TOKEN": "test-token"}, clear=True):
                settings = load_settings(["--config", "missing.json"])
            assert settings.access == "owner"
            assert settings.create == "owner"
        finally:
            os.chdir(previous)


def test_reviewer_initialization_does_not_recurse():
    pack = Pack.load(ROOT / "packs/lighthouse")
    writer = LLM(pack, "http://localhost/v1", "writer-model", reviewer_model="reviewer-model")

    assert writer.model == "writer-model"
    assert writer.reviewer is not writer
    assert writer.reviewer.model == "reviewer-model"
    assert writer.reviewer.reviewer is writer.reviewer


def test_player_validation_is_request_scoped():
    pack = Pack.load(ROOT / "packs/lighthouse")
    llm = LLM(pack, "http://localhost/v1", "test-model")
    llm.required = ""

    assert llm.valid("A sufficiently long reply addressed to Ada.", required_substring="Ada")
    assert not llm.valid("A sufficiently long reply addressed to Ada.", required_substring="Bob")
    assert llm.required == ""


def test_clean_normalizes_whitespace():
    pack = Pack.load(ROOT / "packs/lighthouse")
    llm = LLM(pack, "http://localhost/v1", "test-model")

    assert llm.clean("  one   two\n three  ") == "one two three"


def test_pack_image_paths_cannot_escape_pack_directory():
    pack = Pack.load(ROOT / "packs/lighthouse")
    assert pack.image_path("cover.png") == (ROOT / "packs/lighthouse" / "cover.png").resolve()
    assert pack.image_path("../../.env") is None
    assert pack.image_path(None) is None


def test_store_writes_atomically_and_preserves_state():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "state.json"
        store = Store(path)
        store.save_stage(101, "landing")
        store.set_name(101, "Alex")

        assert store.stage(101) == "landing"
        assert store.name(101) == "Alex"
        assert list(Path(tmp).glob(".state.json.*.tmp")) == []


def test_corrupt_store_fails_closed_without_overwriting_data():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "state.json"
        original = '{"stages": '
        path.write_text(original, encoding="utf-8")
        store = Store(path)

        try:
            store.update(stages={"101": "landing"})
        except StoreError:
            pass
        else:
            raise AssertionError("corrupt state must raise StoreError")

        assert path.read_text(encoding="utf-8") == original
        assert list(Path(tmp).glob(".state.json.*.tmp")) == []


def test_store_rejects_non_object_json():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "state.json"
        path.write_text("[]", encoding="utf-8")
        try:
            Store(path).load()
        except StoreError:
            pass
        else:
            raise AssertionError("the state root must be a JSON object")


def test_store_rejects_malformed_nested_sections():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "state.json"
        path.write_text('{"stages": []}', encoding="utf-8")
        try:
            Store(path).load()
        except StoreError:
            pass
        else:
            raise AssertionError("malformed nested state must raise StoreError")


def test_forget_user_removes_all_user_scoped_data_only():
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(Path(tmp) / "state.json")
        for uid in (101, 202):
            store.save_stage(uid, "landing")
            store.set_pack(uid, "lighthouse")
            store.set_lang(uid, "en")
            store.set_name(uid, f"Hero {uid}")

        store.forget_user(101)

        assert store.stage(101) is None
        assert store.pack_of(101) is None
        assert store.lang(101) is None
        assert store.name(101) is None
        assert store.stage(202) == "landing"
        assert store.pack_of(202) == "lighthouse"
        assert store.lang(202) == "en"
        assert store.name(202) == "Hero 202"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
