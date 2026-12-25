"""Logging configuration.

The old ``log.py`` called ``logging.basicConfig()``, which attaches a handler
to the root logger. Records propagated there regardless of the ``console_log``
argument, so console output could not actually be turned off. Its custom
handler also filtered on ``record.levelno == self.level``, which silently
dropped every ERROR when the level was INFO.
"""

from __future__ import annotations

import logging
import logging.handlers
import sys
from pathlib import Path

from rigmon.infra.redact import RedactingFormatter

LOG_FORMAT = "%(asctime)s %(levelname)-8s %(name)s %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


def setup(
    *,
    console: bool = True,
    to_file: bool = True,
    log_file: str | Path = "bot_log.log",
    level: int = logging.INFO,
) -> None:
    """Configure logging. Safe to call more than once.

    Two trees share the same handlers:

    * ``rigmon`` at ``level``, for the bot's own messages. It does not
      propagate, so nothing is logged twice.
    * The root logger at WARNING, for everything else: APScheduler's "job was
      missed", python-telegram-bot, asyncio. Those used to have no handler, so
      Python printed them to the console with no timestamp and they never
      reached bot_log.log.

    Every line, from either tree, passes through ``RedactingFormatter``, so
    wallets and tokens never reach the file or the console.
    """
    formatter = RedactingFormatter(LOG_FORMAT, datefmt=DATE_FORMAT)
    handlers: list[logging.Handler] = []

    if to_file:
        file_handler = logging.handlers.RotatingFileHandler(
            log_file, maxBytes=1_000_000, backupCount=10, encoding="utf-8"
        )
        file_handler.setFormatter(formatter)
        handlers.append(file_handler)

    if console:
        # The Windows console defaults to cp1252, which raises
        # UnicodeEncodeError on any non-Latin-1 character. Message symbols are
        # literal Unicode now, so force UTF-8 and degrade rather than crash.
        stream = sys.stdout
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass
        stream_handler = logging.StreamHandler(stream)
        stream_handler.setFormatter(formatter)
        handlers.append(stream_handler)

    for handler in handlers:
        handler._rigmon = True  # type: ignore[attr-defined]  # ours to replace

    bot_logger = logging.getLogger("rigmon")
    bot_logger.setLevel(level)
    bot_logger.propagate = False  # do not log twice through the root
    bot_logger.handlers.clear()
    for handler in handlers:
        bot_logger.addHandler(handler)
    if not bot_logger.handlers:
        bot_logger.addHandler(logging.NullHandler())

    # Replace only handlers a previous call added; leave anyone else's alone.
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, "_rigmon", False):
            root.removeHandler(handler)
    for handler in handlers:
        root.addHandler(handler)
    root.setLevel(logging.WARNING)

    # httpx logs every request at INFO, which is noise at our volume.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
