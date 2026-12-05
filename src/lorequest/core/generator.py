"""Generate a new lore pack with a local LLM (the engine behind the /create command).

HOW IT WORKS (read this first)
==============================
The naive idea is "ask the model to write the whole pack.yaml". With small local models that is fragile:
YAML is sensitive to indentation and quoting, and one wrong space breaks the file. So this module splits the job:

  1. The MODEL only produces small JSON objects. OpenAI-style APIs can constrain decoding to a JSON schema
     (structured outputs), so the syntax is valid by construction.
  2. The CODE checks the content of every object (lengths, option count, the hero's name, ...).
     If something is wrong, the validator's message is sent back to the model ("repair loop", up to 3 attempts).
  3. The CODE assembles the final pack dict from the objects plus ready-made engine strings (ui, prompt templates),
     validates it with the same `Pack` class the bot uses, writes pack.yaml and loads it back once more.

The generation runs in steps, so the bot can show progress ("scene 2 of 4"):

    frame (title, narrator, voice, outline, few-shot examples, ending)  ->  scene 1 -> scene 2 -> ... -> save

Nothing here knows about Telegram: `generate_pack` takes an `LLM` and a progress callback, so it can be tested alone.
"""
from __future__ import annotations

import html
import json
import logging
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

import yaml

from .generator_prompts import (
    LANG,
    OPTIONS_PER_SCENE,
    build_brief_messages,
    build_frame_messages,
    build_issues_messages,
    build_review_messages,
    build_scene_messages,
    build_scene_plan_messages,
    frame_schema,
    review_schema,
    scene_schema,
)
from .llm import LLM
from .pack import Pack, PackError
from .redaction import redact_sensitive

log = logging.getLogger("lorequest.generator")

MIN_SCENES, MAX_SCENES = 2, 6
REPAIR_ATTEMPTS = 3            # how many times the model may try to fix a rejected answer

ProgressCb = Callable[[str, int, int], Awaitable[None]]   # (stage, index, total); stage: frame | scene | save


TOPIC_MIN, TOPIC_MAX = 3, 200
_HERO_RE = re.compile(r"[\w' -]{2,30}")


def normalize_topic(raw: str) -> str | None:
    """Collapse whitespace; None if the topic is unusable (too short/long, or it looks like a command)."""
    topic = re.sub(r"\s+", " ", raw or "").strip()
    return topic if TOPIC_MIN <= len(topic) <= TOPIC_MAX and not topic.startswith("/") else None


def normalize_hero(raw: str) -> str | None:
    """Hero name: 2-30 letters, digits, spaces, hyphens or apostrophes (it goes into prompts and Telegram HTML)."""
    hero = re.sub(r"\s+", " ", raw or "").strip()
    return hero if _HERO_RE.fullmatch(hero) else None


class GenerationError(RuntimeError):
    """The pack could not be generated (the message is safe to show to the user)."""


class GenerationCancelled(GenerationError):
    """The user cancelled the generation."""


# People type the topic as a request ("create me a quest about ..."). Words like "pack" or "quest" then confuse small
# models, which put a literal bag/quest object into the story. These patterns cut the request prefix off.
_REQUEST_RU = re.compile(
    r"^(?:пожалуйста[\s,]*)?(?:создай|сделай|придумай|сгенерируй|напиши|нужен|нужна|хочу)(?:\s+мне)?(?:\s+пожалуйста)?"
    r"(?:\s+(?:квест|пак|историю|игру|сюжет|сценарий))*(?:\s+(?:про|о|об|на\s+тему|по\s+теме|в\s+стиле))?\s+", re.I)
_REQUEST_EN = re.compile(
    r"^(?:please\s+)?(?:create|make|generate|write|design|i\s+want|give\s+me)(?:\s+me)?(?:\s+(?:a|an|the))?"
    r"(?:\s+(?:quest|pack|story|game|adventure))*(?:\s+(?:about|on|with|set\s+in|in\s+the\s+style\s+of))?\s+", re.I)


def extract_theme(raw: str) -> str:
    """'создай мне пак про шахту и скелетов' -> 'шахту и скелетов' (the THEME without the request wording)."""
    text = re.sub(r"\s+", " ", raw or "").strip()
    for rx in (_REQUEST_RU, _REQUEST_EN):
        m = rx.match(text)
        if m and len(text) - m.end() >= 3:
            text = text[m.end():]
    text = text.strip(" .!")
    if not text or text.lower() in _PRODUCT_WORDS:  # only the request wording was there: keep what the user typed
        return (raw or "").strip()
    return text


