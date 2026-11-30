"""Finds the packs available to play: every folder with a pack.yaml under the packs root (including packs/generated/)."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from .pack import Pack, PackError

log = logging.getLogger("lorequest.registry")
HIDDEN = {"template"}  # the template is a skeleton for authors, not something to play


@dataclass
class PackInfo:
    id: str          # path relative to the root, e.g. "lighthouse" or "generated/shadows-over-the-mine"
    title: str
    folder: Path
    generated: bool


class PackRegistry:
    def __init__(self, root: str | Path):
        self.root = Path(root)

    def id_of(self, folder: Path) -> str | None:
        """Pack id for a folder, or None if it lies outside the root (then it cannot be selected in the bot)."""
        try:
            return Path(folder).resolve().relative_to(self.root.resolve()).as_posix()
        except ValueError:
            return None

    def folder_of(self, pack_id: str) -> Path | None:
        """Folder for an id; refuses anything that would leave the root (the id comes from a Telegram callback)."""
        folder = (self.root / pack_id).resolve()
        try:
            folder.relative_to(self.root.resolve())
        except ValueError:
            return None
        return folder if (folder / "pack.yaml").exists() else None

    def list(self) -> list[PackInfo]:
        found: list[PackInfo] = []
        for yaml_path in sorted(self.root.glob("*/pack.yaml")) + sorted(self.root.glob("generated/*/pack.yaml")):
            folder = yaml_path.parent
            if folder.name in HIDDEN:
                continue
            try:
                title = Pack.load(folder).meta["title"]
            except PackError as e:
                log.warning("Skipping broken pack %s: %s", folder, e)
                continue
            found.append(PackInfo(self.id_of(folder) or folder.name, title, folder, folder.parent.name == "generated"))
        return found

    def load(self, pack_id: str) -> Pack | None:
        folder = self.folder_of(pack_id)
        if folder is None:
            return None
        try:
            return Pack.load(folder)
        except PackError as e:
            log.warning("Cannot load pack %s: %s", pack_id, e)
            return None
