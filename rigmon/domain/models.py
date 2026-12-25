"""Typed representations of the xmrig-proxy API payloads.

The old code passed raw lists around and indexed them by position at the point
of use — ``worker[3]``, ``worker[8]``, ``worker[12]`` scattered across three
modules. Parsing happens once here instead, so a change to the upstream
``format`` array breaks in one place with a clear error rather than silently
shifting every number in the output.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

# Positions within each entry of the /1/workers response array.
# Documented at https://xmrig.com/docs/proxy/api
# The array is:
#   [name, ip, connections, accepted, rejected, invalid, hashes, lastHash,
#    hr1m, hr10m, hr1h, hr10h, hr24h]
#
# Index 6 is the worker's *total hash count*, not expired shares. Reading it as
# "expired" produced nonsense like 14,295,332 expired against 14 accepted —
# that is a hash total, and no proxy expires a million shares.
# Index 7 is the timestamp of the last accepted share, which is what actually
# matters for a worker that has gone offline.
_WORKER_NAME = 0
_WORKER_IP = 1
_WORKER_CONNECTIONS = 2
_WORKER_ACCEPTED = 3
_WORKER_REJECTED = 4
_WORKER_INVALID = 5
_WORKER_HASHES = 6
_WORKER_LAST_HASH = 7
_WORKER_HASHRATE_START = 8
_WORKER_MIN_LENGTH = 13


@dataclass(frozen=True, slots=True)
class WorkerStats:
    """Share counts and hashrate windows for one worker.

    All fields default to zero. The old ``get_info_from_workers`` returned
    ``{"error": ...}`` on a miss and ``None`` on an exception, and every caller
    immediately subscripted the result — a KeyError and a TypeError waiting to
    happen. Sorting by ``accepted`` also blew up when it was None.
    """

    name: str = ""
    ip: str = ""
    connections: int = 0
    accepted: int = 0
    rejected: int = 0
    invalid: int = 0
    hashes: int = 0
    last_hash: int = 0
    hashrate_1m: float = 0.0
    hashrate_10m: float = 0.0
    hashrate_1h: float = 0.0
    hashrate_10h: float = 0.0
    hashrate_24h: float = 0.0
    found: bool = False

    @property
    def is_online(self) -> bool:
        return self.connections > 0

    @property
    def seen_recently(self) -> bool:
        """Whether this worker submitted a share within the last hour."""
        if not self.last_hash:
            return False
        import time

        return (time.time() - self.last_hash) < 3600

    @classmethod
    def from_row(cls, row: list[Any]) -> WorkerStats | None:
        """Build from one /1/workers array entry. Returns None if malformed."""
        if not isinstance(row, list) or len(row) < _WORKER_MIN_LENGTH:
            logger.warning("Skipping malformed worker row of length %s", len(row) if row else 0)
            return None
        hashrates = row[_WORKER_HASHRATE_START : _WORKER_HASHRATE_START + 5]
        return cls(
            name=str(row[_WORKER_NAME] or ""),
            ip=str(row[_WORKER_IP] or ""),
            connections=_as_int(row[_WORKER_CONNECTIONS]),
            accepted=_as_int(row[_WORKER_ACCEPTED]),
            rejected=_as_int(row[_WORKER_REJECTED]),
            invalid=_as_int(row[_WORKER_INVALID]),
            hashes=_as_int(row[_WORKER_HASHES]),
            last_hash=_as_int(row[_WORKER_LAST_HASH]),
            hashrate_1m=_as_float(hashrates[0]),
            hashrate_10m=_as_float(hashrates[1]),
            hashrate_1h=_as_float(hashrates[2]),
            hashrate_10h=_as_float(hashrates[3]),
            hashrate_24h=_as_float(hashrates[4]),
            found=True,
        )


@dataclass(frozen=True, slots=True)
class Miner:
    """One entry from /1/miners, joined with its worker statistics."""

    miner_id: str = ""
    ip: str = ""
    user: str = ""
    password: str = ""
    rig_id: str = ""
    state: str = ""
    agent: str = ""
    stats: WorkerStats = field(default_factory=WorkerStats)

    @property
    def display_name(self) -> str:
        """Prefer the rig_id; fall back to the pool user when it is unset."""
        return self.rig_id or self.user or self.ip or "unknown"


@dataclass(frozen=True, slots=True)
class NodeInfo:
    """Selected fields from monerod's /get_info."""

    height: int | None = None
    adjusted_time: int | None = None
    mainnet: bool | None = None
    restricted: bool | None = None
    synchronized: bool | None = None
    status: str | None = None
    # Network difficulty of the next block. Used by /forecast to turn a
    # hashrate into expected XMR per day.
    difficulty: int | None = None


