"""Telegram layer: aiogram handlers, FSM, keyboards."""
from __future__ import annotations

import asyncio
import copy
import html
import logging
import random
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone

from aiogram import BaseMiddleware, Bot, Dispatcher, F, types
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramUnauthorizedError
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup,
                           ReplyKeyboardRemove)
from aiogram.utils.chat_action import ChatActionSender

from ..config import Settings
from ..core.generator import (MAX_SCENES, MIN_SCENES, GenerationCancelled, GenerationError, GenRequest, generate_pack,
                              normalize_hero, normalize_topic)
from ..core.llm import LLM
from ..core.registry import PackRegistry
from .messages import t
from ..core.pack import Location, Pack
from ..core.store import Store

log = logging.getLogger("lorequest")
FREE = "free"
@dataclass
class UserRuntime:
    """Mutable quest runtime isolated to one Telegram user."""

    pack: Pack | None
    llm: LLM | None
    used_facts: list[str] = field(default_factory=list)
    history: list[dict] = field(default_factory=list)
    phrase_bag: list[str] = field(default_factory=list)
    last_phrase: str | None = None


TONES = {
    "horror": ("Horror", "Хоррор"), "fantasy": ("Fantasy", "Фэнтези"), "mystery": ("Mystery", "Детектив"),
    "adventure": ("Adventure", "Приключение"), "sci-fi": ("Sci-fi", "Фантастика"), "humor": ("Humor", "Юмор"),
}


class Q(StatesGroup):
    playing = State()
    free = State()
    lang = State()      # choosing the story language at the start (en/ru)
    name = State()      # asking the hero's name at the start (before the story begins)


class Create(StatesGroup):
    """States of the /create dialog (collecting the data for a generated pack)."""
    lang = State()       # waiting for the story language (en/ru)
    topic = State()      # waiting for the quest topic
    tone = State()       # waiting for the genre (optional)
    count = State()      # waiting for the number of scenes
    hero = State()       # waiting for the hero's name
    confirm = State()    # waiting for "Generate" / "Cancel"
    working = State()    # the generation is running


class AccessMiddleware(BaseMiddleware):
    """Lets in only allowed users (see QuestApp.is_allowed) and drops stale /start commands."""

    def __init__(self, app: "QuestApp"):
        self.app = app

    async def __call__(self, handler, event, data):
        uid = event.from_user.id if event.from_user else None
        chat = getattr(event, "chat", None)
        if chat is None:
            chat = getattr(getattr(event, "message", None), "chat", None)
        if chat is not None and chat.type != "private":
            log.info("Ignoring updates outside private chats")
            return None
        if not self.app.is_allowed(uid):
            log.info("Ignoring message from an unauthorized user")
            return None
        text, date = getattr(event, "text", None), getattr(event, "date", None)
        if text and text.startswith("/start") and date:
            age = (datetime.now(timezone.utc) - date).total_seconds()
            if age > 900:  # a /start queued during downtime must not start a quest retroactively
                log.info("Ignoring stale /start (%.0f s)", age)
                return None
        token = self.app._active_user.set(uid)
        try:
            return await handler(event, data)
        finally:
            self.app._active_user.reset(token)


