"""Simple JSON progress store: survives bot restarts."""
from __future__ import annotations

import json
from pathlib import Path


class Store:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def load(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def update(self, **kw):
        d = self.load()
        d.update(kw)
        self.path.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")

    def stage(self, uid: int) -> str | None:
        return self.load().get("stages", {}).get(str(uid))

    def save_stage(self, uid: int, stage: str):
        stages = self.load().get("stages", {})
        stages[str(uid)] = stage
        self.update(stages=stages)

    def pack_of(self, uid: int) -> str | None:
        """Id of the pack this user chose with /play (None = the bot's default pack)."""
        return self.load().get("packs", {}).get(str(uid))

    def set_pack(self, uid: int, pack_id: str):
        packs = self.load().get("packs", {})
        packs[str(uid)] = pack_id
        self.update(packs=packs)

    def lang(self, uid: int) -> str | None:
        """Preferred story language of the user (chosen at start, en/ru)."""
        return self.load().get("langs", {}).get(str(uid))

    def set_lang(self, uid: int, lang: str):
        langs = self.load().get("langs", {})
        langs[str(uid)] = lang
        self.update(langs=langs)

    def forget_user(self, uid: int):
        stages = {k: v for k, v in self.load().get("stages", {}).items() if k != str(uid)}
        self.update(stages=stages)

    def reset(self):
        if self.path.exists():
            self.path.unlink()
