"""aiogram FSM states for player and pack-creation flows."""
from __future__ import annotations

from aiogram.fsm.state import State, StatesGroup


class Q(StatesGroup):
    """Player quest states."""

    playing = State()
    free = State()
    lang = State()
    name = State()


class Create(StatesGroup):
    """States of the /create dialog."""

    lang = State()
    topic = State()
    tone = State()
    count = State()
    hero = State()
    confirm = State()
    working = State()
