"""Load and validate a lore pack (pack.yaml): the whole quest world is data, not code."""
from __future__ import annotations

import random
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


class PackError(ValueError):
    """A problem in pack.yaml; the message names the key to fix."""


REQUIRED = {
    "meta": ("id", "title"),
    "persona": ("system_prompt", "speaker_label"),
    "prompts": ("comment", "reminder", "bridge", "verdict"),
    "ui": (
        "intro", "start_button", "press_start", "waiting_confirm", "confirm_prompt", "confirm_prompt_final",
        "confirm_placeholder", "choice_placeholder", "unknown_command", "non_text", "not_started",
        "resumed", "resumed_free", "hint_free", "hint_early", "hint_empty", "hint_format",
        "comment_format", "bridge_format", "fallback_reply", "next_phrases",
    ),
    "final": ("text",),
}
LOCATION_KEYS = ("id", "title", "body", "question", "options", "custom_label", "custom_prompt",
                 "context", "instruction", "fallback")


@dataclass
class Location:
    id: str
    title: str
    body: str
    question: str
    options: list[str]
    custom_label: str
    custom_prompt: str
    context: str
    instruction: str
    fallback: str
    image: str | None = None          # FILE NAME of the picture next to pack.yaml (sent to the player)
    bridge_premise: str | None = None
    image_prompt: str | None = None   # text prompt for an image generator (not used by the bot itself)

    @property
    def custom_key(self) -> str:
        """Number of the free-text option (the one after the ready-made ones)."""
        return str(len(self.options) + 1)

    @property
    def option_keys(self) -> list[str]:
        return [str(i) for i in range(1, len(self.options) + 1)]

    def render(self) -> str:
        lines = [f"{i}. {o}" for i, o in enumerate(self.options, 1)]
        lines.append(f"{self.custom_key}. {self.custom_label}")
        return f"{self.title}\n{self.body}\n\n{self.question}\n" + "\n".join(lines)


def _norm(text: str) -> str:
    return re.sub(r"[^\w\s]", "", text.lower()).strip()


