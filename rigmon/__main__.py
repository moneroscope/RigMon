"""Entry point: ``python -m rigmon``.

Kept deliberately thin. Configuration errors exit with a message rather than a
traceback, because the most common one is a config file that has not been
filled in yet.
"""

from __future__ import annotations

import logging
import os
import sys

from rigmon.infra import logging as log_setup
from rigmon.infra import redact
from rigmon.settings import BASE_DIR, ConfigError, load

LOG_FILENAME = "bot_log.log"


def main() -> int:
    # Beside the config files, not in whatever folder the process happened to
    # start in: /log reads it from there, and a scheduled task or shortcut
    # with a different working folder used to write it somewhere /log could
    # not find.
    log_setup.setup(
        console=os.environ.get("RIGMON_CONSOLE_LOG", "1") != "0",
        to_file=True,
        log_file=BASE_DIR / LOG_FILENAME,
        level=logging.DEBUG if os.environ.get("RIGMON_DEBUG") else logging.INFO,
    )
    logger = logging.getLogger("rigmon")

    try:
        settings = load()
    except ConfigError as exc:
        logger.error("%s", exc)
        print(f"\nConfiguration problem:\n  {exc}\n", file=sys.stderr)
        return 2

    # From here on, these exact values are masked in every log line.
    redact.register(settings.private_values())

    # Imported after logging is configured so module-level loggers inherit it.
    from rigmon.bot import app

    try:
        app.run(settings)
    except KeyboardInterrupt:
        logger.info("Interrupted")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
