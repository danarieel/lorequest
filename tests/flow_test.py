"""Run the whole quest without Telegram or a model API (network and model are mocked): python tests/flow_test.py"""
import asyncio
import datetime as dt
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from aiogram import Bot, types  # noqa: E402
from aiogram.exceptions import TelegramForbiddenError  # noqa: E402

import gen_fakes  # noqa: E402
from lorequest.bot.app import Q, QuestApp  # noqa: E402
from lorequest.bot.states import Create  # noqa: E402
from lorequest.core.generator import GenRequest  # noqa: E402
from lorequest.config import Settings  # noqa: E402
from lorequest.core.llm import LLM  # noqa: E402
from lorequest.core.pack import Pack  # noqa: E402
from lorequest.core.registry import PackRegistry  # noqa: E402
from lorequest.core.store import Store  # noqa: E402

OWNER = 111111111
OUT: list = []
FAIL_FOR: set = set()
FAILS = 0


async def fake_call(self, method, request_timeout=None):
    name = type(method).__name__
    if name == "SendChatAction":
        return True
    chat = getattr(method, "chat_id", None)
    if chat in FAIL_FOR:
        raise TelegramForbiddenError(method=method, message="Forbidden: bot can't initiate conversation with a user")
    rm = getattr(method, "reply_markup", None)
    kb = [b.text for row in rm.keyboard for b in row] if rm is not None and hasattr(rm, "keyboard") else None
    if rm is not None and hasattr(rm, "inline_keyboard"):
        buttons = [b for row in rm.inline_keyboard for b in row]
        assert all(len((b.callback_data or "").encode("utf-8")) <= 64 for b in buttons)
        kb = [(b.text, b.callback_data) for b in buttons]  # inline buttons: (label, data)
    OUT.append((chat, name, getattr(method, "text", None) or getattr(method, "caption", None) or "", kb))
    return types.Message(message_id=1, date=dt.datetime.now(), chat=types.Chat(id=1, type="private"))


Bot.__call__ = fake_call


def check(cond, label):
    global FAILS
    print(("  ✅ " if cond else "  ❌ ") + label)
    FAILS += 0 if cond else 1


def sent(needle, to=None):
    return any(needle in t and (to is None or c == to) for c, _, t, _ in OUT)


def make_app(pack_dir, tmp, access="owner", allowed=frozenset(), registry=None, create="allowed"):
    pack = Pack.load(ROOT / pack_dir)
    s = Settings(token="123456:abcdef", owner_id=OWNER, model="fake", base_url="http://x", api_key="",
                 reset=False, access=access, allowed_ids=allowed, token_source="test",
                 operator_language="en", pack_dir=ROOT / pack_dir, data_dir=Path(tmp), create=create)
    llm = LLM(pack, s.base_url, s.model, s.api_key)

    async def fake_ask(messages, fallback, validate=True, required=None):
        return f"Reply, {pack.validation.get('required_substring') or 'ok'}. Fake model answer."

    async def fake_chat_text(system, messages, think=True, temperature=0.7, num_predict=6000, timeout=900):
        return f"Reply, {pack.validation.get('required_substring') or 'ok'}. Fake model answer."

    llm.ask = fake_ask
    llm.chat_text = fake_chat_text
    app = QuestApp(pack, s, Store(Path(tmp) / "state.json"), llm, registry=registry)
    app.store.set_lang(OWNER, "en")   # default language so /start goes straight to the quest (tests)
    return app, pack


