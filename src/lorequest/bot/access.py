"""Telegram update access control middleware."""
from __future__ import annotations

import asyncio
import logging
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Protocol
from weakref import WeakValueDictionary

from aiogram import BaseMiddleware

log = logging.getLogger("lorequest.access")


class AccessApp(Protocol):
    """Minimal application interface required by the access middleware."""

    _active_user: ContextVar[int | None]

    def is_allowed(self, uid: int | None) -> bool:
        """Return whether a Telegram user may access the bot."""


class AccessMiddleware(BaseMiddleware):
    """Reject unauthorized, stale, and non-private Telegram updates."""

    def __init__(self, app: AccessApp) -> None:
        self.app = app
        self._locks: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()

    async def __call__(self, handler, event, data):
        user = getattr(event, "from_user", None)
        uid = user.id if user is not None else None
        chat = getattr(event, "chat", None)
        if chat is None:
            chat = getattr(getattr(event, "message", None), "chat", None)
        if chat is not None and chat.type != "private":
            log.info("Ignoring updates outside private chats")
            return None
        if not self.app.is_allowed(uid):
            log.info("Ignoring message from an unauthorized user")
            return None

        text = getattr(event, "text", None)
        date = getattr(event, "date", None)
        if text and text.startswith("/start") and date:
            age = (datetime.now(timezone.utc) - date).total_seconds()
            if age > 900:
                log.info("Ignoring stale /start (%.0f s)", age)
                return None

        command = text.strip().split(maxsplit=1)[0].split("@", 1)[0].lower() if text else ""
        if command == "/cancel":
            token = self.app._active_user.set(uid)
            try:
                return await handler(event, data)
            finally:
                self.app._active_user.reset(token)

        lock = self._locks.get(uid)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[uid] = lock

        async with lock:
            token = self.app._active_user.set(uid)
            try:
                return await handler(event, data)
            finally:
                self.app._active_user.reset(token)
