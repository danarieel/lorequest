"""Per-user mutable quest state and runtime lifecycle."""
from __future__ import annotations

import copy
from dataclasses import dataclass, field

from ..config import Settings
from ..core.llm import LLM
from ..core.pack import Pack
from ..core.registry import PackRegistry
from ..core.store import Store


@dataclass
class UserRuntime:
    """Mutable quest runtime isolated to one Telegram user."""

    pack: Pack
    llm: LLM
    used_facts: list[str] = field(default_factory=list)
    history: list[dict] = field(default_factory=list)
    phrase_bag: list[str] = field(default_factory=list)
    last_phrase: str | None = None


class RuntimeRegistry:
    """Create, cache, and switch isolated runtimes for Telegram users."""

    def __init__(
        self,
        pack: Pack,
        llm: LLM,
        settings: Settings,
        store: Store,
        registry: PackRegistry,
    ) -> None:
        self.default = UserRuntime(pack, llm)
        self._runtimes: dict[int, UserRuntime] = {}
        self.settings = settings
        self.store = store
        self.pack_registry = registry

    def for_user(self, user_id: int | None) -> UserRuntime:
        """Return a user's runtime, restoring persisted pack and model preferences."""
        if user_id is None:
            return self.default
        if user_id not in self._runtimes:
            base = self.default
            pack = base.pack
            selected_pack_id = self.store.pack_of(user_id)
            selected_pack = self.pack_registry.load(selected_pack_id) if selected_pack_id else None
            selected_model = self.store.model_of(user_id)
            pack = selected_pack or base.pack
            model = selected_model or base.llm.model
            if selected_pack is not None:
                cloned_llm = LLM(
                    pack,
                    self.settings.base_url,
                    model,
                    self.settings.api_key,
                    self.settings.review_model,
                )
            else:
                cloned_llm = copy.copy(base.llm)
                if base.llm.reviewer is base.llm:
                    cloned_llm.reviewer = cloned_llm
                else:
                    cloned_llm.reviewer = copy.copy(base.llm.reviewer)
                    cloned_llm.reviewer.reviewer = cloned_llm.reviewer
                cloned_llm.model = model
            self._runtimes[user_id] = UserRuntime(pack, cloned_llm)
        return self._runtimes[user_id]

    def switch_pack(self, user_id: int | None, pack: Pack) -> UserRuntime:
        """Switch one user's quest and clear state tied to the previous pack."""
        runtime = self.for_user(user_id)
        model = runtime.llm.model if runtime.llm is not None else self.settings.model
        runtime.pack = pack
        runtime.llm = LLM(
            pack,
            self.settings.base_url,
            model,
            self.settings.api_key,
            self.settings.review_model,
        )
        runtime.used_facts.clear()
        runtime.phrase_bag.clear()
        runtime.last_phrase = None
        runtime.history.clear()
        return runtime
