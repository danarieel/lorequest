"""Settings: .env + config.json + command-line flags. No code edits needed."""
from __future__ import annotations

import argparse
import json
import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit


@dataclass
class Settings:
    token: str
    owner_id: int
    model: str
    base_url: str
    api_key: str
    reset: bool
    access: str
    allowed_ids: frozenset[int]
    token_source: str
    operator_language: str
    pack_dir: Path
    data_dir: Path
    create: str = "owner"
    generated_dir: Path = Path("packs/generated")
    review_model: str = ""


def is_local_base_url(base_url: str) -> bool:
    """Return whether an OpenAI-compatible endpoint uses an explicitly local host."""
    host = (urlsplit(base_url).hostname or "").lower().rstrip(".")
    return host in {"localhost", "127.0.0.1", "::1"} or host.endswith(".local")


def _read_dotenv(path: Path) -> dict[str, str]:
    """Read simple KEY=VALUE pairs, including files with a UTF-8 BOM."""
    values: dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        prog="lorequest",
        description="Telegram quest bot with a local LLM",
    )
    parser.add_argument(
        "--pack",
        default="packs/lighthouse",
        help="folder of the lore pack (contains pack.yaml)",
    )
    parser.add_argument("--config", default="config.json", help="settings file")
    parser.add_argument("--data-dir", default="data", help="where to store progress and logs")
    parser.add_argument(
        "--reset",
        action="store_true",
        help="delete saved progress before starting",
    )
    return parser.parse_args(argv)


def load_settings(argv=None) -> Settings:
    """Load settings with restrictive access defaults and explicit validation."""
    args = parse_args(argv)
    dotenv = _read_dotenv(Path(".env"))
    cfg = {
        "owner_id": 0,
        "operator_language": "en",
        "access": "owner",
        "allowed_ids": [],
        "create": "owner",
    }
    config_path = Path(args.config)
    if config_path.exists():
        loaded = json.loads(config_path.read_text(encoding="utf-8-sig"))
        if not isinstance(loaded, dict):
            raise SystemExit("config.json: root must be a JSON object")
        cfg.update(loaded)

    def pick(key: str) -> tuple[str | None, str]:
        if os.environ.get(key):
            return os.environ[key], "environment variable"
        if dotenv.get(key):
            return dotenv[key], ".env"
        return None, ""

    token, token_source = pick("TELEGRAM_TOKEN")
    if not token:
        raise SystemExit(
            "TELEGRAM_TOKEN is not set (put it into .env, see .env.example)"
        )
    model, _ = pick("OPENAI_MODEL")
    review_model, _ = pick("OPENAI_REVIEW_MODEL")
    base_url, _ = pick("OPENAI_BASE_URL")
    api_key, _ = pick("OPENAI_API_KEY")

    if cfg["access"] not in ("owner", "list", "anyone"):
        raise SystemExit('config.json: "access" must be "owner", "list" or "anyone"')
    if cfg["create"] not in ("owner", "allowed", "off"):
        raise SystemExit('config.json: "create" must be "owner", "allowed" or "off"')
    raw_allowed_ids = cfg.get("allowed_ids")
    if not isinstance(raw_allowed_ids, list):
        raise SystemExit("config.json: allowed_ids must be a JSON array")

    raw_owner_id = cfg.get("owner_id", 0)
    if isinstance(raw_owner_id, bool) or not isinstance(raw_owner_id, (int, str)):
        raise SystemExit("config.json: owner_id must be an integer")
    if any(isinstance(user_id, bool) or not isinstance(user_id, (int, str)) for user_id in raw_allowed_ids):
        raise SystemExit("config.json: allowed_ids must contain integers")

    try:
        owner_id = int(raw_owner_id)
        allowed_ids = frozenset(int(user_id) for user_id in raw_allowed_ids)
    except ValueError as exc:
        raise SystemExit("config.json: owner_id and allowed_ids must be integers") from exc
    if owner_id < 0 or any(user_id <= 0 for user_id in allowed_ids):
        raise SystemExit("config.json: owner_id must be non-negative and allowed_ids must be positive")

    for key in ("model", "base_url", "api_key", "review_model", "generated_dir"):
        if key in cfg and not isinstance(cfg[key], str):
            raise SystemExit(f"config.json: {key} must be a string")
    if not isinstance(cfg["operator_language"], str) or cfg["operator_language"] not in ("en", "ru"):
        raise SystemExit('config.json: "operator_language" must be "en" or "ru"')

    return Settings(
        token=token,
        owner_id=owner_id,
        model=model or cfg.get("model") or "gpt-4o-mini",
        base_url=(base_url or cfg.get("base_url") or "https://api.openai.com/v1").rstrip("/"),
        api_key=api_key or cfg.get("api_key", ""),
        review_model=review_model or cfg.get("review_model") or "",
        reset=args.reset,
        access=cfg["access"],
        allowed_ids=allowed_ids,
        token_source=token_source,
        create=cfg["create"],
        generated_dir=Path(cfg.get("generated_dir") or (Path(args.pack).parent / "generated")),
        operator_language=cfg["operator_language"],
        pack_dir=Path(args.pack),
        data_dir=Path(args.data_dir),
    )