async def run_pack(pack_dir, secret_phrase):
    print(f"\n== {pack_dir}: normal mode (/start starts the quest)")
    with tempfile.TemporaryDirectory() as tmp:
        app, pack = make_app(pack_dir, tmp)
        owner_runtime = app.runtime_for(OWNER)
        owner_runtime.llm.model = "owner-only-model"
        other_runtime = app.runtime_for(222)
        check(owner_runtime.llm is not other_runtime.llm and other_runtime.llm.model == "fake",
              "LLM configuration is isolated per user")
        owner_runtime.used_facts.append("owner-only-fact")
        token = app._active_user.set(OWNER)
        try:
            app.next_phrase(OWNER)
        finally:
            app._active_user.reset(token)
        token = app._active_user.set(222)
        try:
            app.next_phrase(222)
        finally:
            app._active_user.reset(token)
        other_runtime = app.runtime_for(222)
        check(owner_runtime.phrase_bag is not other_runtime.phrase_bag,
              "continuation phrase bags are isolated per user")
        check(owner_runtime.used_facts == ["owner-only-fact"] and not other_runtime.used_facts,
              "verified-fact rotation is isolated per user")
        n = 0

        async def say(text, uid=OWNER, age=0, callback=None):
            nonlocal n
            n += 1
            OUT.clear()
            date = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=age)
            if callback:
                msg = types.Message(message_id=n, date=date, chat=types.Chat(id=uid, type="private"),
                                    from_user=types.User(id=uid, is_bot=False, first_name="T"), text="x")
                u = types.Update(update_id=n, callback_query=types.CallbackQuery(
                    id=str(n), from_user=types.User(id=uid, is_bot=False, first_name="T"), chat_instance="c", message=msg, data=callback))
            else:
                ents = [types.MessageEntity(type="bot_command", offset=0, length=len(text.split()[0]))] if text.startswith("/") else None
                u = types.Update(update_id=n, message=types.Message(
                    message_id=n, date=date, chat=types.Chat(id=uid, type="private"),
                    from_user=types.User(id=uid, is_bot=False, first_name="T"), text=text, entities=ents))
            await app.dp.feed_update(app.bot, u)

        def button():
            for _, _, _, kb in reversed(OUT):
                if kb and kb[0] in pack.ui["next_phrases"]:
                    return kb[0]

        OUT.clear()
        first = pack.first
        check(not OUT, "the bot writes nothing before /start")
        await say("/start")
        check(sent(pack.ui["intro"][:12]), "/start auto-uses Telegram name and starts the quest")
        await say("/start", age=3600)
        check(not OUT, "a stale /start is ignored")
        await say("1")
        check(sent(pack.ui["press_start"]), "moves are not accepted before the start button")
        await say(pack.ui["start_button"])
        check(sent(first.title), "the start button opens the first location")
        await say(pack.ui["start_button"])
        check(sent(first.title), "a repeated start button returns to the current location")
        await say(secret_phrase)
        check(sent(pack.secret["early_reply"]), "the secret phrase before its location gives a hint")
        await say("/hint")
        check(sent(pack.hints[0]), "/hint during the story")
        await say("1")
        check(sent(pack.persona["speaker_label"]), "a ready-made option gets a comment")
        await say("2")
        check(sent(pack.ui["waiting_confirm"]), "no move is accepted until the continue button is pressed")
        state = app.dp.fsm.resolve_context(app.bot, OWNER, OWNER)
        before_name_change = await state.get_data()
        await say("✏️ Сменить имя / Change name")
        check(await state.get_state() == Q.name.state, "change-name menu button works during the story")
        await say("▶️ Играть / Play")
        check(sent("2-30") and await state.get_state() == Q.name.state,
              "menu text is treated as invalid name input, not a menu action")
        await say("")
        check(sent("2-30") and await state.get_state() == Q.name.state,
              "an empty hero name is rejected and leaves the input state active")
        await say("O'Брайен")
        after_name_change = await state.get_data()
        check(
            await state.get_state() == Q.playing.state
            and after_name_change.get("stage") == before_name_change.get("stage")
            and after_name_change.get("choices") == before_name_change.get("choices")
            and after_name_change.get("hint_level") == before_name_change.get("hint_level")
            and after_name_change.get("next_action") == before_name_change.get("next_action")
            and after_name_change.get("started") == before_name_change.get("started"),
            "changing a name preserves the active quest state and choices",
        )
        check(sent(first.title), "changing a name returns the player to the current location")
        await say(pack.ui["start_button"])
        check(sent(first.title) and await state.get_state() == Q.playing.state,
              "the start menu button returns to the current scene while playing")
        await say("▶️ Играть / Play")
        check(sent("Which quest") and await state.get_state() == Q.playing.state,
              "the play menu button works during an active quest")
        await say("1")
        check(sent(pack.ui["waiting_confirm"]), "changing a name preserves the pending continue action")
        for loc in pack.locations[1:]:
            await say(button())
            check(sent(loc.title), f"the button leads to '{loc.id}'")
            custom = loc.custom_key
            await say(custom)
            await say("blow everything up")
            if loc.bridge_premise:
                check(any(t.startswith(pack.ui["bridge_format"][:2]) for _, _, t, _ in OUT), f"{loc.id}: a free-text move produces a bridge")
        await say(button())
        check(sent(pack.final["text"][:20]), "regular final scene")
        check(any(("Вердикт" in t) or ("verdict" in str(t).lower()) for _, _, t, _ in OUT), "a verdict precedes the final")
        await say("/hint")
        check(sent(pack.ui["hint_free"]), "no hints in free chat")
        await say("hello")
        check(OUT and OUT[-1][1] == "SendMessage", "free chat replies")
        await say("▶️ Играть / Play")
        check(sent("Which quest") and await app.dp.fsm.resolve_context(app.bot, OWNER, OWNER).get_state() == Q.free.state,
              "the play menu button works in free chat without changing the state")
        OUT.clear()
        await say("", callback="go:model")
        check(any("owner-only-model" in t for _, _, t, _ in OUT), "the owner model button reports the current model")
        check(app.runtime_for(OWNER).llm.model == "owner-only-model" and app.store.model_of(OWNER) is None,
              "the model callback does not change or persist a model")

        token = app._active_user.set(888)
        try:
            non_owner_model_buttons = [
                button.callback_data
                for row in app.kb_free().inline_keyboard
                for button in row
            ]
        finally:
            app._active_user.reset(token)
        check("go:model" not in non_owner_model_buttons,
              "the model button is hidden from non-owners")

        await say(pack.ui["start_button"])
        check(sent(pack.ui["intro"][:12]) and await app.dp.fsm.resolve_context(app.bot, OWNER, OWNER).get_state() == Q.playing.state,
              "the start menu button begins a quest from free chat")

        print(f"== {pack_dir}: access policy")
        for access, allowed, uid, expect in (("owner", frozenset({999}), 999, False), ("list", frozenset({999}), 999, True),
                                             ("list", frozenset({999}), 888, False), ("anyone", frozenset(), 888, True)):
            app2, _ = make_app(pack_dir, tmp, access=access, allowed=allowed)
            if access == "anyone":
                check(not app2.can_switch(uid), "global pack switching is owner-only even with access=anyone")
            OUT.clear()
            u = types.Update(update_id=900 + uid, message=types.Message(
                message_id=1, date=dt.datetime.now(dt.timezone.utc), chat=types.Chat(id=uid, type="private"),
                from_user=types.User(id=uid, is_bot=False, first_name="T"), text="/start",
                entities=[types.MessageEntity(type="bot_command", offset=0, length=6)]))
            await app2.dp.feed_update(app2.bot, u)
            check(bool(OUT) == expect, f"access={access}: user {uid} {'is allowed' if expect else 'is ignored'}")
        print(f"== {pack_dir}: secret ending and restart")
        app.store.reset()
        app.store.set_lang(OWNER, "en")   # reset() drops the file: restore the default language
        await say("/start")
        await say("Alex")
        await say(pack.ui["start_button"])
        for loc in pack.locations[:-1]:
            await say("1")
            await say(button())
        await say(secret_phrase)
        check(sent(pack.secret["text"][:20]) and sent(pack.secret.get("final_prefix", "")[:6] or pack.final["text"][:10]),
              "secret scene + final")
        check(not any("verdict" in t.lower() for _, _, t, _ in OUT), "no verdict in the secret ending")
        check((await app.dp.fsm.resolve_context(app.bot, OWNER, OWNER).get_state()) == Q.free.state, "free chat after the final")

        # "restart": FSM is empty, progress comes from the file
        app.store.reset()
        app.store.save_stage(OWNER, pack.first.id)
        await app.dp.fsm.resolve_context(app.bot, OWNER, OWNER).clear()
        await say("something")
        check(sent(pack.ui["resumed"]) and sent(pack.first.title), "after a restart the player returns to their location")
