"""Monero price lookup, tried across several public sources."""

from __future__ import annotations

import logging
from typing import Any

from rigmon import constants
from rigmon.infra import http

logger = logging.getLogger(__name__)

# The price is asked for by /live, /earnings, /forecast and every payout
# message. Public price APIs rate-limit aggressively, and a ten-minute-old
# price is fine for every one of those.
PRICE_CACHE_SECS = 600


def _find_eur(payload: Any) -> float | None:
    """Pull a EUR value out of a nested response, case-insensitively."""
    if not isinstance(payload, dict):
        return None
    for key, value in payload.items():
        if str(key).lower() == "eur" and isinstance(value, (int, float)):
            return float(value)
    for value in payload.values():
        nested = _find_eur(value)
        if nested is not None:
            return nested
    return None


async def get_monero_price_eur() -> float | None:
    """Return the XMR price in EUR, or None if every source failed."""
    for name, url in constants.XMR_PRICE_SOURCES:
        payload = await http.get_json_cached(url, ttl=PRICE_CACHE_SECS, timeout=8.0)
        price = _find_eur(payload)
        if price is not None:
            return price
        logger.warning("Price source %s returned nothing usable", name)
    return None
