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
        data = self.load()
        data.update(kw)
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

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

    def name(self, uid: int) -> str | None:
        """The hero's name of the user (asked at the start, used in the narrator's prompts)."""
        return self.load().get("names", {}).get(str(uid))

    def set_name(self, uid: int, name: str):
        names = self.load().get("names", {})
        names[str(uid)] = name
        self.update(names=names)

    def forget_user(self, uid: int):
        """Remove every persisted field belonging to one user without affecting others."""
        data = self.load()
        user_key = str(uid)
        for section in ("stages", "packs", "langs", "names"):
            entries = data.get(section)
            if isinstance(entries, dict):
                entries.pop(user_key, None)
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def reset(self):
        if self.path.exists():
            self.path.unlink()
