"""Shared hero-name normalization helpers for request validation."""
from __future__ import annotations

from .pack import Pack


def name_stem(hero: str, lang: str) -> str:
    """Return the required name substring, allowing Russian grammatical inflection."""
    value = hero.lower()
    return value[: max(3, len(value) - 2)] if lang == "ru" and len(value) > 4 else value


def required_for_request(pack: Pack, hero: str) -> str | None:
    """Resolve the validation name for one reply without mutating shared LLM state."""
    if pack.meta.get("generated_by"):
        return pack.validation.get("required_substring") or None
    return name_stem(hero, pack.meta.get("language", "en"))
