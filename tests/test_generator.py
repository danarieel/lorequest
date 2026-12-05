"""Checks for the pack generator (no model API needed): python tests/test_generator.py"""
import asyncio
import sys
from pathlib import Path

from aiohttp import web

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

import gen_fakes  # noqa: E402
from lorequest.core import generator as g  # noqa: E402
from lorequest.core.llm import LLM  # noqa: E402
from lorequest.core.names import required_for_request  # noqa: E402
from lorequest.core.pack import Pack  # noqa: E402


def run(coro):
    return asyncio.run(coro)


def test_slugify_is_path_safe():
    assert g.slugify("Тайна старого маяка") == "tayna-starogo-mayaka"
    assert g.slugify("../../etc/passwd") == "etc-passwd"
    assert g.slugify("...") == "quest" and g.slugify("") == "quest"
    assert len(g.slugify("x" * 200)) <= 40
    assert "/" not in g.slugify("a/b\\c:d")


def test_unique_dir_never_overwrites(tmp_path=None):
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "story").mkdir()
        (root / "story-2").mkdir()
        assert g.unique_dir(root, "story").name == "story-3"


def test_language_detection_and_name_stem():
    assert g.GenRequest("Тайна маяка", 3, "Алекс").language == "ru"
    assert g.GenRequest("A haunted lighthouse", 3, "Alex").language == "en"
    assert g.name_stem("Алексей", "ru") == "алекс"      # Russian names are inflected: only the beginning is required
    assert g.name_stem("Alex", "en") == "alex"


def test_reviewer_reuses_main_llm_when_model_is_unchanged():
    pack = Pack.load(ROOT / "packs/template")
    same = LLM(pack, "http://localhost/v1", "m", "", "m")
    assert same.reviewer is same
    separate = LLM(pack, "http://localhost/v1", "m", "", "m2")
    assert separate.reviewer is not separate
    assert separate.reviewer.model == "m2"


def test_llm_required_substring_is_request_scoped():
    pack = Pack.load(ROOT / "packs/template")
    llm = LLM(pack, "http://localhost/v1", "m", "")
    reply = "The narrator addresses Bob directly in this sufficiently long reply."
    assert llm.valid(reply, required="Bob")
    assert not llm.valid(reply, required="Alice")


def test_generated_pack_uses_its_own_required_name_and_russian_stem():
    pack = Pack.load(ROOT / "packs/template")
    pack.meta["generated_by"] = "lorequest /create"
    pack.meta["language"] = "en"
    pack.validation["required_substring"] = "alex"
    required = required_for_request(pack, "Bob")
    llm = LLM(pack, "http://localhost/v1", "m", "")
    assert required == "alex"
    assert llm.valid("Alex is addressed in this sufficiently long narrator reply.", required=required)

    pack.meta["generated_by"] = None
    pack.meta["language"] = "ru"
    assert required_for_request(pack, "Алексей") == "алекс"
    assert llm.valid("Хранитель обращается к Алексу в этом достаточно длинном ответе.", required="алекс")


def test_validators_explain_what_is_wrong():
    req = g.GenRequest("A haunted lighthouse", 3, "Alex")
    good = gen_fakes.scene(req, 1)
    assert g.validate_scene(good, req, 1) is None
    bad = dict(good, options=["only", "two"])
    assert "exactly 3" in g.validate_scene(bad, req, 1)
    bad = dict(good, fallback="The narrator nods. The storm will remember this.")
    assert "Alex" in g.validate_scene(bad, req, 1)
    bad = dict(good, bridge_premise="")
    assert "bridge_premise" in g.validate_scene(bad, req, 1)           # not the last scene: a bridge is required
    assert g.validate_scene(dict(good, bridge_premise=""), req, 3) is None  # the last scene needs none
    assert "outline" in g.validate_frame(dict(gen_fakes.frame(req), outline=["one sentence only here"]), req)


