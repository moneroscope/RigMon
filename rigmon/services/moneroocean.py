"""MoneroOcean pool statistics.

The old module hardcoded the miner names in source.
Miner names come from ``[MoneroOcean] Miners`` in config.ini now. It also
called ``.items()`` on the result of a failed request, and indexed
``response['lts']`` without checking the key existed.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from rigmon import constants
from rigmon.infra import http
from rigmon.settings import Settings

logger = logging.getLogger(__name__)

API_ROOT = "https://api.moneroocean.stream/miner"

# Pool figures move slowly, and the API is public and shared: /live, the
# payout check, /earnings and /forecast reuse one answer for this long.
WALLET_CACHE_SECS = 300
NETWORK_CACHE_SECS = 600


def _stats_url(wallet: str, worker: str | None = None) -> str:
    base = f"{API_ROOT}/{wallet}/stats"
    return f"{base}/{worker}" if worker else base


def format_stats(payload: Any) -> dict[str, str]:
    """Map a raw stats payload to display labels, scaled and rounded.

    Unknown keys are ignored; missing keys are simply absent from the result.
    """
    if not isinstance(payload, dict):
        return {}

    formatted: dict[str, str] = {}
    for spec in constants.MONEROOCEAN_FIELDS:
        key = str(spec["key"])
        if key not in payload:
            continue
        value: Any = payload[key]
        divisor = spec["divisor"]
        digits = spec["round"]
        unit = spec["unit"]

        if divisor:
            try:
                value = float(value) / float(divisor)
            except (TypeError, ValueError):
                continue
        if digits is not None:
            try:
                value = round(float(value), int(digits))
            except (TypeError, ValueError):
                continue
        text = f"{value} {unit}" if unit else str(value)
        formatted[str(spec["label"])] = text
    return formatted


async def get_overall_stats(settings: Settings) -> dict[str, str]:
    """Wallet-wide statistics. Empty dict if unavailable."""
    payload = await http.get_json_cached(_stats_url(settings.wallet), ttl=WALLET_CACHE_SECS)
    return format_stats(payload)


async def get_per_miner_stats(settings: Settings) -> list[dict[str, str]]:
    """Per-worker statistics for the miners listed in config.

    Requests run concurrently; a worker that errors or reports no long-term
    stats is skipped rather than aborting the batch.
    """
    if not settings.moneroocean_miners:
        return []

    async def fetch(worker: str) -> dict[str, str]:
        payload = await http.get_json_cached(_stats_url(settings.wallet, worker), ttl=WALLET_CACHE_SECS)
        if not isinstance(payload, dict) or not payload.get("lts"):
            return {}
        return format_stats(payload)

    results = await asyncio.gather(
        *(fetch(worker) for worker in settings.moneroocean_miners),
        return_exceptions=True,
    )

    stats: list[dict[str, str]] = []
    for worker, result in zip(settings.moneroocean_miners, results, strict=True):
        if isinstance(result, BaseException):
            logger.error("MoneroOcean lookup for %s failed: %s", worker, result)
            continue
        if result:
            stats.append(result)
    return stats


NETWORK_STATS_URL = "https://api.moneroocean.stream/network/stats"


async def get_network_stats() -> dict | None:
    """Monero network figures as MoneroOcean sees them, including difficulty.

    A fallback for /forecast when the local node does not report difficulty:
    the node may be unreachable, or a restricted RPC may leave the field out.
    """
    payload = await http.get_json_cached(NETWORK_STATS_URL, ttl=NETWORK_CACHE_SECS)
    return payload if isinstance(payload, dict) else None


async def get_raw_stats(settings: Settings) -> dict | None:
    """Wallet-wide statistics as raw atomic units, for earnings maths.

    ``get_overall_stats`` returns display strings; this returns numbers.
    """
    payload = await http.get_json_cached(_stats_url(settings.wallet), ttl=WALLET_CACHE_SECS)
    return payload if isinstance(payload, dict) else None
