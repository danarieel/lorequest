"""Run: python bot.py [--pack packs/lighthouse] [--reset]   (or `python -m lorequest ...` after `pip install -e .`)
If --pack is not provided, the default demo pack at packs/lighthouse is loaded."""
from __future__ import annotations

import asyncio
import logging
from logging.handlers import RotatingFileHandler

from .bot.app import QuestApp
from .config import is_local_base_url, load_settings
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
    try:
        pack = Pack.load(settings.pack_dir)
    except PackError as e:
        raise SystemExit(f"Pack error: {e}")
    if settings.access == "anyone" and not is_local_base_url(settings.base_url):
        logging.getLogger("lorequest").warning(
            "Access is set to anyone while the LLM endpoint is non-local; this may incur API costs."
        )
    store = Store(settings.data_dir / "quest_state.json")
    if not settings.reset:
        try:
            store.load()
        except StoreError as exc:
            raise SystemExit(f"Saved state error: {exc}") from exc
    llm = LLM(pack, settings.base_url, settings.model, settings.api_key, settings.review_model)
    app = QuestApp(pack, settings, store, llm)
    logging.info("Pack: %s | model: %s | mode: SERVE", pack.meta["title"], settings.model)
    asyncio.run(app.run())


if __name__ == "__main__":
    main()