_PRODUCT_WORDS = {"квест", "пак", "историю", "игру", "сюжет", "сценарий", "quest", "pack", "story", "game", "adventure"}


@dataclass
class GenRequest:
    topic: str                 # what the quest is about, as the user typed it
    scenes: int                # number of locations
    hero: str                  # how the narrator addresses the player
    tone: str | None = None    # optional genre/mood in English ("horror", "mystery", ...)
    language: str | None = None  # story language: "ru" or "en" (auto-detected from topic if None)
    careful: bool = True       # True: plan -> write -> review (slow, better); False: write only (fast)

    def __post_init__(self):
        if self.language is None:
            self.language = "ru" if re.search(r"[А-Яа-яЁё]", self.topic) else "en"

    @property
    def theme(self) -> str:
        return extract_theme(self.topic)


# ---------------------------------------------------------------------------------------------------------
# Text assets per output language. `<<HERO>>`, `<<NARRATOR>>`, `<<TITLE>>` are replaced when the pack is assembled.
# Strings meant for the engine's own `.format(...)` keep their `{placeholders}` untouched.
# ---------------------------------------------------------------------------------------------------------
def clean(text: str) -> str:
    """Remove markup the model may sneak in: Telegram would show it literally (or reject broken HTML)."""
    text = re.sub(r"[*#`{}<>]", "", str(text))
    return re.sub(r"\s+", " ", text).strip()


def name_stem(hero: str, lang: str) -> str:
    """Substring of the hero's name that must appear in scripted replies.
    Russian names are inflected ("Алексу", "Алексея"), so for Russian we only require the beginning."""
    h = hero.lower()
    return h[: max(3, len(h) - 2)] if lang == "ru" and len(h) > 4 else h


def _len_error(name: str, value: str, lo: int, hi: int) -> str | None:
    if not isinstance(value, str) or not lo <= len(clean(value)) <= hi:
        return f"`{name}` must be {lo}-{hi} characters long"
    return None


def validate_frame(data: dict, req: GenRequest) -> str | None:
    if not isinstance(data, dict):
        return "the answer must be a JSON object"
    for field, lo, hi in (("title", 3, 60), ("narrator_name", 2, 40), ("voice", 30, 500), ("premise", 30, 600),
                          ("final_text", 40, 800)):
        err = _len_error(field, data.get(field), lo, hi)
        if err:
            return err
    cast = data.get("cast")
    if not isinstance(cast, list) or not 3 <= len(cast) <= 6 or not all(isinstance(c, str) and 2 <= len(clean(c)) <= 40 for c in cast):
        return "`cast` must be a list of 3-6 short names (2-40 characters each)"
    outline = data.get("outline")
    if not isinstance(outline, list) or len(outline) != req.scenes or not all(isinstance(s, str) and len(s) > 10 for s in outline):
        return f"`outline` must be a list of exactly {req.scenes} sentences (each at least 10 characters)"
    fewshot = data.get("fewshot")
    if not isinstance(fewshot, list) or not 2 <= len(fewshot) <= 3:
        return "`fewshot` must contain 2-3 examples"
    stem = name_stem(req.hero, req.language)
    for k, ex in enumerate(fewshot, 1):
        if not isinstance(ex, dict) or not isinstance(ex.get("choice"), str) or not isinstance(ex.get("reply"), str):
            return f"`fewshot` item {k} needs string fields `choice` and `reply`"
        if stem not in ex["reply"].lower():
            return f"`fewshot` item {k}: the reply must address the hero by name \"{req.hero}\""
    return None


def validate_scene(data: dict, req: GenRequest, i: int) -> str | None:
    if not isinstance(data, dict):
        return "the answer must be a JSON object"
    limits = {"title": (3, 60), "body": (60, 800), "question": (8, 160), "custom_label": (3, 50),
              "custom_prompt": (10, 160), "context": (20, 400), "instruction": (10, 300),
              "fallback": (20, 300), "image_prompt": (10, 400)}
    for field, (lo, hi) in limits.items():
        err = _len_error(field, data.get(field), lo, hi)
        if err:
            return err
    opts = data.get("options")
    if not isinstance(opts, list) or len(opts) != OPTIONS_PER_SCENE:
        return f"`options` must be a list of exactly {OPTIONS_PER_SCENE} strings"
    cleaned = [clean(o) for o in opts if isinstance(o, str)]
    if len(cleaned) != OPTIONS_PER_SCENE or any(not 3 <= len(o) <= 140 for o in cleaned) or len(set(cleaned)) != len(cleaned):
        return "each option must be a different string of 3-140 characters"
    if name_stem(req.hero, req.language) not in data["fallback"].lower():
        return f"`fallback` must address the hero by name \"{req.hero}\""
    bridge = data.get("bridge_premise")
    if not isinstance(bridge, str):
        return "`bridge_premise` must be a string"
    if i < req.scenes and not 15 <= len(clean(bridge)) <= 300:
        return "`bridge_premise` must be 15-300 characters (it describes how the next scene begins)"
    if i == req.scenes and clean(bridge):
        return "`bridge_premise` must be empty in the final scene"
    return None


