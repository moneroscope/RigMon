"""Noticing when xmrig-proxy's payout address or pool changes.

Whoever can reach the proxy's API can point your hashrate at their own wallet.
Nothing else changes: miners stay connected, hashrate looks normal, and you
find out when the payouts stop. This compares the pools the proxy is using
with the ones you approved.

The approved pools are kept in their own file rather than in the state file,
which is discarded after six hours offline: a change made during a long outage
must still be noticed.

Watches the address, the user (normally the wallet), the order, and which
pools are enabled. Not the password, which often holds only a worker name, and
not the config of xmrig on each miner, which the proxy cannot see.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from pathlib import Path

from rigmon.infra import persistence

BASELINE_FILENAME = "pool_baseline.json"


@dataclass(frozen=True, slots=True)
class Pool:
    url: str
    user: str
    enabled: bool = True


def parse(config: object) -> tuple[Pool, ...] | None:
    """The pools in an xmrig-proxy config, in failover order.

    None when the config has no pool list, which means "cannot tell" and must
    never be treated as a change.
    """
    raw = config.get("pools") if isinstance(config, dict) else None
    if not isinstance(raw, list):
        return None
    return tuple(
        Pool(
            url=str(item.get("url") or ""),
            user=str(item.get("user") or ""),
            enabled=item.get("enabled") is not False,
        )
        for item in raw
        if isinstance(item, dict)
    )


def fingerprint(pools: tuple[Pool, ...]) -> str:
    """Short identifier for one exact set of pools, for the Approve button."""
    text = json.dumps([asdict(pool) for pool in pools], sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def short_user(user: str) -> str:
    """'48abcdef…uvwxyz12' for a wallet, keeping any suffix such as '.worker'."""
    cut = next((i for i, char in enumerate(user) if not char.isalnum()), len(user))
    address, suffix = user[:cut], user[cut:]
    if len(address) > 24:
        address = f"{address[:8]}\u2026{address[-8:]}"
    return address + suffix or "(none)"


def load_baseline(home: Path) -> tuple[Pool, ...] | None:
    """The approved pools, or None if none were recorded yet."""
    return parse(persistence.read_json(home / BASELINE_FILENAME))


def save_baseline(home: Path, pools: tuple[Pool, ...]) -> bool:
    return persistence.write_json(
        home / BASELINE_FILENAME, {"pools": [asdict(pool) for pool in pools]}
    )
