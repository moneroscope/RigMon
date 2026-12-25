"""Start-up waits for the network instead of exiting.

Real failure: started at boot or during an outage, the first call to Telegram
failed with "getaddrinfo failed", the bot exited with code 1 and sat at
"Press any key", so nothing restarted it.
"""

from __future__ import annotations

import inspect
import logging
import socket

from rigmon.bot import app


def _resolver(failures: int):
    calls = {"count": 0}

    def resolve(host, port):
        calls["count"] += 1
        if calls["count"] <= failures:
            raise socket.gaierror(11001, "getaddrinfo failed")
        return [("ok",)]

    return resolve, calls


def test_returns_at_once_when_the_network_is_up():
    resolve, calls = _resolver(0)
    sleeps: list[float] = []
    assert app.wait_for_network(resolve=resolve, sleep=sleeps.append) == 0
    assert calls["count"] == 1
    assert sleeps == []


def test_waits_until_dns_answers():
    resolve, calls = _resolver(3)
    sleeps: list[float] = []
    assert app.wait_for_network(resolve=resolve, sleep=sleeps.append) == 3
    assert calls["count"] == 4
    assert len(sleeps) == 3


def test_backs_off_to_once_a_minute():
    resolve, _ = _resolver(8)
    sleeps: list[float] = []
    app.wait_for_network(resolve=resolve, sleep=sleeps.append)
    assert sleeps[0] == app.NETWORK_WAIT_FIRST_SECS
    assert sleeps == sorted(sleeps)
    assert max(sleeps) == app.NETWORK_WAIT_MAX_SECS


def test_says_what_it_is_waiting_for_without_flooding(caplog):
    resolve, _ = _resolver(25)
    with caplog.at_level(logging.INFO, logger="rigmon.bot.app"):
        app.wait_for_network(resolve=resolve, sleep=lambda _s: None)
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    # The first failure, then every tenth: 1, 10, 20.
    assert len(warnings) == 3
    assert "api.telegram.org" in warnings[0].getMessage()
    assert any("Network is up" in r.getMessage() for r in caplog.records)


def test_polling_retries_start_up_instead_of_exiting():
    """bootstrap_retries=-1 keeps retrying a briefly unreachable Telegram."""
    source = inspect.getsource(app.run)
    assert "wait_for_network()" in source
    assert "bootstrap_retries=-1" in source
