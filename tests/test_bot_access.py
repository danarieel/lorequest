"""Tests for Telegram update access middleware."""
from __future__ import annotations

import asyncio
import unittest
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from lorequest.bot.access import AccessMiddleware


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
