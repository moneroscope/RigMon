"""Repeated request failures are logged once, not on every attempt.

Real issue: while the proxy was down, /live, the alarm job and the watcher
logged every failed request — about 5,000 ERROR lines a day — pushing useful
history out of the rotating log and burying everything in /log.
"""

from __future__ import annotations

import logging

import httpx
import pytest

from rigmon.infra import http

pytestmark = pytest.mark.asyncio

URL = "http://127.0.0.1:15666/2/summary"


def _install(monkeypatch, state: dict):
    def handler(request: httpx.Request) -> httpx.Response:
        if state["up"]:
            return httpx.Response(200, json={"ok": True})
        raise httpx.ConnectError("refused", request=request)

    monkeypatch.setattr(
        http, "_client", httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )


def _errors(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]


async def test_only_the_first_failure_is_an_error(monkeypatch, caplog):
    state = {"up": False}
    _install(monkeypatch, state)
    with caplog.at_level(logging.DEBUG, logger="rigmon.infra.http"):
        for _ in range(10):
            assert await http.get_json(URL) is None
    assert len(_errors(caplog)) == 1
    assert http.failure_count(URL) == 10


async def test_a_long_outage_is_still_mentioned_periodically(monkeypatch, caplog):
    state = {"up": False}
    _install(monkeypatch, state)
    with caplog.at_level(logging.ERROR, logger="rigmon.infra.http"):
        for _ in range(http.FAILURE_LOG_EVERY * 2):
            await http.get_json(URL)
    errors = _errors(caplog)
    assert len(errors) == 3  # first, 30th, 60th
    assert "repeats are not logged" in errors[-1]


async def test_recovery_is_logged_and_resets_the_count(monkeypatch, caplog):
    state = {"up": False}
    _install(monkeypatch, state)
    with caplog.at_level(logging.INFO, logger="rigmon.infra.http"):
        for _ in range(5):
            await http.get_json(URL)
        state["up"] = True
        assert await http.get_json(URL) == {"ok": True}
    assert http.failure_count(URL) == 0
    assert any("answering again after 5" in r.getMessage() for r in caplog.records)


async def test_addresses_are_counted_separately(monkeypatch):
    state = {"up": False}
    _install(monkeypatch, state)
    await http.get_json(URL)
    await http.get_json("http://127.0.0.1:18089/get_info")
    assert http.failure_count(URL) == 1
    assert http.failure_count("http://127.0.0.1:18089/get_info") == 1


async def test_a_query_string_does_not_split_the_count(monkeypatch):
    state = {"up": False}
    _install(monkeypatch, state)
    await http.get_json(URL + "?a=1")
    await http.get_json(URL + "?a=2")
    assert http.failure_count(URL) == 2
