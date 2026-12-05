"""Run: python bot.py [--pack packs/lighthouse] [--reset]   (or `python -m lorequest ...` after `pip install -e .`)
If --pack is not provided, the bot starts in "menu only" mode (no active quest, only /create and /play)."""
from __future__ import annotations

import asyncio
import logging
from logging.handlers import RotatingFileHandler

from .bot.app import QuestApp
from .config import load_settings
from .core.llm import LLM
from .core.pack import Pack, PackError
from .core.store import Store, StoreError


def main(argv=None):
    settings = load_settings(argv)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.StreamHandler(),
                  RotatingFileHandler(settings.data_dir / "bot.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8")],
    )
    pack = None
    if settings.pack_dir:
        try:
            pack = Pack.load(settings.pack_dir)
        except PackError as e:
            raise SystemExit(f"Pack error: {e}")
    store = Store(settings.data_dir / "quest_state.json")
    if not settings.reset:
        try:
            store.load()
        except StoreError as exc:
            raise SystemExit(f"Saved state error: {exc}") from exc
    # LLM will be created when a pack is selected (or use a dummy for menu)
    llm = LLM(pack, settings.base_url, settings.model, settings.api_key) if pack else None
    app = QuestApp(pack, settings, store, llm)
    if pack:
        logging.info("Pack: %s | model: %s | mode: SERVE", pack.meta["title"], settings.model)
    else:
        logging.info("No pack loaded (menu only) | model: %s | mode: SERVE", settings.model)
    asyncio.run(app.run())


if __name__ == "__main__":
    main()