async def run_create():
    """The /create dialog: topic -> genre -> scenes -> hero -> confirm -> a saved pack -> /play (the model is faked)."""
    print("\n== /create dialog and /play")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "packs"                       # a packs root with the demo pack inside
        (root / "lighthouse").mkdir(parents=True)
        (root / "lighthouse" / "pack.yaml").write_text((ROOT / "packs/lighthouse/pack.yaml").read_text(encoding="utf-8"), encoding="utf-8")
        app, _ = make_app("packs/template", tmp, access="anyone", registry=PackRegistry(root), create="allowed")
        app.s.generated_dir = root / "generated"
        fake = gen_fakes.FakeLLM(GenRequest("A haunted lighthouse", 3, "Alex"))
        app.llm.chat_json, app.llm.chat_text = fake.chat_json, fake.chat_text
        n = 500

        async def say(text, uid=OWNER, application=None, first_name="Alex", callback=None):
            nonlocal n
            n += 1
            OUT.clear()
            a = application or app
            user = types.User(id=uid, is_bot=False, first_name=first_name)
            chat = types.Chat(id=uid, type="private")
            if callback:
                bot_user = types.User(id=999999, is_bot=True, first_name="QuestBot")
                msg = types.Message(message_id=n, date=dt.datetime.now(dt.timezone.utc), chat=chat, from_user=bot_user, text="x")
                u = types.Update(update_id=n, callback_query=types.CallbackQuery(id=str(n), from_user=user, chat_instance="c", message=msg, data=callback))
            else:
                ents = [types.MessageEntity(type="bot_command", offset=0, length=len(text.split()[0]))] if text.startswith("/") else None
                u = types.Update(update_id=n, message=types.Message(message_id=n, date=dt.datetime.now(dt.timezone.utc), chat=chat,
                                                                    from_user=user, text=text, entities=ents))
            await a.dp.feed_update(a.bot, u)

        await say("", callback="go:start")
        start_fsm = app.dp.fsm.resolve_context(app.bot, OWNER, OWNER)
        check(
            await start_fsm.get_state() == Q.playing.state,
            "the start menu callback uses the clicking user's saved language",
        )
        await say("", callback="go:create")
        check(sent("Choose the story language"), "the create menu callback uses the clicking user")
        await say("/cancel")

        restricted, _ = make_app("packs/template", tmp, access="anyone", create="owner")
        await say("", uid=888, application=restricted, callback="go:create")
        check(sent("not available"), "go:create checks cb.from_user and denies a non-owner")
        await say("", uid=888, application=restricted, callback="go:lang")
        await say("", uid=888, application=restricted, callback="lang:ru")
        check(restricted.store.lang(888) == "ru", "go:lang and language selection use cb.from_user")
        await say("", uid=888, application=restricted, callback="go:start")
        check(restricted.store.name(888) == "Alex", "go:start uses cb.from_user instead of the bot message sender")

        await say("▶️ Играть / Play")
        check(sent("Which quest"), "the play menu button works with no FSM state")
        await say(app.pack.ui["start_button"])
        check(sent(app.pack.ui["intro"][:12]), "the start menu button works with no FSM state")
        await app.dp.fsm.resolve_context(app.bot, OWNER, OWNER).clear()
        await say("📜 Создать историю / Create story")
        check(await app.dp.fsm.resolve_context(app.bot, OWNER, OWNER).get_state() == Create.lang.state,
              "the create menu button works with no FSM state")
        await say("/cancel")
        await say("/create")
        check(sent("Choose the story language") and sent("language"), "/create asks for the story language first")
        create_fsm = app.dp.fsm.resolve_context(app.bot, OWNER, OWNER)
        await say("▶️ Играть / Play")
        check(await create_fsm.get_state() == Create.lang.state and not sent("Which quest"),
              "menu buttons do not intercept text while the create dialog is active")
        await say("/cancel")
        await say("/create")
        await say("", callback="lang:en")
        check(sent("What should the quest be about") and sent("Example"), "language chosen, now asks for the topic")
        await say("x")
        check(sent("3-200 characters"), "a too short topic is rejected")
        await say("create me a quest about a haunted lighthouse")
        check(sent("Pick a genre") and any(kb and "Horror" in kb for _, _, _, kb in OUT), "the genre is asked with buttons")
        await say("Disco")
        check(sent("Pick a genre"), "an unknown genre is re-asked")
        await say("Horror")
        check(sent("How many scenes") and any(kb and kb[0] == "2" for _, _, _, kb in OUT), "the scene count is asked with buttons")
        await say("9")
        check(sent("Choose a number"), "a wrong scene count is rejected")
        await say("3")
        check(sent("hero's name") and any(kb == ["Alex"] for _, _, _, kb in OUT), "the hero's name is asked, the Telegram name is offered as a button")
        await say("A<b>")
        check(sent("2-30 letters"), "a hero name with markup is rejected")
        await say("Alex")
        check(sent("Genre: Horror") and sent("Scenes: 3"), "the summary shows the genre and asks for confirmation")
        await say("Generate")
        check(sent("is ready (3 scenes)"), "the result message reports the scene count")
        check(any(isinstance(kb, list) and kb and isinstance(kb[0], tuple) and kb[0][1].startswith("pk:generated/") for _, _, _, kb in OUT), "an inline Play-now button is offered")
        check(any(name == "SendDocument" for _, name, _, _ in OUT), "pack.yaml is attached")
        check("Genre/tone: horror" in fake.text_calls[0]["user"] and all(c["think"] for c in fake.text_calls), "the genre reaches the generator and thinking is on")
        folders = list((root / "generated").iterdir())
        check(len(folders) == 1 and Pack.load(folders[0]).locations[2].bridge_premise is None, "the saved pack loads with the real loader")
        check((await app.dp.fsm.resolve_context(app.bot, OWNER, OWNER).get_state()) is None, "the dialog state is cleared afterwards")

        pack_id = f"generated/{folders[0].name}"
        await say("/play")
        check(sent("Which quest") and any(isinstance(kb, list) and ("lighthouse" in str(kb) or "Last Light" in str(kb)) for _, _, _, kb in OUT), "/play lists the available quests")
        check(any(isinstance(kb, list) and any(d == f"pk:{pack_id}" for _, d in kb) for _, _, _, kb in OUT), "the generated quest is in the /play list")
        await say("", callback=f"pk:{pack_id}")
        title = Pack.load(folders[0]).meta["title"]
        check(app.runtime_for(OWNER).pack.meta["title"] == title and sent(app.runtime_for(OWNER).pack.ui["intro"][:6]), "pressing a quest switches only this user pack and starts it")
        await say("", callback="pk:../../etc")
        check(app.runtime_for(OWNER).pack.meta["title"] == title, "a malicious callback id cannot leave the packs root")
        await say("/play", uid=888)
        check(sent("Only the bot owner"), "a non-owner cannot switch quests even when access=anyone")
        await say("", uid=888, callback="pk:lighthouse")
        check(app.runtime_for(888).pack.meta["title"] == Pack.load(ROOT / "packs/template").meta["title"],
              "a rejected non-owner callback leaves their default pack unchanged")
        check(app.runtime_for(OWNER).pack.meta["title"] == title,
              "a rejected non-owner callback leaves the owner's selected pack unchanged")
        restarted, _ = make_app(
            "packs/template",
            tmp,
            access="anyone",
            registry=PackRegistry(root),
            create="allowed",
        )
        check(restarted.runtime_for(OWNER).pack.meta["title"] == title,
              "the selected pack is restored after an application restart")
        check(restarted.runtime_for(888).pack.meta["title"] == Pack.load(ROOT / "packs/template").meta["title"],
              "non-owner default pack state is restored independently")

        await say("/create")
        await say("Another topic")
        await say("/cancel")
        check(sent("Cancelled"), "/cancel stops the dialog")

        class StubState:
            def __init__(self, data):
                self.data = data
                self.current_state = None

            async def get_data(self):
                return dict(self.data)

            async def set_state(self, state):
                self.current_state = state

            async def clear(self):
                self.data.clear()
                self.current_state = None

        expired_app, _ = make_app(
            "packs/template",
            tmp,
            access="anyone",
            create="allowed",
        )
        expired_message = types.Message(
            message_id=900,
            date=dt.datetime.now(dt.timezone.utc),
            chat=types.Chat(id=OWNER, type="private"),
            from_user=types.User(id=OWNER, is_bot=False, first_name="Alex"),
            text="Generate",
        ).as_(expired_app.bot)
        await expired_app._run_create(expired_message, StubState({"lang": "en"}))
        check(sent("dialog expired"), "an expired generation dialog is rejected safely")

        queued_app, _ = make_app(
            "packs/template",
            tmp,
            access="anyone",
            create="allowed",
        )
        queued_app.s.generated_dir = root / "queued-generated"
        queued_message = types.Message(
            message_id=901,
            date=dt.datetime.now(dt.timezone.utc),
            chat=types.Chat(id=OWNER, type="private"),
            from_user=types.User(id=OWNER, is_bot=False, first_name="Alex"),
            text="Generate",
        ).as_(queued_app.bot)
        queued_state = StubState({
            "lang": "en",
            "topic": "A queued lighthouse mystery",
            "tone": "horror",
            "count": 3,
            "hero": "Alex",
        })
        await queued_app._gen_lock.acquire()
        queued_generation = asyncio.create_task(
            queued_app._run_create(queued_message, queued_state)
        )
        for _ in range(20):
            if sent("Another generation is running"):
                break
            await asyncio.sleep(0)
        check(
            sent("Another generation is running"),
            "queued generation waits behind the active generation lock",
        )
        queued_app._cancel.add(OWNER)
        queued_app._gen_lock.release()
        await queued_generation
        check(sent("Cancelled"), "a queued generation can be cancelled before it starts")
        for policy, access, uid, expect in (("owner", "anyone", 888, False), ("allowed", "anyone", 888, True),
                                            ("off", "owner", OWNER, False), ("owner", "owner", OWNER, True)):
            app2, _ = make_app("packs/template", tmp, access=access, create="allowed")
            app2.s.create = policy
            await say("/create", uid=uid, application=app2)
            check(sent("Choose the story language") == expect, f"create={policy}, access={access}: user {uid} {'may' if expect else 'may not'} use /create")


def run():
    asyncio.run(run_pack("packs/lighthouse", "Let there be light!"))
    asyncio.run(run_pack("packs/template", "open sesame"))
    asyncio.run(run_create())
    print("\nTOTAL:", "all checks passed ✅" if FAILS == 0 else f"failed checks: {FAILS} ❌")
    assert FAILS == 0


def test_flow():
    run()


if __name__ == "__main__":
    run()