def test_generate_pack_end_to_end():
    import tempfile
    for topic, hero, lang in (("A haunted lighthouse", "Alex", "en"), ("Тайна старого маяка", "Алекс", "ru")):
        req = g.GenRequest(topic, 3, hero)
        with tempfile.TemporaryDirectory() as tmp:
            steps = []

            async def progress(stage, i, n):
                steps.append((stage, i))

            folder = run(g.generate_pack(gen_fakes.FakeLLM(req), req, Path(tmp), progress))
            pack = Pack.load(folder)                                   # the saved file loads with the real loader
            assert pack.meta["language"] == lang and len(pack.locations) == 3
            assert steps == [("brief", 0), ("frame", 0), ("plan", 1), ("scene", 1), ("plan", 2), ("scene", 2),
                             ("plan", 3), ("scene", 3), ("review", 3), ("save", 3)]
            assert all(loc.image is None and loc.image_prompt for loc in pack.locations)   # prompt, NOT a file name
            assert pack.locations[0].bridge_premise and pack.locations[-1].bridge_premise is None
            assert pack.validation["required_substring"] == g.name_stem(hero, lang)
            assert folder.parent == Path(tmp) and folder.name.replace("-", "").isalnum()


def test_fast_mode_skips_planning_and_review():
    import tempfile
    req = g.GenRequest("A haunted lighthouse", 2, "Alex", careful=False)
    steps, llm = [], gen_fakes.FakeLLM(req)

    async def progress(stage, i, n):
        steps.append(stage)

    with tempfile.TemporaryDirectory() as tmp:
        run(g.generate_pack(llm, req, Path(tmp), progress))
    assert steps == ["frame", "scene", "scene", "save"] and llm.text_calls == []


def test_careful_mode_thinks_and_rewrites_flagged_scenes():
    import tempfile
    req = g.GenRequest("A haunted lighthouse", 3, "Alex", tone="horror")
    issues = [{"scene": 2, "problem": "the second option contradicts scene 1"}]
    llm = gen_fakes.FakeLLM(req, review_issues=issues)
    with tempfile.TemporaryDirectory() as tmp:
        steps = []

        async def progress(stage, i, n):
            steps.append((stage, i))

        run(g.generate_pack(llm, req, Path(tmp), progress))
    assert all(c["think"] for c in llm.text_calls) and len(llm.text_calls) == 1 + 3 + 1   # brief + 3 plans + review
    assert ("fix", 2) in steps and steps.index(("fix", 2)) > steps.index(("review", 3))
    scene_calls = [c for c in llm.calls if "options" in c["schema"]["properties"]]
    assert len(scene_calls) == 3 + 1                                                       # 3 scenes + 1 rewrite
    assert "contradicts scene 1" in scene_calls[-1]["messages"][0]["content"]               # the complaint reached the model
    assert "Genre/tone: horror" in llm.text_calls[0]["user"] and "Plan: " in scene_calls[0]["messages"][0]["content"]


def test_theme_is_extracted_from_a_request():
    assert g.extract_theme("создай мне пак магический с мобами из майнкрафта и страшный!") == "магический с мобами из майнкрафта и страшный"
    assert g.extract_theme("Create me a quest about a haunted mine") == "a haunted mine"
    assert g.extract_theme("Хоррор в шахте") == "Хоррор в шахте"                  # no request wording: unchanged
    assert g.extract_theme("создай мне пак") == "создай мне пак"                    # nothing left: keep the original


def test_repair_loop_sends_the_validator_error_back():
    import tempfile
    req = g.GenRequest("A haunted lighthouse", 2, "Alex")
    broken = dict(gen_fakes.scene(req, 1), options=["only", "two"])
    # frame is fine, scene 1: first answer is invalid JSON-content, second still wrong, third fine
    script = [gen_fakes.frame(req), "not json at all", broken]
    llm = gen_fakes.FakeLLM(req, script)
    llm._scene_no = 0
    with tempfile.TemporaryDirectory() as tmp:
        folder = run(g.generate_pack(llm, req, Path(tmp)))
        assert len(Pack.load(folder).locations) == 2
    retry_calls = [c for c in llm.calls if "outline" not in c["schema"]["properties"]][:3]
    last_user = retry_calls[1]["messages"][-1]["content"]
    assert "not valid JSON" in last_user                                # 2nd attempt: the parse error was reported
    assert "exactly 3" in retry_calls[2]["messages"][-1]["content"]     # 3rd attempt: the content error was reported
    assert retry_calls[2]["messages"][-2]["role"] == "assistant"        # ...together with the model's own previous answer


