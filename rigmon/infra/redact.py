"""Masking private values in everything that is logged.

A failed MoneroOcean request used to log its full address, which contains the
wallet. /log masked it on the way to Telegram, but bot_log.log itself did not,
and log files get attached to bug reports.

Two layers, applied to every finished log line, tracebacks included:

* **Shapes**: anything that looks like a bot token, a Monero address, an
  Authorization header or a healthchecks.io ping URL, whoever logged it.
* **Known values**: the exact secrets from this installation's config, passed
  to :func:`register` at start-up. This catches what has no recognisable
  shape, such as the xmrig-proxy bearer token and the rig's public hostname.
"""

from __future__ import annotations

import logging
import re

_BASE58 = "[1-9A-HJ-NP-Za-km-z]"

_SHAPES: tuple[tuple[re.Pattern[str], str], ...] = (
    # No word boundary in front: Telegram's API addresses contain "bot<token>",
    # with no gap between the word and the digits.
    (re.compile(r"(?<!\d)\d{8,12}:[A-Za-z0-9_-]{30,}"), "<telegram-token>"),
    # Standard (4...) and subaddress (8...), 95 characters; integrated, 106.
    (
        re.compile(rf"(?<![A-Za-z0-9])[48][0-9AB]{_BASE58}{{93}}(?:{_BASE58}{{11}})?(?![A-Za-z0-9])"),
        "<wallet>",
    ),
    (re.compile(r"(?i)(authorization\W{1,5}bearer\s+)[^\s'\",]+"), r"\1<redacted>"),
    (re.compile(r"(?i)(hc-ping\.com/)[A-Za-z0-9-]{16,}"), r"\1<heartbeat-id>"),
)

# Shorter values are placeholders or ordinary words; masking those would
# garble unrelated log lines.
MIN_VALUE_CHARS = 6
_NEVER_MASK = {"localhost", "127.0.0.1", "0.0.0.0"}  # noqa: S104  (compared, not bound)

# (value, label), longest first so a value inside a longer one cannot leave
# part of the longer one behind.
_known: list[tuple[str, str]] = []


def register(values: dict[str, str | None]) -> None:
    """Replace the set of exact values to mask. Keys become the labels."""
    global _known
    pairs = [
        (value.strip(), f"<{label}>")
        for label, value in values.items()
        if value
        and len(value.strip()) >= MIN_VALUE_CHARS
        and value.strip().lower() not in _NEVER_MASK
    ]
    _known = sorted(pairs, key=lambda pair: len(pair[0]), reverse=True)


def scrub(text: str) -> str:
    """Mask every known value and every recognisable secret in ``text``."""
    for value, label in _known:
        text = text.replace(value, label)
    for pattern, replacement in _SHAPES:
        text = pattern.sub(replacement, text)
    return text


class RedactingFormatter(logging.Formatter):
    """A Formatter whose finished output, traceback included, is scrubbed."""

    def format(self, record: logging.LogRecord) -> str:
        return scrub(super().format(record))
