"""Payouts from your own p2pool, read from its log.

p2pool pays straight to your wallet with every block it finds, so there is no
balance to ask for. It writes each payout to ``p2pool.log``. Reading that file
means the wallet address is not sent to any website.

A line looks like this, with the time in UTC:

    NOTICE  2026-01-31 12:34:56.7890 P2Pool Your wallet 4... got a payout of
    0.000512345678 XMR in block 3312345

The line holds the wallet address, so it must never be logged here.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

LOG_FILENAME = "p2pool.log"
# The log grows for as long as p2pool runs. The first look goes this far back.
MAX_FIRST_READ = 200 * 1024 * 1024

_MARK = b"got a payout of"
_PAYOUT = re.compile(
    rb"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\.\d+ .*got a payout of (\d+\.\d+) XMR in block (\d+)"
)


@dataclass(frozen=True, slots=True)
class Payout:
    at: float
    amount_xmr: float
    height: int


@dataclass
class LogReader:
    """Reads what was added to the log since the last look."""

    path: Path
    offset: int | None = None

    def read(self) -> list[Payout] | None:
        """New payouts, oldest first. None when the log cannot be read. Blocking."""
        try:
            size = self.path.stat().st_size
            offset = self.offset
            if offset is None:
                offset = max(0, size - MAX_FIRST_READ)
            elif size < offset:
                offset = 0  # A new file took its place.
            found = []
            with self.path.open("rb") as file:
                file.seek(offset)
                for line in file:
                    if not line.endswith(b"\n"):
                        break  # Still being written; read it next time.
                    offset += len(line)
                    if _MARK in line:
                        payout = parse(line)
                        if payout is not None:
                            found.append(payout)
            self.offset = offset
            return found
        except OSError as exc:
            logger.debug("Could not read p2pool's log: %s", exc)
            return None


def parse(line: bytes) -> Payout | None:
    match = _PAYOUT.search(line)
    if match is None:
        return None
    try:
        moment = datetime.strptime(match[1].decode(), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return Payout(
        moment.replace(tzinfo=timezone.utc).timestamp(), float(match[2]), int(match[3])
    )


def newer(payouts: list[Payout], height: int) -> list[Payout]:
    """Payouts of later blocks than ``height``, each block once."""
    found = {}
    for payout in payouts:
        if payout.height > height:
            found.setdefault(payout.height, payout)
    return [found[key] for key in sorted(found)]
