"""The shared short-term HTTP cache.

/live, the alarm job, the watcher and commands used to fetch the same proxy
summary, pool stats and price independently. These pin the sharing — and the
two things it must never do: serve a stale success after a failure, or mix up
answers for different addresses or tokens.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest

from rigmon.infra import http

pytestmark = pytest.mark.asyncio

URL = "http://127.0.0.1:15666/2/summary"


def _install(monkeypatch, responder):
    calls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        await asyncio.sleep(0.01)
        return responder(request, len(calls))

    monkeypatch.setattr(
        http, "_client", httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    return calls


async def test_a_fresh_answer_is_reused(monkeypatch):
    calls = _install(monkeypatch, lambda r, n: httpx.Response(200, json={"n": n}))
    first = await http.get_json_cached(URL, ttl=60)
    second = await http.get_json_cached(URL, ttl=60)
    assert first == second == {"n": 1}
    assert len(calls) == 1


async def test_an_expired_answer_is_fetched_again(monkeypatch):
    calls = _install(monkeypatch, lambda r, n: httpx.Response(200, json={"n": n}))
    await http.get_json_cached(URL, ttl=60)
    # Age the entry past its TTL.
    key = next(iter(http._cache))
    expires, payload = http._cache[key]
    http._cache[key] = (expires - 3600, payload)
    assert await http.get_json_cached(URL, ttl=60) == {"n": 2}
    assert len(calls) == 2


async def test_simultaneous_requests_share_one_round_trip(monkeypatch):
    calls = _install(monkeypatch, lambda r, n: httpx.Response(200, json={"n": n}))
    results = await asyncio.gather(*(http.get_json_cached(URL, ttl=60) for _ in range(5)))
    assert all(result == {"n": 1} for result in results)
    assert len(calls) == 1


async def test_failures_are_never_cached(monkeypatch):
    """The proxy alarm must see 'down' the moment it is down, and 'up' the
    moment it is back."""
    state = {"up": False}

    def responder(request, n):
        return httpx.Response(200, json={"n": n}) if state["up"] else httpx.Response(500)

    calls = _install(monkeypatch, responder)
    assert await http.get_json_cached(URL, ttl=60) is None
    assert await http.get_json_cached(URL, ttl=60) is None
    state["up"] = True
    assert await http.get_json_cached(URL, ttl=60) == {"n": 3}
    assert len(calls) == 3


async def test_different_tokens_are_cached_separately(monkeypatch):
    calls = _install(
        monkeypatch,
        lambda r, n: httpx.Response(200, json={"auth": r.headers.get("authorization")}),
    )
    a = await http.get_json_cached(URL, ttl=60, token="one")
    b = await http.get_json_cached(URL, ttl=60, token="two")
    assert a == {"auth": "Bearer one"}
    assert b == {"auth": "Bearer two"}
    assert len(calls) == 2


async def test_different_addresses_are_cached_separately(monkeypatch):
    calls = _install(monkeypatch, lambda r, n: httpx.Response(200, json={"path": r.url.path}))
    assert await http.get_json_cached(URL, ttl=60) == {"path": "/2/summary"}
    assert await http.get_json_cached("http://127.0.0.1:15666/1/workers", ttl=60) == {
        "path": "/1/workers"
    }
    assert len(calls) == 2


async def test_a_zero_ttl_bypasses_the_cache(monkeypatch):
    calls = _install(monkeypatch, lambda r, n: httpx.Response(200, json={"n": n}))
    await http.get_json_cached(URL, ttl=0)
    await http.get_json_cached(URL, ttl=0)
    assert len(calls) == 2
    assert http._cache == {}


async def test_proxy_calls_share_the_cache(monkeypatch):
    """/live and the alarm job asking for the summary together: one request."""
    from tests.test_proxy_api import make_settings

    from rigmon.services import proxy_api

    calls = _install(
        monkeypatch,
        lambda r, n: httpx.Response(200, json={"hashrate": {"total": [1, 2, 3, 4, 5]}}),
    )
    state = proxy_api.RigState(settings=make_settings())
    await asyncio.gather(proxy_api.fetch_summary(state), proxy_api.fetch_summary(state))
    await proxy_api.fetch_summary(state)
    assert len(calls) == 1
