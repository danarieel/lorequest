"""Configuration defaults: run with python tests/test_config.py."""
import os
import tempfile
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from lorequest.config import is_local_base_url, load_settings  # noqa: E402


def test_restrictive_defaults_without_config_file():
    old_cwd = Path.cwd()
    keys = ("TELEGRAM_TOKEN", "OPENAI_MODEL", "OPENAI_REVIEW_MODEL", "OPENAI_BASE_URL", "OPENAI_API_KEY")
    old_env = {key: os.environ.get(key) for key in keys}
    try:
        with tempfile.TemporaryDirectory() as tmp:
            os.chdir(tmp)
            os.environ["TELEGRAM_TOKEN"] = "123456:placeholder"
            for key in keys[1:]:
                os.environ.pop(key, None)
            settings = load_settings([])
            assert not Path("config.json").exists()
            assert settings.access == "owner"
            assert settings.create == "owner"
    finally:
        os.chdir(old_cwd)
        for key, value in old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def test_local_endpoint_classification():
    assert is_local_base_url("http://localhost:11434/v1")
    assert is_local_base_url("http://127.0.0.1:1234/v1")
    assert is_local_base_url("http://[::1]:1234/v1")
    assert is_local_base_url("http://llm.local/v1")
    assert not is_local_base_url("https://api.openai.com/v1")


if __name__ == "__main__":
    test_restrictive_defaults_without_config_file()
    test_local_endpoint_classification()
    print("ok configuration tests")
