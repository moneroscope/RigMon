"""Whether the internet can be reached.

Tries to open a connection to servers the bot talks to anyway, so no new
service learns about the rig. Any one of them answering means the internet
works; only when none does is it down. One service having a bad day is not an
outage.
"""

from __future__ import annotations

import asyncio

HOSTS = ("api.telegram.org", "api.moneroocean.stream", "api.github.com")
PORT = 443
TIMEOUT_SECS = 5


async def _reaches(host: str) -> bool:
    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(host, PORT), timeout=TIMEOUT_SECS
        )
    except (OSError, asyncio.TimeoutError):  # noqa: UP041 - two types on Python 3.10
        return False
    writer.close()
    return True


async def online() -> bool:
    """True as soon as one of the servers accepts a connection."""
    if await _reaches(HOSTS[0]):
        return True
    return any(await asyncio.gather(*(_reaches(host) for host in HOSTS[1:])))