def validate_review(data: dict, n: int) -> str | None:
    if not isinstance(data, dict) or not isinstance(data.get("ok"), bool) or not isinstance(data.get("issues"), list):
        return "the answer must be an object with a boolean `ok` and a list `issues`"
    if len(data["issues"]) > 3:
        return "`issues` must contain at most 3 items"
    if data["ok"] and data["issues"]:
        return "`ok` cannot be true when issues are present"
    for k, issue in enumerate(data["issues"], 1):
        scene = issue.get("scene") if isinstance(issue, dict) else None
        problem = issue.get("problem") if isinstance(issue, dict) else None
        if (
            not isinstance(scene, int)
            or isinstance(scene, bool)
            or not 1 <= scene <= n
            or not isinstance(problem, str)
            or not 5 <= len(problem) <= 300
        ):
            return f"`issues` item {k} needs `scene` (1..{n}) and a 5-300 character `problem`"
    return None


# ---------------------------------------------------------------------------------------------------------
# The repair loop: ask -> parse -> validate -> (on error) show the error to the model and ask again.
# ---------------------------------------------------------------------------------------------------------
async def ask_json(llm: LLM, system: str, user: str, schema: dict, validate: Callable[[dict], str | None],
                   what: str, cancelled: Callable[[], bool] = lambda: False) -> dict:
    """Return a validated JSON object or raise GenerationError after REPAIR_ATTEMPTS failed attempts."""
    messages = [{"role": "user", "content": user}]
    last_error = "no answer"
    for attempt in range(1, REPAIR_ATTEMPTS + 1):
        if cancelled():
            raise GenerationCancelled("cancelled")
        # first try a bit creative, later tries are more conservative
        raw = await llm.chat_json(system, messages, schema, temperature=0.8 if attempt == 1 else 0.4)
        if raw is None:
            raise GenerationError("the model API did not answer (is the model name correct?)")
        try:
            data = json.loads(raw)
            error = validate(data)
        except json.JSONDecodeError as e:
            data, error = None, f"the answer is not valid JSON ({e.msg})"
        if error is None:
            return data
        last_error = error
        log.warning("%s: attempt %d rejected: %s", what, attempt, redact_sensitive(error))
        # Feed the model its own answer and the exact complaint so it can fix just that.
        messages += [{"role": "assistant", "content": raw},
                     {"role": "user", "content": f"The validator rejected your JSON: {error}. "
                                                 "Return the corrected JSON object only."}]
    raise GenerationError(f"{what}: the model could not produce a valid result ({last_error})")


async def ask_text(llm: LLM, system: str, user: str, what: str, cancelled: Callable[[], bool] = lambda: False,
                   think: bool = True) -> str:
    """A free-text pass (plan / review) with the model's thinking on. Returns the answer without any <think> block.
    An empty answer is not fatal: the pipeline then simply continues without that plan."""
    if cancelled():
        raise GenerationCancelled("cancelled")
    raw = await llm.chat_text(system, [{"role": "user", "content": user}], think=think)
    if raw is None:
        raise GenerationError(f"{what}: the model API did not answer (is it running, and is the model name correct?)")
    text = re.sub(r"<think>.*?</think>", "", raw, flags=re.S).strip()
    return text[:2500]


# ---------------------------------------------------------------------------------------------------------
# Assembling and saving the pack
# ---------------------------------------------------------------------------------------------------------
_TRANSLIT = dict(zip(
    "абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
    ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r", "s", "t", "u", "f",
     "kh", "ts", "ch", "sh", "shch", "", "y", "", "e", "yu", "ya"]))


def slugify(text: str, max_len: int = 40) -> str:
    """Folder-safe name: only [a-z0-9-]. This is what makes path traversal ("../../x") impossible."""
    s = "".join(_TRANSLIT.get(c, c) for c in text.lower())
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:max_len].strip("-")
    return s or "quest"


def unique_dir(root: Path, slug: str) -> Path:
    """packs/generated/<slug>, or <slug>-2, <slug>-3... if that name is taken (never overwrite an existing pack)."""
    candidate, n = root / slug, 2
    while candidate.exists():
        candidate, n = root / f"{slug}-{n}", n + 1
    return candidate


