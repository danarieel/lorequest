"""Configuration defaults: run with python tests/test_config.py."""
import os
import tempfile
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from lorequest.config import load_settings  # noqa: E402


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


if __name__ == "__main__":
    test_restrictive_defaults_without_config_file()
    print("ok test_restrictive_defaults_without_config_file")
