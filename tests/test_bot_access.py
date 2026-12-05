"""Tests for Telegram update access middleware."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

# Imports from the source tree are intentionally resolved after adding src to sys.path.
import asyncio
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from lorequest.bot.access import AccessMiddleware  # noqa: E402


class FakeApp:
    def __init__(self, allowed: bool = True) -> None:
        self.allowed = allowed
        self._active_user: ContextVar[int | None] = ContextVar(
            "test_active_user",
            default=None,
        )

    def is_allowed(self, uid: int | None) -> bool:
        return self.allowed and uid is not None


def make_event(
    *,
    uid: int = 123,
    chat_type: str = "private",
    text: str | None = "hello",
    age_seconds: int = 0,
) -> SimpleNamespace:
    return SimpleNamespace(
        from_user=SimpleNamespace(id=uid),
        chat=SimpleNamespace(type=chat_type),
        text=text,
        date=datetime.now(timezone.utc) - timedelta(seconds=age_seconds),
    )


class AccessMiddlewareTests(unittest.IsolatedAsyncioTestCase):
    async def test_sets_user_context_only_during_handler(self) -> None:
        app = FakeApp()
        middleware = AccessMiddleware(app)

        async def handler(event, data):
            return app._active_user.get()

        result = await middleware(handler, make_event(), {})

        self.assertEqual(result, 123)
        self.assertIsNone(app._active_user.get())

    async def test_resets_user_context_when_handler_raises(self) -> None:
        app = FakeApp()
        middleware = AccessMiddleware(app)

        async def handler(event, data):
            self.assertEqual(app._active_user.get(), 123)
            raise RuntimeError("synthetic failure")

        with self.assertRaisesRegex(RuntimeError, "synthetic failure"):
            await middleware(handler, make_event(), {})
        self.assertIsNone(app._active_user.get())

    async def test_rejects_unauthorized_user_without_calling_handler(self) -> None:
        app = FakeApp(allowed=False)
        middleware = AccessMiddleware(app)
        called = False

        async def handler(event, data):
            nonlocal called
            called = True

        result = await middleware(handler, make_event(), {})

        self.assertIsNone(result)
        self.assertFalse(called)

    async def test_rejects_group_chat(self) -> None:
        app = FakeApp()
        middleware = AccessMiddleware(app)
        called = False

        async def handler(event, data):
            nonlocal called
            called = True

        result = await middleware(handler, make_event(chat_type="supergroup"), {})

        self.assertIsNone(result)
        self.assertFalse(called)

    async def test_rejects_stale_start_command(self) -> None:
        app = FakeApp()
        middleware = AccessMiddleware(app)
        called = False

        async def handler(event, data):
            nonlocal called
            called = True

        result = await middleware(
            handler,
            make_event(text="/start", age_seconds=901),
            {},
        )

        self.assertIsNone(result)
        self.assertFalse(called)


    async def test_updates_for_same_user_are_serialized(self) -> None:
        app = FakeApp()
        middleware = AccessMiddleware(app)
        first_started = asyncio.Event()
        second_started = asyncio.Event()
        release_first = asyncio.Event()

        async def first_handler(event, data):
            first_started.set()
            await release_first.wait()

        async def second_handler(event, data):
            second_started.set()

        first = asyncio.create_task(middleware(first_handler, make_event(uid=123), {}))
        await first_started.wait()
        second = asyncio.create_task(middleware(second_handler, make_event(uid=123), {}))
        await asyncio.sleep(0)

        self.assertFalse(second_started.is_set())
        release_first.set()
        await asyncio.gather(first, second)
        self.assertTrue(second_started.is_set())


    async def test_cancel_command_bypasses_active_user_lock(self) -> None:
        app = FakeApp()
        middleware = AccessMiddleware(app)
        first_started = asyncio.Event()
        cancel_started = asyncio.Event()
        release_first = asyncio.Event()

        async def first_handler(event, data):
            first_started.set()
            await release_first.wait()

        async def cancel_handler(event, data):
            cancel_started.set()

        first = asyncio.create_task(middleware(first_handler, make_event(uid=123), {}))
        await first_started.wait()
        cancel = asyncio.create_task(
            middleware(cancel_handler, make_event(uid=123, text="/cancel"), {})
        )
        await asyncio.wait_for(cancel_started.wait(), timeout=1)
        await cancel
        release_first.set()
        await first

    async def test_different_users_can_process_updates_concurrently(self) -> None:
        app = FakeApp()
        middleware = AccessMiddleware(app)
        both_entered = asyncio.Event()
        entered = 0

        async def handler(event, data):
            nonlocal entered
            entered += 1
            if entered == 2:
                both_entered.set()
            await both_entered.wait()

        tasks = [
            asyncio.create_task(middleware(handler, make_event(uid=123), {})),
            asyncio.create_task(middleware(handler, make_event(uid=456), {})),
        ]
        await asyncio.wait_for(both_entered.wait(), timeout=1)
        await asyncio.gather(*tasks)
        self.assertEqual(entered, 2)

    async def test_accepts_recent_start_command(self) -> None:
        app = FakeApp()
        middleware = AccessMiddleware(app)

        async def handler(event, data):
            return "accepted"

        result = await middleware(
            handler,
            make_event(text="/start", age_seconds=10),
            {},
        )

        self.assertEqual(result, "accepted")


if __name__ == "__main__":
    unittest.main()