def _fill(text: str, **tokens: str) -> str:
    """Replace <<HERO>> / <<NARRATOR>> / <<TITLE>> (values are HTML-escaped: the text goes to Telegram as HTML)."""
    for key, value in tokens.items():
        text = text.replace(f"<<{key}>>", html.escape(value))
    return text


def assemble(req: GenRequest, frame: dict, scenes: list[dict], slug: str) -> dict:
    """Build the pack dict (same structure as a hand-written pack.yaml) from the generated parts."""
    L = LANG[req.language]
    title = clean(frame["title"])
    narrator = clean(frame["narrator_name"])
    cast = ", ".join(clean(c) for c in frame["cast"])
    tokens = {"HERO": req.hero, "NARRATOR": narrator, "TITLE": title, "CAST": cast}
    esc = lambda s: html.escape(clean(s))  # noqa: E731  (text shown to the player is sent as HTML)

    locations = []
    for i, sc in enumerate(scenes, 1):
        loc = {
            "id": f"scene{i}",
            "title": f"📖 <b>{L['chapter']} {i}: {esc(sc['title'])}</b>",
            "body": esc(sc["body"]),
            "question": esc(sc["question"]),
            "options": [esc(o) for o in sc["options"]],
            "custom_label": esc(sc["custom_label"]),
            "custom_prompt": esc(sc["custom_prompt"]),
            "context": clean(sc["context"]),          # these three never reach the player as raw text:
            "instruction": clean(sc["instruction"]),  # they go into prompts / get escaped by the engine
            "fallback": clean(sc["fallback"]),
            "image_prompt": clean(sc["image_prompt"]),  # NOT `image`: that field is a FILE NAME the bot sends
        }
        if i < len(scenes):  # the last location must not have a bridge (there is no next scene)
            loc["bridge_premise"] = clean(sc["bridge_premise"])
        locations.append(loc)

    fewshot = [{"user": L["choice_fmt"].format(choice=clean(ex["choice"])), "assistant": clean(ex["reply"])}
               for ex in frame["fewshot"]]
    return {
        "meta": {"id": slug, "title": title, "language": req.language,
                 "description": clean(req.theme), "premise": clean(frame["premise"]),
                 "cast": [clean(c) for c in frame["cast"]], "generated_by": "lorequest /create"},
        "persona": {
            "speaker_label": narrator,
            "system_prompt": _fill(L["persona"], **tokens).replace("{voice}", clean(frame["voice"])),
            "fewshot": fewshot,
        },
        "prompts": {
            "comment": L["comment"],
            "reminder": _fill(L["reminder"], **tokens),
            "bridge": _fill(L["bridge"], **tokens),
            "verdict": _fill(L["verdict"], **tokens),
        },
        "ui": {k: (_fill(v, **tokens) if isinstance(v, str) else list(v)) for k, v in L["ui"].items()},
        "locations": locations,
        "final": {"text": esc(frame["final_text"]),
                  "verdict": {"enabled": True, "format": L["verdict_format"]}},
        "free_chat": {"prompt": _fill(L["free"], **tokens)},
        "validation": {"required_substring": name_stem(req.hero, req.language),
                       "forbidden_patterns": list(L["forbidden"]), "reject_cjk": req.language != "zh",
                       "max_chars": 450},
    }


class _Dumper(yaml.SafeDumper):
    """YAML dumper that writes multi-line strings as readable `|` blocks."""


def _str_representer(dumper: yaml.SafeDumper, value: str):
    block = "\n" in value and not any(line != line.rstrip() for line in value.split("\n"))
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style="|" if block else None)


_Dumper.add_representer(str, _str_representer)

PACK_HEADER = ("# Generated by lorequest /create. It is a normal pack: edit anything you like.\n"
               "# `image_prompt` is a text prompt for an image generator; to show a picture in the bot, save the image next to\n"
               "# this file and add `image: <file name>` to the location. Format reference: docs/pack-format.md\n")


def save_pack(data: dict, out_root: Path, slug: str) -> Path:
    """Validate with the SAME code the bot uses, write pack.yaml, then load it back from disk.
    On any failure the half-written folder is removed."""
    try:
        Pack(data, out_root)                      # (1) validate the dict (raises PackError with a readable message)
    except PackError as e:
        raise GenerationError(f"the assembled pack is invalid: {e}") from e
    folder = unique_dir(out_root, slug)
    folder.mkdir(parents=True, exist_ok=False)
    try:
        text = yaml.dump(data, Dumper=_Dumper, allow_unicode=True, sort_keys=False, width=10_000)
        (folder / "pack.yaml").write_text(PACK_HEADER + text, encoding="utf-8")
        Pack.load(folder)                         # (2) the file on disk must load too (catches YAML round-trip problems)
    except Exception as e:
        shutil.rmtree(folder, ignore_errors=True)
        raise GenerationError(f"could not save a valid pack: {e}") from e
    return folder


