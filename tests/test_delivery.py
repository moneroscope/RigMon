"""Message delivery retry tests.

Dropping a temperature alarm because Telegram happened to rate-limit us is the
failure mode this exists to prevent. Equally, retrying a malformed message or a
blocked chat just burns the budget.
"""

from __future__ import annotations

import pytest
from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter, TimedOut

from rigmon.bot import guards

pytestmark = pytest.mark.asyncio


class FakeBot:
    """Records calls and raises a scripted sequence of errors."""

    def __init__(self, errors=()):
        self.errors = list(errors)
        self.attempts = 0
        self.sent: list[str] = []

    async def send_message(self, chat_id, text, **kwargs):
        self.attempts += 1
        if self.errors:
            raise self.errors.pop(0)
        self.sent.append(text)


@pytest.fixture(autouse=True)
def _no_real_sleeping(monkeypatch):
    """Keep the retry delays out of the test runtime."""
    async def instant(_seconds):
        return None

    monkeypatch.setattr(guards.asyncio, "sleep", instant)


async def test_reply_stops_at_the_first_failed_part():
    """A multi-part reply with a missing middle is worse than a short one."""

    class FailSecond:
        def __init__(self):
            self.sent: list[str] = []
            self.markups: list[object] = []

        async def send_message(self, chat_id, text, **kwargs):
            if len(self.sent) == 1:
                raise BadRequest("Can't parse entities")
            self.sent.append(text)
            self.markups.append(kwargs.get("reply_markup"))

    class Context:
        bot = FailSecond()

    class Update:
        effective_chat = type("C", (), {"id": 1})()

    await guards.reply(
        Update(), Context(), ["part one", "part two", "part three"], reply_markup="KB"
    )
    assert Context.bot.sent == ["part one"]
    # The keyboard belongs to the last part, which was never sent.
    assert Context.bot.markups == [None]


async def test_delivers_on_the_first_try():
    bot = FakeBot()
    assert await guards._deliver(bot, 1, "hello", "test") is True
    assert bot.attempts == 1
    assert bot.sent == ["hello"]


async def test_retries_after_a_rate_limit_and_succeeds():
    bot = FakeBot(errors=[RetryAfter(3)])
    assert await guards._deliver(bot, 1, "alarm", "test") is True
    assert bot.attempts == 2


async def test_gives_up_after_repeated_rate_limits():
    bot = FakeBot(errors=[RetryAfter(1), RetryAfter(1), RetryAfter(1)])
    assert await guards._deliver(bot, 1, "alarm", "test") is False
    assert bot.attempts == guards.MAX_SEND_ATTEMPTS


async def test_retries_a_network_blip():
    bot = FakeBot(errors=[NetworkError("connection reset")])
    assert await guards._deliver(bot, 1, "alarm", "test") is True
    assert bot.attempts == 2


async def test_retries_a_timeout():
    bot = FakeBot(errors=[TimedOut()])
    assert await guards._deliver(bot, 1, "alarm", "test") is True


async def test_recovers_from_a_mixed_failure_sequence():
    bot = FakeBot(errors=[RetryAfter(1), TimedOut()])
    assert await guards._deliver(bot, 1, "alarm", "test") is True
    assert bot.attempts == 3


async def test_does_not_retry_a_malformed_message():
    """A bad parse will not improve on the second attempt."""
    bot = FakeBot(errors=[BadRequest("can't parse entities")])
    assert await guards._deliver(bot, 1, "<b broken", "test") is False
    assert bot.attempts == 1


async def test_does_not_retry_a_blocked_chat():
    bot = FakeBot(errors=[Forbidden("bot was blocked by the user")])
    assert await guards._deliver(bot, 1, "hello", "test") is False
    assert bot.attempts == 1


