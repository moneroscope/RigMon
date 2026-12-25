"""Client for the xmrig-proxy and monerod HTTP APIs.

Replaces ``crud_api.py``. Three changes beyond the async rewrite:

* ``api_endpoint_url`` was a module global declared inside ``main()`` and
  mutated from handlers. It lives in :class:`RigState` now, which the
  application stores in ``bot_data``.
* ``update_api_host_ip_address`` crashed with a TypeError when the preceding
  GET failed, because it ran ``"http" in False``. The result is checked.
* Every request has a timeout.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from rigmon import constants
from rigmon.domain import models
from rigmon.infra import http
from rigmon.settings import Settings

logger = logging.getLogger(__name__)


@dataclass
class RigState:
    """Mutable runtime state, held in ``application.bot_data``.

    ``api_closed`` tracks whether xmrig-proxy is bound to 127.0.0.1. It is
    resolved once at startup and updated whenever the operator toggles it.
    """

    settings: Settings
    api_closed: bool = True

    @property
    def base_url(self) -> str:
        return self.settings.api_base(closed=self.api_closed)

    def proxy_url(self, endpoint: str) -> str:
        return f"{self.base_url}:{self.settings.api_port}{endpoint}"

    def node_url(self, endpoint: str) -> str:
        return f"{self.base_url}:{self.settings.node_port}{endpoint}"


# How long a proxy or node answer is reused. Short enough that a Refresh shows
# fresh numbers within seconds; long enough that /live, the alarm job and the
# watcher landing together cost one request instead of three.
PROXY_CACHE_SECS = 10


async def _proxy_get(state: RigState, endpoint: str) -> Any | None:
    return await http.get_json_cached(
        state.proxy_url(endpoint),
        token=state.settings.bearer_token,
        ttl=PROXY_CACHE_SECS,
    )


async def fetch_node_info(state: RigState) -> models.NodeInfo | None:
    """GET monerod /get_info."""
    payload = await http.get_json_cached(
        state.node_url(constants.INFO_ENDPOINT),
        token=state.settings.bearer_token,
        ttl=PROXY_CACHE_SECS,
    )
    return models.parse_node_info(payload)


async def fetch_workers(state: RigState) -> list[models.WorkerStats] | None:
    """GET /1/workers. Returns None on transport failure, [] on an empty list.

    The distinction matters to the watcher: 'API unreachable' must not be
    treated as 'every miner stopped'.
    """
    payload = await _proxy_get(state, constants.WORKERS_ENDPOINT)
    if payload is None:
        return None
    return models.parse_workers(payload)


async def fetch_miners(state: RigState) -> list[models.Miner] | None:
    """GET /1/miners joined with /1/workers. Returns None on transport failure."""
    miners_payload = await _proxy_get(state, constants.MINERS_ENDPOINT)
    if miners_payload is None:
        return None
    workers_payload = await _proxy_get(state, constants.WORKERS_ENDPOINT)
    if workers_payload is None:
        # The old code checked ``miners_data`` here by mistake and passed a
        # False through to the formatter.
        logger.error("Workers endpoint failed; cannot join share counts")
        return None
    workers = models.parse_workers(workers_payload)
    return models.parse_miners(miners_payload, workers)


async def fetch_miners_and_workers(
    state: RigState,
) -> tuple[list[models.Miner] | None, list[models.WorkerStats] | None]:
    """Both views from one pair of requests.

    /miners renders active and offline together; fetching them through the two
    separate helpers would repeat the /1/workers call.
    """
    miners_payload = await _proxy_get(state, constants.MINERS_ENDPOINT)
    workers_payload = await _proxy_get(state, constants.WORKERS_ENDPOINT)
    if workers_payload is None:
        return None, None
    workers = models.parse_workers(workers_payload)
    if miners_payload is None:
        return None, workers
    return models.parse_miners(miners_payload, workers), workers


async def fetch_summary(state: RigState) -> models.RigSummary | None:
    payload = await _proxy_get(state, constants.SUMMARY_ENDPOINT)
    return models.parse_summary(payload)


async def fetch_config(state: RigState, *, base_url: str | None = None) -> dict | None:
    """GET /2/config from a specific base URL, defaulting to the current one."""
    url_base = base_url if base_url is not None else state.base_url
    url = f"{url_base}:{state.settings.api_port}{constants.CONFIG_ENDPOINT}"
    payload = await http.get_json(url, token=state.settings.bearer_token)
    return payload if isinstance(payload, dict) else None


async def detect_api_closed(state: RigState) -> bool | None:
    """Determine whether xmrig-proxy is bound to loopback.

    Loopback is tried first. It answers in both cases — a proxy bound to
    0.0.0.0 still accepts 127.0.0.1 — and it answers instantly, whereas
    probing the public address costs a full timeout whenever the API is
    closed, which is the normal state. That was a 15 second stall on every
    startup.

    Returns None if neither address responds, so the caller can distinguish
    'unknown' from 'open'.
    """
    for base in (state.settings.localhost_url, state.settings.node_url):
        config = await fetch_config(state, base_url=base)
        if config is None:
            continue
        host = (config.get("http") or {}).get("host")
        return host == constants.LOCALHOST_IP
    logger.error("Could not reach the xmrig-proxy config endpoint on either address")
    return None


async def set_api_host(state: RigState, *, close: bool) -> bool:
    """Rebind the xmrig-proxy HTTP API and update the cached state.

    ``close=True`` binds to 127.0.0.1; ``close=False`` binds to 0.0.0.0.
    """
    source_base = state.base_url
    config = await fetch_config(state, base_url=source_base)
    if config is None:
        logger.error("[set_api_host] could not read current config")
        return False

    http_section = config.get("http")
    if not isinstance(http_section, dict) or "host" not in http_section:
        logger.error("[set_api_host] no 'http.host' key in the proxy config")
        return False

    http_section["host"] = constants.LOCALHOST_IP if close else constants.ANY_IP
    url = f"{source_base}:{state.settings.api_port}{constants.CONFIG_ENDPOINT}"
    if not await http.put_json(url, config, token=state.settings.bearer_token):
        return False

    state.api_closed = close
    logger.info("xmrig-proxy API is now %s", "closed" if close else "open")
    return True
