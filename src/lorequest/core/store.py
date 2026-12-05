"""Atomic, validated JSON storage for per-user quest progress."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from threading import RLock
from typing import Any


class StoreError(RuntimeError):
    """Raised when persisted state is unreadable or has an invalid shape."""


_USER_SECTIONS = ("stages", "packs", "langs", "names", "models")


class Store:
    """Persist user state without silently replacing corrupted data."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()

    def _validate(self, data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise StoreError(f"State file {self.path} must contain a JSON object")
        for section in _USER_SECTIONS:
            value = data.get(section, {})
            if not isinstance(value, dict):
                raise StoreError(f"State section '{section}' must be a JSON object")
            if any(not isinstance(key, str) for key in value):
                raise StoreError(f"State section '{section}' contains a non-string key")
            if any(not isinstance(item, str) for item in value.values()):
                raise StoreError(f"State section '{section}' contains a non-string value")
        return data

    def load(self) -> dict[str, Any]:
        """Read and validate state; missing files are treated as an empty store."""
        with self._lock:
            if not self.path.exists():
                return {}
            try:
                raw = self.path.read_text(encoding="utf-8")
                return self._validate(json.loads(raw))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise StoreError(
                    f"Cannot read state file {self.path}: {exc}. "
                    "Back it up and restore a valid JSON state before restarting."
                ) from exc

    def _write(self, data: dict[str, Any]) -> None:
        self._validate(data)
        temporary_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.path.parent,
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                delete=False,
            ) as temporary_file:
                temporary_path = temporary_file.name
                json.dump(data, temporary_file, ensure_ascii=False, indent=2)
                temporary_file.flush()
                os.fsync(temporary_file.fileno())
            os.replace(temporary_path, self.path)
        except OSError as exc:
            raise StoreError(f"Cannot persist state file {self.path}: {exc}") from exc
        finally:
            if temporary_path and os.path.exists(temporary_path):
                os.unlink(temporary_path)

    def update(self, **kw: Any) -> None:
        with self._lock:
            data = self.load()
            data.update(kw)
            self._write(data)

    def _get_user_value(self, section: str, uid: int) -> str | None:
        with self._lock:
            return self.load().get(section, {}).get(str(uid))

    def _set_user_value(self, section: str, uid: int, value: str) -> None:
        with self._lock:
            data = self.load()
            values = data.setdefault(section, {})
            values[str(uid)] = value
            self._write(data)

    def stage(self, uid: int) -> str | None:
        return self._get_user_value("stages", uid)

    def save_stage(self, uid: int, stage: str) -> None:
        self._set_user_value("stages", uid, stage)

    def pack_of(self, uid: int) -> str | None:
        """Return the selected pack id, or None for the configured default."""
        return self._get_user_value("packs", uid)

    def set_pack(self, uid: int, pack_id: str) -> None:
        self._set_user_value("packs", uid, pack_id)

    def lang(self, uid: int) -> str | None:
        """Return the user's preferred story language."""
        return self._get_user_value("langs", uid)

    def set_lang(self, uid: int, lang: str) -> None:
        self._set_user_value("langs", uid, lang)

    def name(self, uid: int) -> str | None:
        """Return the user's selected hero name."""
        return self._get_user_value("names", uid)

    def set_name(self, uid: int, name: str) -> None:
        self._set_user_value("names", uid, name)

    def model_of(self, uid: int) -> str | None:
        """Return the user's preferred LLM model."""
        return self._get_user_value("models", uid)

    def set_model(self, uid: int, model: str) -> None:
        self._set_user_value("models", uid, model)

    def forget_user(self, uid: int) -> None:
        """Remove every persisted user-scoped value without affecting other users."""
        user_id = str(uid)
        with self._lock:
            data = self.load()
            for section in _USER_SECTIONS:
                values = data.setdefault(section, {})
                values.pop(user_id, None)
            self._write(data)

    def reset(self) -> None:
        """Delete the state file; no other files in the data directory are touched."""
        with self._lock:
            try:
                self.path.unlink(missing_ok=True)
            except OSError as exc:
                raise StoreError(f"Cannot remove state file {self.path}: {exc}") from exc