async def test_honours_the_retry_after_value_up_to_the_cap(monkeypatch):
    waits: list[float] = []

    async def record(seconds):
        waits.append(seconds)

    monkeypatch.setattr(guards.asyncio, "sleep", record)
    bot = FakeBot(errors=[RetryAfter(5)])
    await guards._deliver(bot, 1, "alarm", "test")
    assert waits == [5.5]


async def test_caps_an_absurd_retry_after(monkeypatch):
    """Beyond the cap the alarm is stale anyway."""
    waits: list[float] = []

    async def record(seconds):
        waits.append(seconds)

    monkeypatch.setattr(guards.asyncio, "sleep", record)
    bot = FakeBot(errors=[RetryAfter(9999)])
    await guards._deliver(bot, 1, "alarm", "test")
    assert waits == [guards.MAX_RETRY_AFTER_SECS]


async def test_retry_after_accepts_a_timedelta(monkeypatch):
    """PTB is migrating retry_after from a number to a timedelta."""
    from datetime import timedelta

    waits: list[float] = []

    async def record(seconds):
        waits.append(seconds)

    monkeypatch.setattr(guards.asyncio, "sleep", record)

    class FutureRetryAfter(RetryAfter):
        def __init__(self):
            super().__init__(4)

        @property
        def retry_after(self):
            return timedelta(seconds=4)

    bot = FakeBot(errors=[FutureRetryAfter()])
    assert await guards._deliver(bot, 1, "alarm", "test") is True
    assert waits == [4.5]


# --- Error handler noise control --------------------------------------------
# Polling errors reach the error handler on every retry. A traceback per
# occurrence buries the log during an outage that PTB resolves by itself.

class FakeErrorContext:
    def __init__(self, error):
        self.error = error
        self.bot = FakeBot()


@pytest.fixture(autouse=True)
def _reset_counters():
    guards._network_count = 0
    guards._conflict_count = 0
    yield
    guards._network_count = 0
    guards._conflict_count = 0


async def test_dns_failure_is_named_as_dns(caplog):
    error = NetworkError("httpx.ConnectError: [Errno 11001] getaddrinfo failed")
    with caplog.at_level("ERROR"):
        await guards.on_error(None, FakeErrorContext(error))
    assert "resolve api.telegram.org" in caplog.text
    assert "DNS" in caplog.text


async def test_dns_failure_mentions_the_vpn(caplog):
    """The rig reaches the internet through a tunnel; that is the usual cause."""
    error = NetworkError("getaddrinfo failed")
    with caplog.at_level("ERROR"):
        await guards.on_error(None, FakeErrorContext(error))
    assert "VPN" in caplog.text


async def test_repeated_network_errors_are_throttled(caplog):
    error = NetworkError("getaddrinfo failed")
    with caplog.at_level("ERROR"):
        for _ in range(10):
            await guards.on_error(None, FakeErrorContext(error))
    assert caplog.text.count("resolve api.telegram.org") == 1


async def test_no_traceback_is_logged_for_a_network_error(caplog):
    with caplog.at_level("ERROR"):
        await guards.on_error(None, FakeErrorContext(NetworkError("boom")))
    assert "Traceback" not in caplog.text


async def test_recovery_is_reported(caplog):
    await guards.on_error(None, FakeErrorContext(NetworkError("getaddrinfo failed")))
    with caplog.at_level("INFO"):
        await guards.on_error(None, FakeErrorContext(ValueError("something else")))
    assert "reachable again" in caplog.text


async def test_a_real_bug_still_gets_a_traceback(caplog):
    """Throttling must not hide genuine exceptions."""
    with caplog.at_level("ERROR"):
        await guards.on_error(None, FakeErrorContext(ValueError("a real bug")))
    assert "Unhandled exception" in caplog.text


async def test_bad_request_is_not_treated_as_a_network_error():
    """BadRequest subclasses NetworkError in PTB but is a real fault."""
    from telegram.error import BadRequest

    assert issubclass(BadRequest, NetworkError)
    context = FakeErrorContext(BadRequest("bad"))
    await guards.on_error(None, context)
    assert guards._network_count == 0
