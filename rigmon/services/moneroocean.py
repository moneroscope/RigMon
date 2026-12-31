"""MoneroOcean pool statistics.

Miner names come from ``[MoneroOcean] Miners`` in config.ini.
"""

from __future__ import annotations

import asyncio
from typing import Any

from rigmon.infra import http
from rigmon.settings import Settings

API_ROOT = "https://api.moneroocean.stream/miner"

# Pool figures move slowly, and the API is public and shared: /live, the
# payout check, /earnings and /forecast reuse one answer for this long.
WALLET_CACHE_SECS = 300
NETWORK_CACHE_SECS = 600


def _stats_url(wallet: str, worker: str | None = None) -> str:
    base = f"{API_ROOT}/{wallet}/stats"
    return f"{base}/{worker}" if worker else base


NETWORK_STATS_URL = "https://api.moneroocean.stream/network/stats"


async def get_network_stats() -> dict | None:
    """Monero network figures as MoneroOcean sees them, including difficulty.

    A fallback for /forecast when the local node does not report difficulty:
    the node may be unreachable, or a restricted RPC may leave the field out.
    """
    payload = await http.get_json_cached(NETWORK_STATS_URL, ttl=NETWORK_CACHE_SECS)
    return payload if isinstance(payload, dict) else None


async def get_raw_stats(settings: Settings) -> dict | None:
    """Wallet-wide statistics as the pool sends them, in atomic units."""
    payload = await http.get_json_cached(_stats_url(settings.wallet), ttl=WALLET_CACHE_SECS)
    return payload if isinstance(payload, dict) else None


def hashrate(payload: Any) -> float | None:
    """Raw hashrate in H/s, or None if the pool did not say."""
    if not isinstance(payload, dict):
        return None
    try:
        return float(payload["hash"])
    except (KeyError, TypeError, ValueError):
        return None


def shares(payload: Any) -> tuple[int, int] | None:
    """(valid, invalid) share counts, or None if the pool did not say."""
    if not isinstance(payload, dict):
        return None
    try:
        return int(payload["validShares"]), int(payload.get("invalidShares") or 0)
    except (KeyError, TypeError, ValueError):
        return None


async def get_miner_hashrates(settings: Settings) -> list[tuple[str, float | None]]:
    """(name, H/s) for each configured miner; None when the pool did not answer."""
    payloads = await asyncio.gather(
        *(
            http.get_json_cached(_stats_url(settings.wallet, name), ttl=WALLET_CACHE_SECS)
            for name in settings.moneroocean_miners
        )
    )
    return [
        (name, hashrate(payload))
        for name, payload in zip(settings.moneroocean_miners, payloads, strict=True)
    ]