class Pack:
    def __init__(self, data: dict[str, Any], root: Path):
        self.root = Path(root)
        self._check(data)
        self.meta = data["meta"]
        self.persona = data["persona"]
        self.prompts = data["prompts"]
        self.ui = data["ui"]
        self.final = data["final"]
        self.validation = data.get("validation") or {}
        self.free_chat = data.get("free_chat") or {}
        self.hints = list(data.get("hints") or [])
        self.facts = [
            {"triggers": [t.lower() for t in f["triggers"]], "text": f["text"]} for f in (data.get("facts") or [])
        ]
        self.locations = [Location(**loc) for loc in data["locations"]]
        self._by_id = {loc.id: loc for loc in self.locations}
        self.eggs = [
            {
                "triggers": {_norm(t) for t in (e.get("triggers") or [])},
                "patterns": [re.compile(p, re.I) for p in (e.get("patterns") or [])],
                "reply": e["reply"],
            }
            for e in (data.get("easter_eggs") or [])
        ]
        self.secret = None
        if data.get("secret_ending"):
            s = dict(data["secret_ending"])
            s["_re"] = [re.compile(p, re.I) for p in s["patterns"]]
            self.secret = s
        self._check_semantics()

    # ---------- loading ----------
    @classmethod
    def load(cls, folder: str | Path) -> "Pack":
        folder = Path(folder)
        path = folder / "pack.yaml"
        if not path.exists():
            raise PackError(f"Not found: {path}")
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as e:
            raise PackError(f"{path}: YAML error: {e}") from e
        if not isinstance(data, dict):
            raise PackError(f"{path}: the root must be a mapping")
        return cls(data, folder)

    # ---------- checks ----------
    @staticmethod
    def _check(data: dict[str, Any]):
        for section, keys in REQUIRED.items():
            value = data.get(section)
            if not isinstance(value, dict):
                raise PackError(f"Missing or invalid section '{section}'")
            for key in keys:
                if key not in value:
                    raise PackError(f"Section '{section}' has no key '{key}'")

        for section, keys in REQUIRED.items():
            for key in keys:
                if section == "ui" and key == "next_phrases":
                    continue
                if not isinstance(data[section][key], str):
                    raise PackError(f"{section}.{key} must be a string")

        ui = data["ui"]
        for key, value in ui.items():
            if key == "next_phrases":
                if not isinstance(value, list) or not value or any(
                    not isinstance(item, str) or not item.strip() for item in value
                ):
                    raise PackError("ui.next_phrases must be a non-empty list of strings")
            elif not isinstance(value, str):
                raise PackError(f"ui.{key} must be a string")

        locations = data.get("locations")
        if not isinstance(locations, list) or not locations:
            raise PackError("At least one location is required in 'locations'")
        seen: set[str] = set()
        for index, location in enumerate(locations, 1):
            if not isinstance(location, dict):
                raise PackError(f"Location #{index} must be a mapping")
            for key in LOCATION_KEYS:
                if key not in location:
                    raise PackError(f"Location #{index} has no key '{key}'")
            location_id = location["id"]
            if not isinstance(location_id, str) or not location_id.strip():
                raise PackError(f"Location #{index}: id must be a non-empty string")
            if location_id in seen:
                raise PackError(f"Duplicate location id: {location_id}")
            seen.add(location_id)
            for key in LOCATION_KEYS:
                value = location[key]
                if key == "options":
                    if not isinstance(value, list) or not 2 <= len(value) <= 5:
                        raise PackError(
                            f"Location {location_id}: it needs 2 to 5 ready-made options"
                        )
                    if any(not isinstance(option, str) or not option.strip() for option in value):
                        raise PackError(f"Location {location_id}: options must be non-empty strings")
                elif key != "id" and not isinstance(value, str):
                    raise PackError(f"Location {location_id}: '{key}' must be a string")
            for key in ("image", "image_prompt", "bridge_premise"):
                value = location.get(key)
                if value is not None and not isinstance(value, str):
                    raise PackError(f"Location {location_id}: '{key}' must be a string")
            image_name = location.get("image")
            if image_name:
                Pack._validate_image_name(image_name, location_id)

        facts = data.get("facts", [])
        if facts is None:
            facts = []
        if not isinstance(facts, list):
            raise PackError("'facts' must be a list")
        for index, fact in enumerate(facts, 1):
            if not isinstance(fact, dict):
                raise PackError(f"facts #{index} must be a mapping")
            triggers = fact.get("triggers")
            if (
                not isinstance(fact.get("text"), str)
                or not fact["text"].strip()
                or not isinstance(triggers, list)
                or not triggers
                or any(not isinstance(item, str) or not item.strip() for item in triggers)
            ):
                raise PackError(f"facts #{index}: 'text' and non-empty string 'triggers' are required")

        eggs = data.get("easter_eggs", [])
        if eggs is None:
            eggs = []
        if not isinstance(eggs, list):
            raise PackError("'easter_eggs' must be a list")
        for index, egg in enumerate(eggs, 1):
            if not isinstance(egg, dict) or not isinstance(egg.get("reply"), str):
                raise PackError(f"easter_eggs #{index}: 'reply' must be a string")
            triggers = egg.get("triggers", [])
            patterns = egg.get("patterns", [])
            if triggers is None:
                triggers = []
            if patterns is None:
                patterns = []
            if not isinstance(triggers, list) or not isinstance(patterns, list):
                raise PackError(f"easter_eggs #{index}: triggers and patterns must be lists")
            if not triggers and not patterns:
                raise PackError(f"easter_eggs #{index}: 'triggers' or 'patterns' are required")
            if any(not isinstance(item, str) or not item.strip() for item in triggers + patterns):
                raise PackError(f"easter_eggs #{index}: triggers and patterns must be non-empty strings")
            Pack._compile_patterns(patterns, f"easter_eggs #{index}")

        secret = data.get("secret_ending")
        if secret is not None:
            if not isinstance(secret, dict):
                raise PackError("'secret_ending' must be a mapping")
            for key in ("location", "patterns", "text"):
                if key not in secret:
                    raise PackError(f"'secret_ending' has no key '{key}'")
            if not isinstance(secret["location"], str) or not isinstance(secret["text"], str):
                raise PackError("'secret_ending.location' and 'secret_ending.text' must be strings")
            if not isinstance(secret["patterns"], list) or not secret["patterns"]:
                raise PackError("'secret_ending.patterns' must be a non-empty list")
            Pack._compile_patterns(secret["patterns"], "secret_ending")
            if secret.get("image") is not None:
                Pack._validate_image_name(secret["image"], "secret_ending")

        validation = data.get("validation", {})
        if validation is None:
            validation = {}
        if not isinstance(validation, dict):
            raise PackError("'validation' must be a mapping")
        forbidden = validation.get("forbidden_patterns", [])
        if not isinstance(forbidden, list):
            raise PackError("validation.forbidden_patterns must be a list")
        Pack._compile_patterns(forbidden, "validation.forbidden_patterns")
        if "required_substring" in validation and not isinstance(validation["required_substring"], str):
            raise PackError("validation.required_substring must be a string")
        if "reject_cjk" in validation and not isinstance(validation["reject_cjk"], bool):
            raise PackError("validation.reject_cjk must be a boolean")
        if "max_chars" in validation and (
            isinstance(validation["max_chars"], bool)
            or not isinstance(validation["max_chars"], int)
            or validation["max_chars"] < 20
        ):
            raise PackError("validation.max_chars must be an integer of at least 20")

        free_chat = data.get("free_chat", {})
        if free_chat is None:
            free_chat = {}
        if not isinstance(free_chat, dict):
            raise PackError("'free_chat' must be a mapping")
        hints = data.get("hints", [])
        if hints is None:
            hints = []
        if not isinstance(hints, list) or any(not isinstance(hint, str) for hint in hints):
            raise PackError("'hints' must be a list of strings")
        if facts and not isinstance(ui.get("fact_footnote"), str):
            raise PackError("'facts' are defined but ui.fact_footnote is missing or invalid")

        final_image = data["final"].get("image")
        if final_image is not None:
            Pack._validate_image_name(final_image, "final")

    @staticmethod
    def _compile_patterns(patterns: Any, field: str) -> None:
        if not isinstance(patterns, list) or any(not isinstance(pattern, str) for pattern in patterns):
            raise PackError(f"{field} must be a list of strings")
        try:
            for pattern in patterns:
                re.compile(pattern, re.I)
        except re.error as exc:
            raise PackError(f"{field} contains an invalid regular expression: {exc}") from exc

    @staticmethod
    def _validate_image_name(name: Any, field: str) -> None:
        if not isinstance(name, str) or not name.strip():
            raise PackError(f"{field}.image must be a non-empty file name")
        candidate = Path(name)
        if candidate.is_absolute() or len(candidate.parts) != 1 or name in (".", ".."):
            raise PackError(f"{field}.image must be a file name inside the pack directory")

    def _check_semantics(self):
        if self.secret and self.secret["location"] not in self._by_id:
            raise PackError(f"secret_ending.location: no such location '{self.secret['location']}'")
        for loc in self.locations[:-1]:
            if not loc.bridge_premise:
                raise PackError(f"Location {loc.id}: bridge_premise is required (a description of the next scene)")
        for p in self.validation.get("forbidden_patterns", []):
            re.compile(p)

    # ---------- navigation ----------
    @property
    def first(self) -> Location:
        return self.locations[0]

    def loc(self, loc_id: str) -> Location:
        return self._by_id[loc_id]

    def index(self, loc_id: str) -> int:
        return self.locations.index(self._by_id[loc_id])

    def next_id(self, loc_id: str) -> str:
        """Id of the next location, or 'final' after the last one."""
        i = self.index(loc_id) + 1
        return self.locations[i].id if i < len(self.locations) else "final"

    def image_path(self, name: str | None) -> Path | None:
        if not name:
            return None
        self._validate_image_name(name, "image")
        root = self.root.resolve()
        path = (root / name).resolve()
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise PackError("Image path resolves outside the pack directory") from exc
        return path

    def required_images(self) -> list[str]:
        names = [loc.image for loc in self.locations if loc.image] + ([self.final["image"]] if self.final.get("image") else [])
        return names

    def optional_images(self) -> list[str]:
        return [self.secret["image"]] if self.secret and self.secret.get("image") else []

    # ---------- content ----------
    def find_fact(self, choice: str, used: list[str]) -> str | None:
        """A verified fact for the words in the player's choice (None if nothing matches)."""
        low = choice.lower()
        hits = [f["text"] for f in self.facts if any(t in low for t in f["triggers"])]
        if not hits:
            return None
        fresh = [h for h in hits if h not in used] or hits
        pick = random.choice(fresh)
        used.append(pick)
        if len(used) >= len(self.facts):
            used.clear()
        return pick

    def is_secret(self, text: str) -> bool:
        return bool(self.secret and any(r.match(text.strip()) for r in self.secret["_re"]))

    def find_egg(self, text: str, stage_id: str | None = None) -> str | None:
        """Reply to an easter egg. stage_id=None means the player is already in free chat."""
        t = text.strip()
        if self.is_secret(t):  # on the secret location itself this is not reached: the engine intercepts it earlier
            if stage_id is not None and self.index(stage_id) < self.index(self.secret["location"]):
                return self.secret.get("early_reply")
            return self.secret.get("late_reply")
        n = _norm(t)
        for e in self.eggs:
            if n in e["triggers"] or any(p.match(t) for p in e["patterns"]):
                return e["reply"]
        return None
