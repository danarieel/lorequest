"""Crash-safe JSON progress store."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


class StoreError(RuntimeError):
    """Persisted state is unreadable or cannot be safely written."""


class Store:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def load(self) -> dict[str, Any]:
        """Load state without silently replacing corrupt data with an empty database."""
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except OSError as exc:
            raise StoreError(f"Cannot read state file {self.path}: {exc}") from exc

        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise StoreError(
                f"State file {self.path} contains invalid JSON at line {exc.lineno}, column {exc.colno}"
            ) from exc
        if not isinstance(data, dict):
            raise StoreError(f"State file {self.path} must contain a JSON object")
        for section in ("stages", "packs", "langs", "names"):
            entries = data.get(section, {})
            if not isinstance(entries, dict):
                raise StoreError(f"State section '{section}' in {self.path} must be a JSON object")
            if not all(isinstance(key, str) and isinstance(value, str) for key, value in entries.items()):
                raise StoreError(f"State section '{section}' in {self.path} must contain string keys and values")
        return data

    def _write(self, data: dict[str, Any]) -> None:
        """Atomically replace the state file after the complete JSON has reached disk."""
        temp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                newline="\n",
                dir=self.path.parent,
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temp_path = Path(handle.name)
                json.dump(data, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self.path)
        except OSError as exc:
            raise StoreError(f"Cannot write state file {self.path}: {exc}") from exc
        finally:
            if temp_path is not None:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def update(self, **kw: Any) -> None:
        data = self.load()
        data.update(kw)
        self._write(data)

    def stage(self, uid: int) -> str | None:
        return self.load().get("stages", {}).get(str(uid))

    def save_stage(self, uid: int, stage: str) -> None:
        stages = self.load().get("stages", {})
        stages[str(uid)] = stage
        self.update(stages=stages)

    def pack_of(self, uid: int) -> str | None:
        """Id of the pack this user chose with /play (None = the bot's default pack)."""
        return self.load().get("packs", {}).get(str(uid))

    def set_pack(self, uid: int, pack_id: str) -> None:
        packs = self.load().get("packs", {})
        packs[str(uid)] = pack_id
        self.update(packs=packs)

    def lang(self, uid: int) -> str | None:
        """Preferred story language of the user (chosen at start, en/ru)."""
        return self.load().get("langs", {}).get(str(uid))

    def set_lang(self, uid: int, lang: str) -> None:
        langs = self.load().get("langs", {})
        langs[str(uid)] = lang
        self.update(langs=langs)

    def name(self, uid: int) -> str | None:
        """The hero's name of the user (asked at the start, used in the narrator's prompts)."""
        return self.load().get("names", {}).get(str(uid))

    def set_name(self, uid: int, name: str) -> None:
        names = self.load().get("names", {})
        names[str(uid)] = name
        self.update(names=names)

    def forget_user(self, uid: int) -> None:
        """Remove every persisted field belonging to one user without affecting others."""
        data = self.load()
        user_key = str(uid)
        for section in ("stages", "packs", "langs", "names"):
            entries = data.get(section)
            if isinstance(entries, dict):
                entries.pop(user_key, None)
        self._write(data)

    def reset(self) -> None:
        """Remove the state file; missing files are already reset."""
        try:
            self.path.unlink(missing_ok=True)
        except OSError as exc:
            raise StoreError(f"Cannot reset state file {self.path}: {exc}") from exc