@dataclass(frozen=True, slots=True)
class RigSummary:
    """Selected fields from xmrig-proxy's /2/summary."""

    proxy_id: str = ""
    worker_id: str = ""
    uptime_secs: int = 0
    version: str = ""
    miners_now: int = 0
    miners_max: int = 0
    accepted: int = 0
    rejected: int = 0
    invalid: int = 0
    expired: int = 0
    hashrate_1m: float = 0.0
    hashrate_10m: float = 0.0
    hashrate_1h: float = 0.0
    hashrate_10h: float = 0.0
    hashrate_24h: float = 0.0
    memory_free: int = 0
    memory_total: int = 0


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _as_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def parse_workers(payload: Any) -> list[WorkerStats]:
    """Parse a full /1/workers response into WorkerStats objects."""
    if not isinstance(payload, dict):
        return []
    rows = payload.get("workers")
    if not isinstance(rows, list):
        return []
    parsed = (WorkerStats.from_row(row) for row in rows)
    return [worker for worker in parsed if worker is not None]


def find_worker(workers: list[WorkerStats], name: str, ip: str) -> WorkerStats:
    """Look up a worker by name and IP, returning an empty record on a miss."""
    for worker in workers:
        if worker.name == name and worker.ip == ip:
            return worker
    # Fall back to name-only: a miner that reconnects from a new IP would
    # otherwise report zeroes.
    for worker in workers:
        if worker.name == name:
            return worker
    return WorkerStats(name=name, ip=ip)


def parse_miners(payload: Any, workers: list[WorkerStats]) -> list[Miner]:
    """Parse /1/miners, joining each miner to its worker statistics.

    The response gives a ``format`` array naming each column, so we zip rather
    than assume positions.
    """
    if not isinstance(payload, dict):
        return []
    columns = payload.get("format")
    rows = payload.get("miners")
    if not isinstance(columns, list) or not isinstance(rows, list):
        logger.warning("Unexpected /1/miners payload shape")
        return []

    miners: list[Miner] = []
    for row in rows:
        if not isinstance(row, list):
            continue
        record = dict(zip(columns, row, strict=False))
        name = str(record.get("rig_id") or record.get("user") or "")
        ip = str(record.get("ip") or "")
        miners.append(
            Miner(
                miner_id=str(record.get("_id", "")),
                ip=ip,
                user=str(record.get("user", "")),
                password=str(record.get("_password", "")),
                rig_id=str(record.get("rig_id") or record.get("_rig_id") or ""),
                state=str(record.get("_state", "")),
                agent=str(record.get("agent", "")),
                stats=find_worker(workers, name, ip),
            )
        )
    miners.sort(key=lambda miner: miner.stats.accepted, reverse=True)
    return miners


def parse_node_info(payload: Any) -> NodeInfo | None:
    if not isinstance(payload, dict):
        return None
    return NodeInfo(
        height=payload.get("height"),
        adjusted_time=payload.get("adjusted_time"),
        mainnet=payload.get("mainnet"),
        restricted=payload.get("restricted"),
        synchronized=payload.get("synchronized"),
        status=payload.get("status"),
        difficulty=_positive_int(payload.get("difficulty")),
    )


def _positive_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def parse_summary(payload: Any) -> RigSummary | None:
    if not isinstance(payload, dict):
        return None
    miners = payload.get("miners") or {}
    results = payload.get("results") or {}
    memory = (payload.get("resources") or {}).get("memory") or {}
    totals = (payload.get("hashrate") or {}).get("total") or []
    totals = list(totals) + [0.0] * (5 - len(totals))

    return RigSummary(
        proxy_id=str(payload.get("id", "")),
        worker_id=str(payload.get("worker_id", "")),
        uptime_secs=_as_int(payload.get("uptime")),
        version=str(payload.get("version", "")),
        miners_now=_as_int(miners.get("now")),
        miners_max=_as_int(miners.get("max")),
        accepted=_as_int(results.get("accepted")),
        rejected=_as_int(results.get("rejected")),
        invalid=_as_int(results.get("invalid")),
        expired=_as_int(results.get("expired")),
        hashrate_1m=_as_float(totals[0]),
        hashrate_10m=_as_float(totals[1]),
        hashrate_1h=_as_float(totals[2]),
        hashrate_10h=_as_float(totals[3]),
        hashrate_24h=_as_float(totals[4]),
        memory_free=_as_int(memory.get("free")),
        memory_total=_as_int(memory.get("total")),
    )