class QuestApp:
    def __init__(self, pack: Pack | None, settings: Settings, store: Store, llm: LLM | None, bot: Bot | None = None,
                 registry: PackRegistry | None = None):
        self.s, self.store = settings, store
        self._default_runtime = UserRuntime(pack, llm)
        self._runtimes: dict[int, UserRuntime] = {}
        self._active_user: ContextVar[int | None] = ContextVar("lorequest_active_user", default=None)
        self.bot = bot or Bot(token=settings.token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
        self.dp = Dispatcher()
        self._gen_lock = asyncio.Lock()
        self._cancel: set[int] = set()
        self.registry = registry or PackRegistry(settings.pack_dir.parent)
        self.dp.message.outer_middleware(AccessMiddleware(self))
        self.dp.callback_query.outer_middleware(AccessMiddleware(self))
        self._register()

    def is_allowed(self, uid: int | None) -> bool:
        """Who may use the bot: owner (default), list (owner + allowed_ids) or anyone."""
        s = self.s
        if uid is None:
            return False
        if s.access == "anyone" or uid == s.owner_id:
            return True
        return s.access == "list" and uid in s.allowed_ids

    def runtime_for(self, uid: int | None = None) -> UserRuntime:
        """Return the active user's runtime, cloning the default runtime on first use."""
        user_id = self._active_user.get() if uid is None else uid
        if user_id is None:
            return self._default_runtime
        if user_id not in self._runtimes:
            base = self._default_runtime
            pack = base.pack
            selected_pack_id = self.store.pack_of(user_id)
            selected_pack = self.registry.load(selected_pack_id) if selected_pack_id else None
            selected_model = self.store.model_of(user_id)
            model = selected_model or (base.llm.model if base.llm is not None else self.s.model)
            if selected_pack is not None:
                pack = selected_pack
                cloned_llm = LLM(
                    pack,
                    self.s.base_url,
                    model,
                    self.s.api_key,
                    self.s.review_model,
                )
            else:
                cloned_llm = copy.copy(base.llm) if base.llm is not None else None
                if cloned_llm is not None:
                    if base.llm.reviewer is base.llm:
                        cloned_llm.reviewer = cloned_llm
                    else:
                        cloned_llm.reviewer = copy.copy(base.llm.reviewer)
            if cloned_llm is not None:
                cloned_llm.model = model
            self._runtimes[user_id] = UserRuntime(pack, cloned_llm)
        return self._runtimes[user_id]

    @property
    def pack(self) -> Pack | None:
        return self.runtime_for().pack

    @property
    def llm(self) -> LLM | None:
        return self.runtime_for().llm

    @property
    def ui(self) -> dict | None:
        pack = self.pack
        return pack.ui if pack else None

    def switch_pack(self, pack: Pack):
        """Switch only the active user's quest runtime."""
        runtime = self.runtime_for()
        model = runtime.llm.model if runtime.llm is not None else self.s.model
        runtime.pack = pack
        runtime.llm = LLM(pack, self.s.base_url, model, self.s.api_key, self.s.review_model)
        runtime.used_facts.clear()
        runtime.phrase_bag.clear()
        runtime.last_phrase = None
        runtime.history.clear()


    # ---------- keyboards ----------
    def kb_choices(self, loc: Location) -> ReplyKeyboardMarkup:
        row = [KeyboardButton(text=str(i)) for i in range(1, len(loc.options) + 2)]
        return ReplyKeyboardMarkup(keyboard=[row], resize_keyboard=True, one_time_keyboard=False,
                                   input_field_placeholder=self.ui["choice_placeholder"])

    def kb_start(self) -> ReplyKeyboardMarkup:
        return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=self.ui["start_button"])]],
                                   resize_keyboard=True, one_time_keyboard=True)

    def next_phrase(self, chat_id: int) -> str:
        """Return a shuffled continuation phrase from this user's private bag."""
        runtime = self.runtime_for()
        if not runtime.phrase_bag:
            runtime.phrase_bag = list(self.ui["next_phrases"])
            random.shuffle(runtime.phrase_bag)
            if len(runtime.phrase_bag) > 1 and runtime.phrase_bag[-1] == runtime.last_phrase:
                runtime.phrase_bag[0], runtime.phrase_bag[-1] = (
                    runtime.phrase_bag[-1],
                    runtime.phrase_bag[0],
                )
        runtime.last_phrase = runtime.phrase_bag.pop()
        return runtime.last_phrase

    def kb_next(self, chat_id: int) -> ReplyKeyboardMarkup:
        return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=self.next_phrase(chat_id))]], resize_keyboard=True,
                                   one_time_keyboard=True, input_field_placeholder=self.ui["confirm_placeholder"])

    def kb_lang(self) -> InlineKeyboardMarkup:
        """Language picker for the player (en / ru)."""
        return InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="English", callback_data="lang:en"),
            InlineKeyboardButton(text="Русский", callback_data="lang:ru"),
        ]])

    def kb_name(self, own: str = "") -> ReplyKeyboardMarkup | None:
        """Keyboard with the Telegram first name offered as a ready button for the hero's name."""
        own = normalize_hero(own) or ""
        if not own:
            return None
        return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=own)]], resize_keyboard=True, one_time_keyboard=True)

    def kb_menu(self) -> InlineKeyboardMarkup:
        """Small player menu shown at the start / after the final: play, create own story, change language."""
        return InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=self.ui["start_button"], callback_data="go:start")],
            [InlineKeyboardButton(text="📜 Create your own story / Создать свою историю", callback_data="go:create")],
            [InlineKeyboardButton(text="🌐 Language / Язык", callback_data="go:lang")],
        ])

    def kb_main_menu(self) -> ReplyKeyboardMarkup:
        """Persistent main menu with buttons for all main actions (always visible)."""
        if not self.ui:
            # Fallback when no pack is loaded
            return ReplyKeyboardMarkup(
                keyboard=[
                    [KeyboardButton(text="📜 Создать историю / Create story")],
                    [KeyboardButton(text="▶️ Играть / Play")],
                    [KeyboardButton(text="🌐 Язык / Language")],
                ],
                resize_keyboard=True,
                one_time_keyboard=False,
                input_field_placeholder="Выберите действие..."
            )
        return ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text=self.ui["start_button"])],
                [KeyboardButton(text="📜 Создать историю / Create story"), KeyboardButton(text="▶️ Играть / Play")],
                [KeyboardButton(text="🌐 Язык / Language"), KeyboardButton(text="✏️ Сменить имя / Change name")],
            ],
            resize_keyboard=True,
            one_time_keyboard=False,
            input_field_placeholder=self.ui["choice_placeholder"]
        )


    def kb_free(self) -> InlineKeyboardMarkup:
        """Inline buttons in free chat: change the test model, or restart the quest (no admin /start needed to exit)."""
        rows = [[
            InlineKeyboardButton(
                text=f"🔍 Модель: {self.llm.model if self.llm else self.s.model}",
                callback_data=f"go:model:{self.llm.model if self.llm else self.s.model}",
            )
        ]]
        rows.append([
            InlineKeyboardButton(text="🔄 Начать заново / Restart", callback_data="go:restart")
        ])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    # ---------- stages ----------
    async def enter_stage(self, state: FSMContext, uid: int, stage: str):
        if stage == FREE:
            await state.set_state(Q.free)
        else:
            await state.set_state(Q.playing)
            await state.update_data(stage=stage)
        self.store.save_stage(uid, stage)

    async def ask_language(self, chat_id: int, state: FSMContext):
        """Ask the player for their story language (en/ru) before the story starts."""
        await state.set_state(Q.lang)
        await self.bot.send_message(chat_id, t(self.s.operator_language, "lang_choose"),
                                   reply_markup=self.kb_lang())

    async def begin(self, chat_id: int, state: FSMContext, hero: str | None = None):
        """Start a fresh story: intro text + the start button. `hero` is the name the narrator will address."""
        self.runtime_for().history.clear()
        if hero is None:
            hero = (await state.get_data()).get("hero") or self.store.name(chat_id) or "traveler"
        await self.enter_stage(state, chat_id, self.pack.first.id)
        await state.update_data(hero=hero, custom=False, started=False, next_action=None, choices=[], hint_level=0, secret=False)
        await self.bot.send_message(chat_id, self.ui["intro"], reply_markup=self.kb_start())

    async def ask_hero(self, chat_id: int, state: FSMContext, own: str = ""):
        """Ask the hero's name before the story begins (the narrator addresses the player by it)."""
        await state.set_state(Q.name)
        await self.bot.send_message(chat_id, t(self.s.operator_language, "ask_name"), reply_markup=self.kb_name(own))

    async def _hero(self, state: FSMContext, chat_id: int) -> str:
        """The hero's name of the player: from the FSM, from the store, or a fallback."""
        return (await state.get_data()).get("hero") or self.store.name(chat_id) or "traveler"

    async def send_image(self, chat_id: int, name: str | None):
        """Send an image from the pack folder; a missing file is simply skipped."""
        if not name:
            return
        path = self.pack.image_path(name)
        if path and path.exists():
            try:
                await self.bot.send_photo(chat_id, photo=FSInputFile(path))
            except Exception:
                log.exception("Could not send %s", path)
        else:
            log.warning("No image %s, sending text only", path)

    async def send_location(self, chat_id: int, loc: Location):
        await self.send_image(chat_id, loc.image)
        await self.bot.send_message(chat_id, loc.render(), reply_markup=self.kb_choices(loc))

    async def make_verdict(self, chat_id: int, choices: list[str], hero: str) -> str:
        if len(choices) < 2 or not self.pack.final.get("verdict", {}).get("enabled", True):
            return ""
        steps = "\n".join(f"{i}) {c}" for i, c in enumerate(choices, 1))
        prompt = self.pack.prompts["verdict"].format(steps=steps, hero=hero)
        async with ChatActionSender.typing(bot=self.bot, chat_id=chat_id):
            return await self.llm.ask([{"role": "user", "content": prompt}], fallback="", required_substring=hero.lower())

    async def advance(self, chat_id: int, state: FSMContext, action: str):
        """Go to the next location (action is its id) or to the final (action == 'final')."""
        await state.update_data(next_action=None, custom=False)
        if action != "final":
            await self.enter_stage(state, chat_id, action)
            await self.send_location(chat_id, self.pack.loc(action))
            return
        data = await state.get_data()
        secret = data.get("secret", False)
        if not secret:
            verdict = await self.make_verdict(chat_id, data.get("choices", []), await self._hero(state, chat_id))
            if verdict:
                fmt = self.pack.final.get("verdict", {}).get("format", "⚖️ <i>{verdict}</i>")
                await self.bot.send_message(chat_id, fmt.format(verdict=html.escape(verdict)),
                                            reply_markup=ReplyKeyboardRemove())
                await asyncio.sleep(3)
        await self.send_image(chat_id, self.pack.final.get("image"))
        prefix = (self.pack.secret.get("final_prefix", "") if secret and self.pack.secret else "")
        await self.bot.send_message(chat_id, prefix + self.pack.final["text"], reply_markup=self.kb_free())
        await self.enter_stage(state, chat_id, FREE)

    async def resume(self, chat_id: int, state: FSMContext, stage: str, pressed_next: bool = False):
        """Return the player to the saved stage (after a bot restart or a repeated /start)."""
        if stage == FREE or stage not in {loc.id for loc in self.pack.locations}:
            await self.enter_stage(state, chat_id, FREE)
            await self.bot.send_message(chat_id, self.ui["resumed_free"])
            return
        await self.enter_stage(state, chat_id, stage)
        await state.update_data(custom=False, started=True, next_action=None)
        if pressed_next:  # the player pressed "continue" after the restart
            await self.advance(chat_id, state, self.pack.next_id(stage))
        else:
            await self.bot.send_message(chat_id, self.ui["resumed"])
            await self.send_location(chat_id, self.pack.loc(stage))

    # ---------- the main turn ----------
    async def on_choice(self, message: types.Message, state: FSMContext):
        data = await state.get_data()
        try:
            loc = self.pack.loc(data["stage"])
        except KeyError:  # the active pack was switched under this player: start over in the new one
            await state.clear()
            await self.begin(message.chat.id, state)
            return
        raw = message.text.strip()[:300]  # limit: long input must not bloat the model context
        chat_id = message.chat.id
        ui, pack = self.ui, self.pack
        hero = await self._hero(state, chat_id)

        # the secret ending, on its own location
        if pack.secret and loc.id == pack.secret["location"] and not data.get("next_action") and pack.is_secret(raw):
            await state.update_data(secret=True, custom=False, choices=[*data.get("choices", []), raw])
            await self.send_image(chat_id, pack.secret.get("image"))
            await message.answer(pack.secret["text"], reply_markup=ReplyKeyboardRemove())
            await asyncio.sleep(4)
            await self.advance(chat_id, state, "final")
            return

        egg = pack.find_egg(raw, loc.id)
        if egg:
            await message.answer(egg)
            return

        if raw == self.ui["start_button"]:  # the start button (works once)
            if loc.id == pack.first.id and not data.get("started"):
                await state.update_data(started=True)
                await self.send_location(chat_id, loc)
            return
        if loc.id == pack.first.id and not data.get("started"):
            await message.answer(self.ui["press_start"], reply_markup=self.kb_start())
            return
        if data.get("next_action"):  # waiting for the "continue" button: no further moves accepted
            await message.answer(self.ui["waiting_confirm"], reply_markup=self.kb_next(message.chat.id))
            return

        custom_mode = data.get("custom", False)
        if custom_mode and raw in loc.option_keys:
            custom_mode = False  # changed their mind and picked a ready-made option
        if raw == loc.custom_key:
            await state.update_data(custom=True)
            await message.answer(loc.custom_prompt)
            return

        is_custom = custom_mode or raw not in loc.option_keys
        choice = (raw if is_custom else loc.options[int(raw) - 1]).replace("«", "").replace("»", "")
        await state.update_data(custom=False, choices=[*data.get("choices", []), choice[:120]])

        prompt = pack.prompts["comment"].format(
            context=loc.context, choice=choice, instruction=loc.instruction, reminder=pack.prompts["reminder"], hero=hero)
        async with ChatActionSender.typing(bot=self.bot, chat_id=chat_id):
            ai = await self.llm.ask([{"role": "user", "content": prompt}], fallback=loc.fallback, required_substring=hero.lower())
        text = self.ui["comment_format"].format(speaker=pack.persona["speaker_label"], text=html.escape(ai))
        fact = pack.find_fact(choice, self.runtime_for().used_facts)
        if fact:
            text += "\n\n" + self.ui["fact_footnote"].format(fact=html.escape(fact))
        await message.answer(text)
        await asyncio.sleep(2)

        # a free-text move may break the logic (an explosion, doing nothing): the bridge explains the way to the next scene
        if is_custom and loc.bridge_premise:
            bridge_prompt = pack.prompts["bridge"].format(choice=choice, premise=loc.bridge_premise, hero=hero)
            async with ChatActionSender.typing(bot=self.bot, chat_id=chat_id):
                bridge = await self.llm.ask([{"role": "user", "content": bridge_prompt}], fallback="", required_substring=hero.lower())
            if bridge:
                await message.answer(self.ui["bridge_format"].format(text=html.escape(bridge)))
                await asyncio.sleep(2)

        nxt = pack.next_id(loc.id)
        await state.update_data(next_action=nxt)
        prompt_key = "confirm_prompt_final" if nxt == "final" else "confirm_prompt"
        await message.answer(self.ui[prompt_key], reply_markup=self.kb_next(chat_id))

    async def give_hint(self, message: types.Message, state: FSMContext):
        level = (await state.get_data()).get("hint_level", 0)
        if level >= len(self.pack.hints):
            await message.answer(self.ui["hint_empty"])
            return
        await state.update_data(hint_level=level + 1)
        await message.answer(self.ui["hint_format"].format(text=html.escape(self.pack.hints[level])))

    async def on_free_chat(self, message: types.Message, state: FSMContext):
        text = message.text.strip()[:600]
        egg = self.pack.find_egg(text, None)
        if egg:
            await message.answer(egg)
            return
        hist = self.runtime_for().history
        hist.append({"role": "user", "content": text})
        recent = [dict(m) for m in hist[-8:]]
        free_prompt = (self.pack.free_chat.get("prompt") or "").format(hero=await self._hero(state, message.chat.id))
        if recent and recent[-1]["role"] == "user":
            recent[-1]["content"] += "\n" + free_prompt  # the instruction goes into the request only, not into the history
        async with ChatActionSender.typing(bot=self.bot, chat_id=message.chat.id):
            # the ending deserves a real monologue, not the game-style short answer: give the model room and a free-chat prompt
            ai = await self.llm.chat_text(free_prompt, recent, think=True, temperature=0.7, num_predict=800)
        ai = self.llm.clean(ai) if ai else self.ui["fallback_reply"]
        hist.append({"role": "assistant", "content": ai})
        await message.answer(html.escape(ai))

    # ---------- handlers ----------
    def _register(self):
        dp = self.dp

        @dp.message(Command("start"))
        async def start_cmd(message: types.Message, state: FSMContext):
            await state.clear()
            if not self.pack:
                # No pack loaded: show main menu
                lang = self.store.lang(message.from_user.id) or self.s.operator_language
                await message.answer(
                    t(lang, "menu_welcome"),
                    reply_markup=self.kb_main_menu()
                )
                return
            lang = self.store.lang(message.from_user.id)
            if not lang:
                await self.ask_language(message.chat.id, state)
                return
            # Auto-use Telegram first_name as hero name (skip manual input)
            hero = normalize_hero(message.from_user.first_name or "traveler") or "traveler"
            await state.update_data(hero=hero)
            self.store.set_name(message.from_user.id, hero)
            await self.begin(message.chat.id, state)

        @dp.message(Q.name, F.text)
        async def hero_name(message: types.Message, state: FSMContext):
            """The player names the hero; the narrator addresses the player by this name from now on."""
            if message.text.startswith("/"):  # commands inside the quest are not player input
                await message.answer(self.ui["unknown_command"])
                return
            lang = self.s.operator_language
            hero = normalize_hero(message.text) or normalize_hero(getattr(message.from_user, "first_name", "") or "")
            if not hero:
                await message.answer(t(lang, "bad_name"))
                return
            await state.update_data(hero=hero)
            self.store.set_name(message.from_user.id, hero)
            # If we're in an active game, just confirm the change and return to the game
            cur_state = await state.get_state()
            if cur_state == Q.playing.state:
                await message.answer(t(lang, "name_changed", name=hero), reply_markup=self.kb_main_menu())
                return
            await self.begin(message.chat.id, state)

        @dp.message(Command("hint"))
        async def hint_cmd(message: types.Message, state: FSMContext):
            cur = await state.get_state()
            if cur == Q.playing.state:
                await self.give_hint(message, state)
            elif cur == Q.free.state:
                await message.answer(self.ui["hint_free"])
            else:
                await message.answer(self.ui["hint_early"])

        @dp.message(Command("lang"))
        async def lang_cmd(message: types.Message, state: FSMContext):
            await state.clear()
            await self.ask_language(message.chat.id, state)

        @dp.callback_query(Q.lang, F.data.startswith("lang:"))
        async def lang_pick(cb: types.CallbackQuery, state: FSMContext):
            await self.bot.answer_callback_query(cb.id)
            lang = cb.data[5:]  # "en" or "ru"
            await state.update_data(lang=lang)
            self.store.set_lang(cb.from_user.id, lang)
            await state.set_state(None)
            await self.ask_hero(cb.message.chat.id, state, own=cb.from_user.first_name or "")

        self._register_create()  # /create must be registered BEFORE the generic text handlers below

        @dp.callback_query(F.data.startswith("go:"))
        async def go_pick(cb: types.CallbackQuery, state: FSMContext):
            await self.bot.answer_callback_query(cb.id)
            action = cb.data[3:]
            if action == "start":
                await self.start_cmd(cb.message, state)
            elif action == "create":
                await self.create_cmd(cb.message, state)
            elif action == "lang":
                await self.lang_cmd(cb.message, state)
            elif action == "restart":
                # free chat is an infinite mode: offer an instant restart without admin commands
                # cb.message.from_user is the bot, but cb.from_user is the actual user who pressed the button
                await state.clear()
                lang = self.store.lang(cb.from_user.id)
                if not lang:
                    await self.ask_language(cb.message.chat.id, state)
                    return
                await self.ask_hero(cb.message.chat.id, state, own=cb.from_user.first_name or "")
            elif action.startswith("model:"):
                # Each user has a separate LLM instance.
                model = action[len("model:"):]
                if model:
                    if self.llm is not None:
                        self.llm.model = model
                    self.store.set_model(cb.from_user.id, model)
                    await cb.message.answer(t(self.s.operator_language, "model_set", model=model))

        @dp.message(Q.playing, F.text)
        async def playing(message: types.Message, state: FSMContext):
            if message.text.startswith("/"):  # commands inside the quest are not player moves
                await message.answer(self.ui["unknown_command"])
                return
            if message.text in self.ui["next_phrases"]:  # the "continue" button: move on
                action = (await state.get_data()).get("next_action")
                if action:
                    await self.advance(message.chat.id, state, action)
                return
            await self.on_choice(message, state)

        @dp.message(Q.free, F.text)
        async def free(message: types.Message, state: FSMContext):
            await self.on_free_chat(message, state)

        @dp.message(StateFilter(None), F.text)
        async def restore(message: types.Message, state: FSMContext):
            # state lost (bot restart): restore it from the saved file
            stage = self.store.stage(message.chat.id)
            if not stage:
                await message.answer(self.ui["not_started"])
                return
            await self.resume(message.chat.id, state, stage, pressed_next=message.text in self.ui["next_phrases"])

        # Persistent menu button handlers (work in any state)
        @dp.message(F.text.in_(["📜 Создать историю / Create story", "Create your own story / Создать свою историю"]))
        async def menu_create(message: types.Message, state: FSMContext):
            await self.create_cmd(message, state)

        @dp.message(F.text.in_(["▶️ Играть / Play", "Play"]))
        async def menu_play(message: types.Message, state: FSMContext):
            await self.play_cmd(message)

        @dp.message(F.text.in_(["🌐 Язык / Language", "Language / Язык"]))
        async def menu_lang(message: types.Message, state: FSMContext):
            await self.lang_cmd(message, state)

        @dp.message(F.text.in_(["✏️ Сменить имя / Change name"]))
        async def menu_change_name(message: types.Message, state: FSMContext):
            await self.ask_hero(message.chat.id, state, own=message.from_user.first_name or "")

        @dp.message(~F.text)
        async def non_text(message: types.Message):
            await message.answer(self.ui["non_text"])

    # ---------- /create and /play ----------
    def can_create(self, uid: int | None) -> bool:
        """Who may generate packs (config.json: "create"). It writes files and keeps the GPU busy, so owner-only by default."""
        policy = self.s.create
        if policy == "off" or uid is None:
            return False
        return uid == self.s.owner_id if policy == "owner" else self.is_allowed(uid)

    def can_switch(self, uid: int | None) -> bool:
        """Any authorized user may switch their own isolated pack runtime."""
        return self.is_allowed(uid)

    def kb_packs(self) -> InlineKeyboardMarkup:
        current = self.registry.id_of(self.pack.root) if self.pack else None
        rows = [[InlineKeyboardButton(text=("★ " if p.id == current else "") + p.title, callback_data=f"pk:{p.id}")]
                for p in self.registry.list() if len(p.id.encode()) <= 60]  # Telegram limits callback data to 64 bytes
        return InlineKeyboardMarkup(inline_keyboard=rows)

    def _register_create(self):
        """Registers /play and the /create dialog: topic -> genre -> scenes -> hero name -> confirm -> generation."""
        dp, lang = self.dp, self.s.operator_language
        idx = 1 if lang == "ru" else 0
        # button label (either language) -> genre key
        tone_by_label = {label.lower(): key for key, labels in TONES.items() for label in labels}

        def T(key: str, **kw) -> str:
            return t(lang, key, **kw)

        def keyboard(*rows: list[str]) -> ReplyKeyboardMarkup:
            return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=x) for x in row] for row in rows],
                                       resize_keyboard=True, one_time_keyboard=True)

        @dp.message(Command("play"))
        async def play_cmd(message: types.Message):
            if not self.can_switch(message.from_user.id):
                await message.answer(T("play_denied"))
                return
            await message.answer(T("play_choose"), reply_markup=self.kb_packs())

        @dp.callback_query(F.data.startswith("pk:"))
        async def play_pick(cb: types.CallbackQuery, state: FSMContext):
            await self.bot.answer_callback_query(cb.id)  # stops the loading spinner on the button
            chat_id = cb.message.chat.id
            if not self.can_switch(cb.from_user.id):
                await self.bot.send_message(chat_id, T("play_denied"))
                return
            pack = self.registry.load(cb.data[3:])
            if pack is None:
                await self.bot.send_message(chat_id, T("play_missing"))
                return
            self.switch_pack(pack)
            self.store.set_pack(cb.from_user.id, cb.data[3:])
            await state.clear()
            if cb.data[3:].startswith("generated/"):  # a pack made by /create already knows its hero
                await self.begin(chat_id, state)
            else:
                await self.ask_hero(chat_id, state, own=cb.from_user.first_name or "")

        @dp.message(Command("create"))
        async def create_cmd(message: types.Message, state: FSMContext):
            if not self.can_create(message.from_user.id):
                await message.answer(T("create_denied"))
                return
            await state.set_state(Create.lang)
            await message.answer(T("create_ask_lang"), reply_markup=self.kb_lang())

        @dp.callback_query(Create.lang, F.data.startswith("lang:"))
        async def create_lang_pick(cb: types.CallbackQuery, state: FSMContext):
            await self.bot.answer_callback_query(cb.id)
            lang = cb.data[5:]  # "en" or "ru"
            await state.update_data(lang=lang)
            await state.set_state(Create.topic)
            await cb.message.answer(t(lang, "create_ask_topic"), reply_markup=ReplyKeyboardRemove())

        @dp.message(Command("cancel"), StateFilter(Create))
        async def create_cancel(message: types.Message, state: FSMContext):
            if await state.get_state() == Create.working.state:
                self._cancel.add(message.chat.id)  # the generator checks this flag between model calls
                await message.answer(T("create_cancelling"))
                return
            await state.clear()
            await message.answer(T("create_cancelled"), reply_markup=ReplyKeyboardRemove())

        @dp.message(Create.topic, F.text)
        async def create_topic(message: types.Message, state: FSMContext):
            if message.text.startswith("/"):
                await message.answer(self.ui["unknown_command"])
                return
            topic = normalize_topic(message.text)
            if topic is None:
                await message.answer(T("create_bad_topic"))
                return
            await state.update_data(topic=topic)
            await state.set_state(Create.tone)
            labels = [v[idx] for v in TONES.values()]
            await message.answer(T("create_ask_tone"), reply_markup=keyboard(labels[:3], labels[3:], [T("create_tone_any")]))

        @dp.message(Create.tone, F.text)
        async def create_tone(message: types.Message, state: FSMContext):
            if message.text.startswith("/"):
                await message.answer(self.ui["unknown_command"])
                return
            answer = message.text.strip().lower()
            if answer in tone_by_label:
                tone = tone_by_label[answer]
            elif answer in {T("create_tone_any").lower(), "any", "any genre", "любой", "любой жанр"}:
                tone = None
            else:
                await message.answer(T("create_ask_tone"))
                return
            await state.update_data(tone=tone)
            await state.set_state(Create.count)
            await message.answer(T("create_ask_count", lo=MIN_SCENES, hi=MAX_SCENES),
                                 reply_markup=keyboard([str(n) for n in range(MIN_SCENES, MAX_SCENES + 1)]))

        @dp.message(Create.count, F.text)
        async def create_count(message: types.Message, state: FSMContext):
            if message.text.startswith("/"):
                await message.answer(self.ui["unknown_command"])
                return
            raw = message.text.strip()
            if not raw.isdigit() or not MIN_SCENES <= int(raw) <= MAX_SCENES:
                await message.answer(T("create_bad_count", lo=MIN_SCENES, hi=MAX_SCENES))
                return
            await state.update_data(count=int(raw))
            await state.set_state(Create.hero)
            own = normalize_hero(message.from_user.first_name or "")  # offer the Telegram name as a ready button
            await message.answer(T("create_ask_hero"), reply_markup=keyboard([own]) if own else ReplyKeyboardRemove())

        @dp.message(Create.hero, F.text)
        async def create_hero(message: types.Message, state: FSMContext):
            if message.text.startswith("/"):
                await message.answer(self.ui["unknown_command"])
                return
            hero = normalize_hero(message.text)  # letters/digits/space/hyphen only (goes into prompts and HTML)
            if hero is None:
                await message.answer(T("create_bad_hero"))
                return
            await state.update_data(hero=hero)
            await state.set_state(Create.confirm)
            data = await state.get_data()
            tone = TONES[data["tone"]][idx] if data.get("tone") else T("create_tone_any")
            await message.answer(
                T("create_confirm", topic=html.escape(data["topic"]), tone=tone, n=data["count"], hero=html.escape(hero)),
                reply_markup=keyboard([T("create_btn_go"), T("create_btn_cancel")]))

        @dp.message(Create.confirm, F.text)
        async def create_confirm(message: types.Message, state: FSMContext):
            if message.text.startswith("/"):
                await message.answer(self.ui["unknown_command"])
                return
            answer = message.text.strip().lower()
            if answer in {T("create_btn_go").lower(), "generate", "генерировать"}:
                await self._run_create(message, state)
            elif answer in {T("create_btn_cancel").lower(), "cancel", "отмена"}:
                await state.clear()
                await message.answer(T("create_cancelled"), reply_markup=ReplyKeyboardRemove())
            else:
                await message.answer(f"{T('create_btn_go')} / {T('create_btn_cancel')}",
                                     reply_markup=keyboard([T("create_btn_go"), T("create_btn_cancel")]))

        @dp.message(Create.working, F.text)
        async def create_busy(message: types.Message):
            await message.answer(T("create_progress_frame"))  # the generation is running: just show that we are busy

    async def _run_create(self, message: types.Message, state: FSMContext):
        """Run the generation for the collected answers and report progress by editing one status message."""
        data = await state.get_data()
        lang = data.get("lang") or self.s.operator_language
        chat_id = message.chat.id
        req = GenRequest(topic=data["topic"], scenes=int(data["count"]), hero=data["hero"], tone=data.get("tone"), language=lang)
        await state.set_state(Create.working)
        if self._gen_lock.locked():
            await message.answer(t(lang, "create_queue"), reply_markup=ReplyKeyboardRemove())
        async with self._gen_lock:
            self._cancel.discard(chat_id)
            status = await message.answer(t(lang, "create_progress_brief"), reply_markup=ReplyKeyboardRemove())
            started = time.time()

            async def progress(stage: str, i: int, n: int):
                text = t(lang, f"create_progress_{stage}", i=i, n=n)
                try:
                    await status.edit_text(f"{text}  ({int(time.time() - started)} s)")
                except Exception:  # e.g. "message is not modified": progress display must never stop the generation
                    pass

            # Create LLM for generation if not exists (e.g. when no pack is loaded)
            gen_llm = self.llm
            if gen_llm is None:
                gen_llm = LLM(
                    Pack.load(self.s.generated_dir.parent / "template"),  # dummy pack for validation
                    self.s.base_url, self.s.model, self.s.api_key, self.s.review_model
                )

            try:
                folder = await generate_pack(gen_llm, req, self.s.generated_dir, progress,
                                             cancelled=lambda: chat_id in self._cancel)
            except GenerationCancelled:
                await message.answer(t(lang, "create_cancelled"))
            except GenerationError as e:
                await message.answer(t(lang, "create_failed", error=html.escape(str(e))))
            except Exception as exc:
                log.error("Pack generation failed (error_type=%s)", type(exc).__name__)
                await message.answer(t(lang, "create_failed", error="internal error, see data/bot.log"))
            else:
                made = Pack.load(folder)
                text = t(lang, "create_done", title=html.escape(made.meta["title"]), n=len(made.locations),
                         folder=html.escape(str(folder)))
                pack_id = self.registry.id_of(folder)
                if pack_id and len(pack_id.encode()) <= 60:   # the pack lies under the packs root: offer to play it right away
                    button = InlineKeyboardButton(text=t(lang, "create_btn_play"), callback_data=f"pk:{pack_id}")
                    await message.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=[[button]]))
                else:
                    await message.answer(text + t(lang, "create_done_cmd", cmd=html.escape(f"python bot.py --pack {folder.as_posix()}")))
                try:
                    await message.answer_document(FSInputFile(folder / "pack.yaml"))
                except Exception:
                    log.exception("Could not attach pack.yaml")
            finally:
                self._cancel.discard(chat_id)
                await state.clear()

    # ---------- operator notifications ----------
    async def notify_owner(self, text: str):
        """Send a message to the owner (if owner_id is configured)."""
        if not self.s.owner_id:
            return
        try:
            await self.bot.send_message(self.s.owner_id, text)
        except Exception:
            log.warning("Could not notify the owner (delivery failed)")

    async def run(self):
        try:
            await self._run()
        finally:
            await self.bot.session.close()

    async def check_token(self):
        """Find out which bot we run as; a bad token gives a clear error instead of a traceback."""
        s = self.s
        try:
            me = await self.bot.get_me()
        except TelegramUnauthorizedError:
            raise SystemExit(t(s.operator_language, "token_rejected", source=s.token_source,
                               bot_id=s.token.split(":")[0]))
        except Exception:
            log.warning("Could not reach Telegram to verify the token (network/VPN?); will keep retrying")
            return
        log.info("Telegram bot authentication succeeded (token source: %s)", s.token_source)

    async def _run(self):
        s, lang = self.s, self.s.operator_language
        await self.check_token()
        if s.reset:
            self.store.reset()
            log.info("Saved progress removed (--reset)")
        model_ok = await self.llm.wait_ready() and await self.llm.ping()
        if not model_ok:
            log.error("Model API is not responding or the model is not found: %s", s.model)
            await self.notify_owner(t(lang, "model_down", model=s.model))
        log.info("SERVE mode (access: %s). Open the bot in Telegram and press /start.", s.access)
        await self.dp.start_polling(self.bot, drop_pending_updates=True)
