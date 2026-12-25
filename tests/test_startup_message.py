"""The start-up message keeps trying until it gets through.

It is how you find out the rig rebooted, and right after a boot is exactly
when the network may not be up yet. It used to be a single attempt.
"""

from __future__ import annotations

import pytest
from telegram.error import NetworkError

from rigmon.bot import app, guards

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _no_sleeping(monkeypatch):
    async def instant(_seconds):
        return None

    monkeypatch.setattr(guards.asyncio, "sleep", instant)


class Bot:
    def __init__(self, failures: int):
        self.failures = failures
        self.sent: list[str] = []

    async def send_message(self, chat_id, text, **kwargs):
        if self.failures > 0:
            self.failures -= 1
            raise NetworkError("getaddrinfo failed")
        self.sent.append(text)
        return type("Sent", (), {"message_id": 1})()


class JobQueue:
    def __init__(self):
        self.scheduled: list[tuple[float, dict]] = []

    def run_once(self, callback, when, data=None, name=None, job_kwargs=None):
        self.scheduled.append((when, data))
        self.job_kwargs = job_kwargs


class Context:
    def __init__(self, bot, attempt=1):
        self.bot = bot
        self.job_queue = JobQueue()
        self.job = type(
            "Job", (), {"data": {"chat_id": 1, "text": "RigMon up", "attempt": attempt}}
        )()


async def test_delivered_first_time_schedules_nothing():
    context = Context(Bot(failures=0))
    await app.announce(context)
    assert context.bot.sent == ["RigMon up"]
    assert context.job_queue.scheduled == []


async def test_a_failure_schedules_a_retry():
    # send_and_get retries once itself, so two failures exhaust one attempt.
    context = Context(Bot(failures=2))
    await app.announce(context)
    assert context.bot.sent == []
    assert len(context.job_queue.scheduled) == 1
    when, data = context.job_queue.scheduled[0]
    assert when == app.STARTUP_RETRY_SECS
    assert data["attempt"] == 2


async def test_it_eventually_gets_through():
    bot = Bot(failures=6)
    context = Context(bot)
    for _ in range(app.STARTUP_MAX_ATTEMPTS):
        await app.announce(context)
        if bot.sent:
            break
        _, data = context.job_queue.scheduled[-1]
        context.job.data = data
    assert bot.sent == ["RigMon up"]


async def test_it_gives_up_after_the_limit():
    context = Context(Bot(failures=1000), attempt=app.STARTUP_MAX_ATTEMPTS)
    await app.announce(context)
    assert context.job_queue.scheduled == []
