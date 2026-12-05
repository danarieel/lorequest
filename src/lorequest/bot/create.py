"""Telegram handlers for pack selection and the /create dialog."""
from __future__ import annotations

import html
from typing import TYPE_CHECKING

from aiogram import F, types
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    KeyboardButton,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)

from ..core.generator import MAX_SCENES, MIN_SCENES, normalize_hero, normalize_topic
from .messages import t
from .states import Create, Q
from .messages import MENU_CREATE_TEXTS, MENU_PLAY_TEXTS

if TYPE_CHECKING:
    from .app import QuestApp


TONES = {
    "horror": ("Horror", "Хоррор"),
    "fantasy": ("Fantasy", "Фэнтези"),
    "mystery": ("Mystery", "Детектив"),
    "adventure": ("Adventure", "Приключение"),
    "sci-fi": ("Sci-fi", "Фантастика"),
    "humor": ("Humor", "Юмор"),
}


def register_create_handlers(app: QuestApp) -> None:
    """Registers /play and the /create dialog: topic -> genre -> scenes -> hero name -> confirm -> generation."""
    dp, lang = app.dp, app.s.operator_language
    idx = 1 if lang == "ru" else 0
    # button label (either language) -> genre key
    tone_by_label = {label.lower(): key for key, labels in TONES.items() for label in labels}

    def T(key: str, **kw) -> str:
        return t(lang, key, **kw)

    def keyboard(*rows: list[str]) -> ReplyKeyboardMarkup:
        return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=x) for x in row] for row in rows],
                                   resize_keyboard=True, one_time_keyboard=True)

    @dp.message(Command("play"))
    async def play_menu_handler(message: types.Message):
        await app.play_cmd(message, user=message.from_user)

    @dp.message(StateFilter(None, Q.playing, Q.free), F.text.in_(MENU_CREATE_TEXTS))
    async def menu_create(message: types.Message, state: FSMContext):
        await app.start_create_dialog(message, state)

    @dp.message(StateFilter(None, Q.playing, Q.free), F.text.in_(MENU_PLAY_TEXTS))
    async def menu_play(message: types.Message):
        await app.start_play_menu(message)

    @dp.callback_query(F.data.startswith("pk:"))
    async def play_pick(cb: types.CallbackQuery, state: FSMContext):
        await app.bot.answer_callback_query(cb.id)  # stops the loading spinner on the button
        chat_id = cb.message.chat.id
        if not app.can_switch(cb.from_user.id):
            await app.bot.send_message(chat_id, T("play_denied"))
            return
        pack = app.registry.load(cb.data[3:])
        if pack is None:
            await app.bot.send_message(chat_id, T("play_missing"))
            return
        app.switch_pack(pack)
        app.store.set_pack(cb.from_user.id, cb.data[3:])
        await state.clear()
        if cb.data[3:].startswith("generated/"):  # generated packs carry validation.required_substring from the generator
            await app.begin(chat_id, state)
        else:
            await app.ask_hero(chat_id, state, own=cb.from_user.first_name or "")

    @dp.message(Command("create"))
    async def create_command_handler(message: types.Message, state: FSMContext):
        await app.create_cmd(message, state, user=message.from_user)

    @dp.callback_query(Create.lang, F.data.startswith("lang:"))
    async def create_lang_pick(cb: types.CallbackQuery, state: FSMContext):
        await app.bot.answer_callback_query(cb.id)
        lang = cb.data[5:]  # "en" or "ru"
        await state.update_data(lang=lang)
        await state.set_state(Create.topic)
        await cb.message.answer(t(lang, "create_ask_topic"), reply_markup=ReplyKeyboardRemove())

    @dp.message(Command("cancel"), StateFilter(Create))
    async def create_cancel(message: types.Message, state: FSMContext):
        if await state.get_state() == Create.working.state:
            app._cancel.add(message.chat.id)  # the generator checks this flag between model calls
            await message.answer(T("create_cancelling"))
            return
        await state.clear()
        await message.answer(T("create_cancelled"), reply_markup=ReplyKeyboardRemove())

    @dp.message(Create.topic, F.text)
    async def create_topic(message: types.Message, state: FSMContext):
        if message.text.startswith("/"):
            await message.answer(app.ui["unknown_command"])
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
            await message.answer(app.ui["unknown_command"])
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
            await message.answer(app.ui["unknown_command"])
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
            await message.answer(app.ui["unknown_command"])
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
            await message.answer(app.ui["unknown_command"])
            return
        answer = message.text.strip().lower()
        if answer in {T("create_btn_go").lower(), "generate", "генерировать"}:
            await app._run_create(message, state)
        elif answer in {T("create_btn_cancel").lower(), "cancel", "отмена"}:
            await state.clear()
            await message.answer(T("create_cancelled"), reply_markup=ReplyKeyboardRemove())
        else:
            await message.answer(f"{T('create_btn_go')} / {T('create_btn_cancel')}",
                                 reply_markup=keyboard([T("create_btn_go"), T("create_btn_cancel")]))

    @dp.message(Create.working, F.text)
    async def create_busy(message: types.Message):
        await message.answer(T("create_progress_frame"))  # the generation is running: just show that we are busy