# ---------------------------------------------------------------------------------------------------------
# The public entry point
# ---------------------------------------------------------------------------------------------------------
async def generate_pack(llm: LLM, req: GenRequest, out_root: Path, progress: ProgressCb | None = None,
                        cancelled: Callable[[], bool] = lambda: False) -> Path:
    """Generate a pack for `req` and save it to `out_root/<slug>/pack.yaml`. Returns the folder.

    Careful mode (default):  brief -> frame -> for every scene [plan -> write] -> review -> fix flagged scenes -> save.
    Fast mode (careful=False):  frame -> write every scene -> save.
    `progress(stage, i, n)` is awaited before every step so a UI can show it. Stages:
    brief | frame | plan | scene | review | fix | save.
    Raises GenerationError (or GenerationCancelled) with a message that is safe to show to the user.
    """
    if not MIN_SCENES <= req.scenes <= MAX_SCENES:
        raise GenerationError(f"the number of scenes must be {MIN_SCENES}-{MAX_SCENES}")
    n = req.scenes

    async def note(stage: str, i: int = 0):
        if progress:
            await progress(stage, i, n)

    # Step 0: a free-text design brief after "thinking" (careful mode)
    brief = ""
    if req.careful:
        await note("brief")
        system, user = build_brief_messages(req)
        brief = await ask_text(llm, system, user, "design brief", cancelled)

    # Step 1: the frame (title, narrator, premise, cast, outline, few-shot, ending)
    await note("frame")
    system, user = build_frame_messages(req, brief)
    frame = await ask_json(llm, system, user, frame_schema(n), lambda d: validate_frame(d, req), "story frame", cancelled)

    # Steps 2..n+1: one scene at a time: plan it (careful), then write it as validated JSON
    scenes: list[dict] = []
    plans: list[str] = []
    for i in range(1, n + 1):
        prev_body = clean(scenes[-1]["body"])[:300] if scenes else None
        plan = ""
        if req.careful:
            await note("plan", i)
            system, user = build_scene_plan_messages(req, frame, i, prev_body)
            plan = await ask_text(llm, system, user, f"plan of scene {i}", cancelled)
        plans.append(plan)
        await note("scene", i)
        system, user = build_scene_messages(req, frame, i, prev_body, plan)
        scenes.append(await ask_json(llm, system, user, scene_schema(), lambda d, i=i: validate_scene(d, req, i),
                                     f"scene {i}", cancelled))

    # Review: a critical read of the whole quest; scenes with serious problems are rewritten once (careful mode)
    if req.careful:
        await note("review", n)
        system, user = build_review_messages(req, frame, scenes)
        review = await ask_text(llm, system, user, "review", cancelled)
        if review:
            system, user = build_issues_messages(review, n)
            verdict = await ask_json(llm, system, user, review_schema(), lambda d: validate_review(d, n), "review summary", cancelled)
            flagged: dict[int, list[str]] = {}
            for issue in verdict["issues"]:
                flagged.setdefault(issue["scene"], []).append(clean(issue["problem"]))
            for i in sorted(flagged)[:2]:  # at most two rewrites: the time budget is finite
                await note("fix", i)
                prev_body = clean(scenes[i - 2]["body"])[:300] if i > 1 else None
                system, user = build_scene_messages(req, frame, i, prev_body, plans[i - 1], " ".join(flagged[i]))
                try:
                    scenes[i - 1] = await ask_json(llm, system, user, scene_schema(), lambda d, i=i: validate_scene(d, req, i),
                                                   f"fix of scene {i}", cancelled)
                except GenerationCancelled:
                    raise
                except GenerationError as e:  # keep the earlier valid version rather than fail the whole job
                    log.warning("Could not fix scene %d: %s", i, redact_sensitive(e))

    # Final step: honour a cancellation received after the last model response.
    await note("save", n)
    if cancelled():
        raise GenerationCancelled("cancelled")
    slug = slugify(frame["title"]) if re.search(r"[A-Za-zА-Яа-я]", frame["title"]) else slugify(req.theme)
    return save_pack(assemble(req, frame, scenes, slug), out_root, slug)