def test_gives_up_after_three_attempts_and_cancel_works():
    import tempfile
    req = g.GenRequest("A haunted lighthouse", 2, "Alex")
    llm = gen_fakes.FakeLLM(req, ["nope", "nope", "nope"])
    with tempfile.TemporaryDirectory() as tmp:
        try:
            run(g.generate_pack(llm, req, Path(tmp)))
            raise AssertionError("must fail")
        except g.GenerationError as e:
            assert "story frame" in str(e)
        assert not list(Path(tmp).iterdir())                           # nothing is left on disk
        try:
            run(g.generate_pack(gen_fakes.FakeLLM(req), req, Path(tmp), cancelled=lambda: True))
            raise AssertionError("must cancel")
        except g.GenerationCancelled:
            pass



def test_cancellation_after_last_model_response_does_not_save_pack():
    import tempfile

    req = g.GenRequest("A haunted lighthouse", 2, "Alex", careful=False)
    cancelled = False

    async def progress(stage, i, n):
        nonlocal cancelled
        if stage == "save":
            cancelled = True

    with tempfile.TemporaryDirectory() as tmp:
        try:
            run(
                g.generate_pack(
                    gen_fakes.FakeLLM(req),
                    req,
                    Path(tmp),
                    progress,
                    cancelled=lambda: cancelled,
                )
            )
            raise AssertionError("must cancel before saving")
        except g.GenerationCancelled:
            pass
        assert not list(Path(tmp).iterdir())


def test_markup_from_the_model_is_neutralised():
    import tempfile
    req = g.GenRequest("A haunted lighthouse", 2, "Alex")
    frame = gen_fakes.frame(req)
    scene1 = dict(gen_fakes.scene(req, 1), body="**Bold** <script>x</script> Tom & Jerry {evil} wait here for Alex tonight, in the dark.")
    llm = gen_fakes.FakeLLM(req, [frame, scene1])
    with tempfile.TemporaryDirectory() as tmp:
        folder = run(g.generate_pack(llm, req, Path(tmp)))
        body = Pack.load(folder).locations[0].body
        assert "<" not in body and "{" not in body and "*" not in body
        assert "&amp;" in body                                          # the text is sent as Telegram HTML


def test_chat_json_http_layer():
    """The real LLM.chat_json against a tiny fake OpenAI-compatible API: posts /chat/completions with response_format."""
    seen = []

    async def handler(request):
        payload = await request.json()
        seen.append(payload)
        return web.json_response({"choices": [{"message": {"content": '{"ok": true}'}}]})

    async def go():
        app = web.Application()
        app.router.add_post("/v1/chat/completions", handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        try:
            llm = LLM(Pack.load(ROOT / "packs/template"), f"http://127.0.0.1:{port}/v1", "fake-model", "sk-test")
            schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
            return await llm.chat_json("sys", [{"role": "user", "content": "hi"}], schema)
        finally:
            await runner.cleanup()

    assert run(go()) == '{"ok": true}'
    response_format = seen[0]["response_format"]
    assert response_format["type"] == "json_schema"
    assert response_format["json_schema"]["strict"] is True
    assert response_format["json_schema"]["schema"]["required"] == ["ok"]
    assert response_format["json_schema"]["schema"]["additionalProperties"] is False
    assert seen[0]["messages"][0]["content"] == "sys"
    assert seen[0]["model"] == "fake-model"


def test_input_normalisation_is_shared_by_bot_and_cli():
    assert g.normalize_topic("  A   haunted\nlighthouse ") == "A haunted lighthouse"
    assert g.normalize_topic("/start") is None and g.normalize_topic("ab") is None and g.normalize_topic("x" * 201) is None
    assert g.normalize_hero("Alex") == "Alex" and g.normalize_hero("Анна-Мария") == "Анна-Мария"
    assert g.normalize_hero("A<b>") is None and g.normalize_hero("{x}") is None and g.normalize_hero("A") is None


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
