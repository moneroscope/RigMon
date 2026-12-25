"""Shared asynchronous HTTP client.

Every network call in the old code used ``requests`` from inside a coroutine,
which blocked the event loop for the duration. ``httpx`` is already a
python-telegram-bot dependency, so this adds nothing to the install.

One client is reused for the process lifetime, giving connection pooling
instead of a fresh TCP handshake per request.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx

logger = logging.getLogger(__name__)

# Connect fast, allow slower reads: a busy monerod can take a few seconds to
# answer /get_info, but an unreachable host should fail quickly.
DEFAULT_TIMEOUT = httpx.Timeout(15.0, connect=5.0)

_client: httpx.AsyncClient | None = None


def client() -> httpx.AsyncClient:
    """Return the shared client, creating it on first use."""
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(
            timeout=DEFAULT_TIMEOUT,
            limits=httpx.Limits(max_keepalive_connections=5, max_connections=10),
            follow_redirects=True,
            headers={"User-Agent": "RigMon"},
        )
    return _client


async def aclose() -> None:
    """Close the shared client. Wired into the application's post_shutdown."""
    global _client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
    _client = None


def _auth_headers(token: str | None) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"} if token else {}


# --- Repeated-failure throttling ----------------------------------------------
# While the proxy or node is down, /live (three requests a minute), the alarm
# job and the watcher each log every failed request. That was about 5,000
# ERROR lines a day, enough to push useful history out of the rotating log and
# bury everything else in /log. Now: the first failure for an address is
# logged in full, then one line every FAILURE_LOG_EVERY, then one line when it
# answers again.

FAILURE_LOG_EVERY = 30
_failures: dict[str, int] = {}


def _endpoint(url: str) -> str:
    """Scheme, host, port and path; the query string is dropped."""
    return url.split("?", 1)[0]


def _log_failure(url: str, message: str) -> None:
    key = _endpoint(url)
    count = _failures.get(key, 0) + 1
    _failures[key] = count
    if count == 1:
        logger.error("%s", message)
    elif count % FAILURE_LOG_EVERY == 0:
        logger.error("%s (failure %d in a row; repeats are not logged)", message, count)
    else:
        logger.debug("%s (failure %d in a row)", message, count)


def _log_success(url: str) -> None:
    count = _failures.pop(_endpoint(url), 0)
    if count:
        logger.info("%s is answering again after %d failed request(s)", _endpoint(url), count)


def failure_count(url: str) -> int:
    """Consecutive failures for an address. For tests and diagnostics."""
    return _failures.get(_endpoint(url), 0)


async def get_json(
    url: str,
    *,
    token: str | None = None,
    timeout: float | httpx.Timeout | None = None,
) -> Any | None:
    """GET and decode JSON. Returns None on any failure, having logged it.

    Returning None rather than raising keeps handler code linear. Note that a
    valid empty response (``{}`` or ``[]``) is returned as-is; the old code
    used ``response.json() or response.text`` and silently degraded those to
    the raw body string.
    """
    try:
        response = await client().get(
            url,
            headers=_auth_headers(token),
            timeout=timeout if timeout is not None else DEFAULT_TIMEOUT,
        )
        response.raise_for_status()
    except httpx.TimeoutException:
        _log_failure(url, f"GET {url} timed out")
        return None
    except httpx.HTTPStatusError as exc:
        _log_failure(url, f"GET {url} returned {exc.response.status_code}")
        return None
    except httpx.HTTPError as exc:
        _log_failure(url, f"GET {url} failed: {exc}")
        return None

    try:
        payload = response.json()
    except ValueError:
        _log_failure(url, f"GET {url} returned a non-JSON body")
        return None
    _log_success(url)
    return payload


# --- Short-term shared cache ----------------------------------------------------
# /live (every minute), the alarm job (every two), the watcher and commands all
# asked for the same proxy summary, worker list, pool stats and price
# independently. A short cache lets them share one answer, and identical
# requests that arrive together share one round trip.
#
# Only successful answers are cached. A failure is retried on the next call,
# so the proxy-down alarm and the watcher never see a stale "reachable".

_cache: dict[tuple[str, str | None], tuple[float, Any]] = {}
_inflight: dict[tuple[str, str | None], asyncio.Future] = {}


async def get_json_cached(
    url: str,
    *,
    ttl: float,
    token: str | None = None,
    timeout: float | httpx.Timeout | None = None,
) -> Any | None:
    """:func:`get_json`, reusing an answer younger than ``ttl`` seconds.

    Callers must treat the returned payload as read-only: it is shared.
    """
    if ttl <= 0:
        return await get_json(url, token=token, timeout=timeout)

    key = (url, token)
    hit = _cache.get(key)
    if hit is not None and hit[0] > time.monotonic():
        return hit[1]

    pending = _inflight.get(key)
    if pending is not None:
        return await asyncio.shield(pending)

    future: asyncio.Future = asyncio.get_running_loop().create_future()
    _inflight[key] = future
    try:
        payload = await get_json(url, token=token, timeout=timeout)
    except BaseException:
        # Cancelled, typically at shutdown. Release anyone waiting on us.
        if not future.done():
            future.cancel()
        raise
    finally:
        _inflight.pop(key, None)

    if payload is not None:
        _cache[key] = (time.monotonic() + ttl, payload)
    if not future.done():
        future.set_result(payload)
    return payload


def clear_cache() -> None:
    """Forget every cached answer. Used by tests."""
    _cache.clear()
    _inflight.clear()


async def post_text(url: str, text: str, *, timeout: float = 10.0) -> str | None:
    """POST a short plain-text body. Returns None on success, else the reason.

    Logs nothing itself: the caller decides how to describe the address, which
    for a heartbeat URL must never be written out in full.
    """
    try:
        response = await client().post(
            url,
            content=text.encode("utf-8"),
            headers={"Content-Type": "text/plain; charset=utf-8"},
            timeout=timeout,
        )
        response.raise_for_status()
    except httpx.TimeoutException:
        return "timed out"
    except httpx.HTTPStatusError as exc:
        return f"HTTP {exc.response.status_code}"
    except httpx.HTTPError as exc:
        return type(exc).__name__
    return None


async def put_json(
    url: str,
    payload: Any,
    *,
    token: str | None = None,
) -> bool:
    """PUT a JSON payload. Returns True on 2xx."""
    headers = _auth_headers(token) | {"Content-Type": "application/json"}
    try:
        response = await client().put(url, json=payload, headers=headers)
        response.raise_for_status()
        return True
    except httpx.HTTPStatusError as exc:
        logger.error("PUT %s returned %s", url, exc.response.status_code)
        return False
    except httpx.HTTPError as exc:
        logger.error("PUT %s failed: %s", url, exc)
        return False
