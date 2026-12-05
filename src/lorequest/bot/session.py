"""Per-user mutable state for Telegram quest sessions."""
from __future__ import annotations

from dataclasses import dataclass, field

from ..core.llm import LLM
from ..core.pack import Pack


@dataclass
class UserRuntime:
    """Mutable quest runtime isolated to one Telegram user."""

    pack: Pack | None
    llm: LLM | None
    used_facts: list[str] = field(default_factory=list)
    history: list[dict] = field(default_factory=list)
    phrase_bag: list[str] = field(default_factory=list)
    last_phrase: str | None = None
