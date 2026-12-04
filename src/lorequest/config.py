"""Settings: .env + config.json + command-line flags. No code edits needed."""
from __future__ import annotations

import argparse
import json
import os
from dataclasses import dataclass
from pathlib import Path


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


def _read_dotenv(path: Path) -> dict[str, str]:
    """Minimal .env parser (KEY=VALUE). utf-8-sig handles a Windows BOM."""
    values: dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                values[k.strip()] = v.strip().strip('"').strip("'")
    return values


def parse_args(argv=None):
    p = argparse.ArgumentParser(prog="lorequest", description="Telegram quest bot with a local LLM")
    p.add_argument("--pack", default="packs/lighthouse", help="folder of the lore pack (contains pack.yaml)")
    p.add_argument("--config", default="config.json", help="settings file")
    p.add_argument("--data-dir", default="data", help="where to store progress and logs")
    p.add_argument("--reset", action="store_true", help="delete saved progress before starting")
    return p.parse_args(argv)


def load_settings(argv=None) -> Settings:
    args = parse_args(argv)
    dotenv = _read_dotenv(Path(".env"))
    cfg = {
        "owner_id": 0,
        "operator_language": "en",
        "access": "owner",
        "allowed_ids": [],
        "create": "owner",
    }
    cfg_path = Path(args.config)
    if cfg_path.exists():
        cfg.update(json.loads(cfg_path.read_text(encoding="utf-8-sig")))

    # .env > environment variables > config.json > defaults.
    def pick(key: str):
        if dotenv.get(key):
            return dotenv[key], ".env"
        if os.environ.get(key):
            return os.environ[key], "environment variable"
        return None, ""

    token, token_source = pick("TELEGRAM_TOKEN")
    if not token:
        raise SystemExit("TELEGRAM_TOKEN is not set (put it into .env, see .env.example)")
    model, _ = pick("OPENAI_MODEL")
    review_model, _ = pick("OPENAI_REVIEW_MODEL")
    base_url, _ = pick("OPENAI_BASE_URL")
    api_key, _ = pick("OPENAI_API_KEY")
    if cfg["access"] not in ("owner", "list", "anyone"):
        raise SystemExit('config.json: "access" must be "owner", "list" or "anyone"')
    if cfg["create"] not in ("owner", "allowed", "off"):
        raise SystemExit('config.json: "create" must be "owner", "allowed" or "off"')
    return Settings(
        token=token,
        owner_id=int(cfg.get("owner_id", 0)),
        model=model or cfg.get("model") or "gpt-4o-mini",
        base_url=(base_url or cfg.get("base_url") or "https://api.openai.com/v1").rstrip("/"),
        api_key=api_key or cfg.get("api_key", ""),
        review_model=review_model or cfg.get("review_model") or "",
        reset=args.reset,
        access=cfg["access"],
        allowed_ids=frozenset(int(i) for i in cfg["allowed_ids"]),
        token_source=token_source,
        create=cfg["create"],
        generated_dir=Path(cfg.get("generated_dir") or (Path(args.pack).parent / "generated")),
        operator_language=cfg["operator_language"],
        pack_dir=Path(args.pack),
        data_dir=Path(args.data_dir),
    )
