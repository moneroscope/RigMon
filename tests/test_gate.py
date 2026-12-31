"""Who gets past the gate, and who is worth a warning."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from telegram.ext import ApplicationHandlerStop

from rigmon.bot import guards

OPERATOR, BOT, STRANGER = 1, 2, 3


async def _press(user_id):
    update = SimpleNamespace(effective_user=SimpleNamespace(id=user_id, username="x"))
    await guards.make_gate(OPERATOR)(update, SimpleNamespace(bot=SimpleNamespace(id=BOT)))


async def test_only_the_operator_gets_through():
    await _press(OPERATOR)


@pytest.mark.parametrize(("user_id", "warnings"), [(BOT, 0), (STRANGER, 1)])
async def test_others_are_stopped_and_only_strangers_are_logged(user_id, warnings, caplog):
    with caplog.at_level(logging.WARNING), pytest.raises(ApplicationHandlerStop):
        await _press(user_id)
    assert len(caplog.records) == warnings
