"""Which pools xmrig-proxy is set up with, and which one it mines on now.

The pools come from the proxy's own config, so there is nothing to configure
twice. A pool RigMon knows has a module of its own for the figures only that
pool can give: ``moneroocean`` and ``p2pool``. Any other pool works too; its
balance is then reported as not available.

xmrig-proxy's API does not say which pool is active. The bot runs on the same
PC, so this looks at the proxy's network connections instead and matches them
to the configured pools.

To add a pool: write its module, then recognise it in :func:`identify`.
"""

from __future__ import annotations

import ipaddress
import logging
import socket
from dataclasses import dataclass
from urllib.parse import urlsplit

import psutil

from rigmon.services import poolguard

logger = logging.getLogger(__name__)

MONEROOCEAN = "moneroocean"
P2POOL = "p2pool"
OTHER = "other"

NAMES = {MONEROOCEAN: "MoneroOcean", P2POOL: "p2pool"}

P2POOL_PORT = 3333
PROXY_IMAGES = ("xmrig-proxy.exe", "xmrig-proxy")


@dataclass(frozen=True, slots=True)
class Pool:
    """One enabled pool of the proxy, in failover order."""

    kind: str
    name: str
    host: str
    port: int


def _address(host: str):
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def _is_loopback(host: str) -> bool:
    address = _address(host)
    return host == "localhost" or (address is not None and address.is_loopback)


def _is_local(host: str) -> bool:
    address = _address(host)
    return host == "localhost" or (address is not None and address.is_private)


def identify(host: str, port: int) -> str:
    """The kind of a pool, from its address."""
    if host == "moneroocean.stream" or host.endswith(".moneroocean.stream"):
        return MONEROOCEAN
    # p2pool is a program of your own, so it is on this PC or in your network.
    if _is_loopback(host) or (_is_local(host) and port == P2POOL_PORT):
        return P2POOL
    return OTHER


def configured(pools: tuple[poolguard.Pool, ...] | None) -> tuple[Pool, ...] | None:
    """The enabled pools, the main one first. None when it cannot be told."""
    if pools is None:
        return None
    found = []
    for item in pools:
        if not item.enabled or not item.url:
            continue
        try:
            parts = urlsplit(item.url if "://" in item.url else f"stratum+tcp://{item.url}")
            host, port = (parts.hostname or "").lower(), parts.port or P2POOL_PORT
        except ValueError:
            continue
        if host:
            kind = identify(host, port)
            found.append(Pool(kind, NAMES.get(kind, host), host, port))
    names = [pool.name for pool in found]
    # Two pools of the same kind are told apart by their address.
    return tuple(
        Pool(pool.kind, f"{pool.host}:{pool.port}", pool.host, pool.port)
        if names.count(pool.name) > 1
        else pool
        for pool in found
    )


def uses(pools: tuple[Pool, ...] | None, kind: str) -> bool:
    return any(pool.kind == kind for pool in pools or ())


# --- The active pool ----------------------------------------------------------------


def _resolve(host: str) -> set[str]:
    try:
        return {item[4][0] for item in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)}
    except (OSError, UnicodeError):
        return set()


def _connections() -> list[tuple[str, int]]:
    """Remote (address, port) of every open connection of xmrig-proxy."""
    found = []
    for process in psutil.process_iter(attrs=["name"]):
        if (process.info.get("name") or "").lower() not in PROXY_IMAGES:
            continue
        try:
            found += [
                (item.raddr.ip.removeprefix("::ffff:"), item.raddr.port)
                for item in process.net_connections(kind="tcp")
                if item.raddr and item.status == psutil.CONN_ESTABLISHED
            ]
        except (psutil.Error, OSError) as exc:
            logger.debug("Could not read xmrig-proxy's connections: %s", exc)
    return found


def match(
    pools: tuple[Pool, ...], connections: list[tuple[str, int]], resolve=_resolve
) -> int | None:
    """Index of the pool being mined on, or None when it cannot be told.

    While on a backup the proxy keeps trying the main pool, and once that
    accepts it, the backup is disconnected. So with two connected pools, the
    later one is still the active one.
    """
    if not connections:
        return None
    addresses = {
        index: resolve(pool.host) | {pool.host}
        for index, pool in enumerate(pools)
        if any(port == pool.port for _, port in connections)
    }
    # Each connection counts for the first pool it fits: two names for one
    # server must not look like a backup.
    exact = set()
    for ip, port in connections:
        for index, known in addresses.items():
            if pools[index].port == port and ip in known:
                exact.add(index)
                break
    if exact:
        return max(exact)
    # A pool with many servers may give another address each time it is asked.
    # Its port still identifies it when no other pool on the internet has it.
    remote = {port for ip, port in connections if not _is_local(ip)}
    likely = [
        index
        for index, pool in enumerate(pools)
        if pool.port in remote and not _is_local(pool.host)
    ]
    return likely[0] if len(likely) == 1 else None


def active(pools: tuple[Pool, ...]) -> int | None:
    """Index of the pool xmrig-proxy mines on now. Blocking."""
    return match(pools, _connections())


# --- What the rest of the bot sees ---------------------------------------------------


@dataclass
class PoolStatus:
    """Runtime only: read again within a minute of a restart."""

    pools: tuple[Pool, ...] | None = None  # None: not read yet.
    index: int | None = None  # None: not known.
    candidate: int | None = None

    def note(self, pools: tuple[Pool, ...], index: int | None) -> bool:
        """Add one check. A change counts once two checks in a row agree.

        Returns whether ``index`` is confirmed.
        """
        if pools != self.pools:
            self.pools, self.index, self.candidate = pools, None, index
            return False
        confirmed = index == self.candidate
        self.candidate = index
        if confirmed:
            self.index = index
        return confirmed

    @property
    def current(self) -> Pool | None:
        if self.pools and self.index is not None and self.index < len(self.pools):
            return self.pools[self.index]
        return None

    @property
    def on_backup(self) -> bool:
        return self.current is not None and bool(self.index)

    @property
    def has_moneroocean(self) -> bool:
        """Whether to ask MoneroOcean. True until the pools are known."""
        return self.pools is None or uses(self.pools, MONEROOCEAN)
