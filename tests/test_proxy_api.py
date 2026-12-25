"""API client tests using a mocked httpx transport.

The critical assertion is the None-versus-empty-list distinction. Treating an
unreachable API as "no miners are running" is what made the old watcher fire
spurious DOWN alerts during a network blip.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from rigmon import constants
from rigmon.infra import http
from rigmon.services import proxy_api
from rigmon.settings import Settings

pytestmark = pytest.mark.asyncio


def make_settings(**overrides) -> Settings:
    base = dict(
        environment="DEV",
        home=Path("/tmp"),
        telegram_token="1:token",
        telegram_id=42,
        wallet="4WALLET",
        node_url="http://rig.example",
        node_port=18089,
        api_port=15666,
        bearer_token="bearer",
        sensor_library_folder=Path("/tmp/sensors"),
        cpu_sensor_names=(),
        vrm_sensor_names=(),
        moneroocean_miners=(),
        require_checksum=True,
        software={},
    )
    base.update(overrides)
    return Settings(**base)


def install_transport(monkeypatch, handler):
    """Replace the shared client with one backed by a mock transport."""
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(http, "_client", client)
    return client


WORKERS_BODY = {
    "workers": [["rig-a", "1.2.3.4", 1, 10, 0, 0, 0, 0, 1.0, 1.0, 1.0, 1.0, 1.0]]
}
MINERS_BODY = {
    "format": ["_id", "ip", "user", "_password", "rig_id", "_state", "agent"],
    "miners": [[1, "1.2.3.4", "wallet.a", "x", "rig-a", "active", "XMRig/6"]],
}


async def test_fetch_workers_returns_none_on_transport_failure(monkeypatch):
    def handler(request):
        raise httpx.ConnectError("unreachable", request=request)

    install_transport(monkeypatch, handler)
    state = proxy_api.RigState(settings=make_settings())
    assert await proxy_api.fetch_workers(state) is None


async def test_fetch_workers_returns_empty_list_when_nobody_is_mining(monkeypatch):
    install_transport(monkeypatch, lambda request: httpx.Response(200, json={"workers": []}))
    state = proxy_api.RigState(settings=make_settings())
    assert await proxy_api.fetch_workers(state) == []


async def test_fetch_miners_returns_none_when_the_workers_call_fails(monkeypatch):
    """The old code checked the wrong variable and passed False downstream."""

    def handler(request):
        if constants.WORKERS_ENDPOINT in request.url.path:
            return httpx.Response(500)
        return httpx.Response(200, json=MINERS_BODY)

    install_transport(monkeypatch, handler)
    state = proxy_api.RigState(settings=make_settings())
    assert await proxy_api.fetch_miners(state) is None


async def test_fetch_miners_joins_workers(monkeypatch):
    def handler(request):
        body = WORKERS_BODY if constants.WORKERS_ENDPOINT in request.url.path else MINERS_BODY
        return httpx.Response(200, json=body)

    install_transport(monkeypatch, handler)
    state = proxy_api.RigState(settings=make_settings())
    miners = await proxy_api.fetch_miners(state)
    assert miners is not None
    assert miners[0].display_name == "rig-a"
    assert miners[0].stats.accepted == 10


async def test_bearer_token_is_sent(monkeypatch):
    seen: dict[str, str] = {}

    def handler(request):
        seen["auth"] = request.headers.get("authorization", "")
        return httpx.Response(200, json={"workers": []})

    install_transport(monkeypatch, handler)
    state = proxy_api.RigState(settings=make_settings())
    await proxy_api.fetch_workers(state)
    assert seen["auth"] == "Bearer bearer"


async def test_state_selects_loopback_when_the_api_is_closed():
    state = proxy_api.RigState(settings=make_settings(), api_closed=True)
    assert state.proxy_url("/2/summary") == "http://127.0.0.1:15666/2/summary"
    state.api_closed = False
    assert state.proxy_url("/2/summary") == "http://rig.example:15666/2/summary"


async def test_detect_api_closed_reads_the_bind_address(monkeypatch):
    install_transport(
        monkeypatch,
        lambda request: httpx.Response(200, json={"http": {"host": "127.0.0.1"}}),
    )
    state = proxy_api.RigState(settings=make_settings())
    assert await proxy_api.detect_api_closed(state) is True


async def test_detect_api_closed_returns_none_when_unreachable(monkeypatch):
    def handler(request):
        raise httpx.ConnectError("nope", request=request)

    install_transport(monkeypatch, handler)
    state = proxy_api.RigState(settings=make_settings())
    assert await proxy_api.detect_api_closed(state) is None


async def test_set_api_host_does_not_crash_when_the_get_fails(monkeypatch):
    """The old version ran '"http" in False' and raised TypeError."""

    def handler(request):
        return httpx.Response(500)

    install_transport(monkeypatch, handler)
    state = proxy_api.RigState(settings=make_settings())
    assert await proxy_api.set_api_host(state, close=True) is False


async def test_set_api_host_updates_cached_state(monkeypatch):
    sent: list[dict] = []

    def handler(request):
        if request.method == "PUT":
            import json

            sent.append(json.loads(request.content))
            return httpx.Response(200)
        return httpx.Response(200, json={"http": {"host": "0.0.0.0"}})

    install_transport(monkeypatch, handler)
    state = proxy_api.RigState(settings=make_settings(), api_closed=False)
    assert await proxy_api.set_api_host(state, close=True) is True
    assert sent[0]["http"]["host"] == "127.0.0.1"
    assert state.api_closed is True


async def test_get_json_returns_none_for_a_non_json_body(monkeypatch):
    install_transport(monkeypatch, lambda request: httpx.Response(200, text="<html>"))
    assert await http.get_json("http://x/") is None


async def test_get_json_preserves_a_legitimately_empty_object(monkeypatch):
    """The old 'response.json() or response.text' degraded {} to a string."""
    install_transport(monkeypatch, lambda request: httpx.Response(200, json={}))
    assert await http.get_json("http://x/") == {}
