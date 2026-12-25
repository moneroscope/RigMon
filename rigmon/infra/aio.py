"""Event-loop housekeeping.

On Windows, asyncio's default event loop (Proactor) logs a full traceback
when it tidies up a connection the other side has already dropped:

    Exception in callback _ProactorBasePipeTransport._call_connection_lost()
    ConnectionAbortedError: [WinError 10053] An established connection was
    aborted by the software in your host machine

It is a known quirk of Python on Windows, not a bot error: the connection is
already gone, and polling reconnects by itself. It shows up after any network
blip, such as a Telegram outage, and looks far more alarming than it is.

:func:`install_exception_filter` turns those into one short INFO line and
passes every other loop error to the previous handler unchanged.
"""

from __future__ import annotations

import asyncio
import logging

logger = logging.getLogger(__name__)

# Errors that only mean "the other side already closed this connection".
BENIGN_DISCONNECTS: tuple[type[BaseException], ...] = (
    ConnectionAbortedError,  # WinError 10053
    ConnectionResetError,  # WinError 10054
    BrokenPipeError,
)


def is_benign_disconnect(context: dict) -> bool:
    """Whether a loop error context is just a connection closed from the other end."""
    return isinstance(context.get("exception"), BENIGN_DISCONNECTS)


def make_exception_handler(previous):
    """Build a loop exception handler that quiets benign disconnects.

    ``previous`` is the handler that was installed before, or None for
    asyncio's default.
    """

    def handler(loop: asyncio.AbstractEventLoop, context: dict) -> None:
        if is_benign_disconnect(context):
            logger.info(
                "Network connection closed by the other side (%s); this is "
                "normal after a network blip and is handled automatically.",
                context["exception"],
            )
            return
        if previous is not None:
            previous(loop, context)
        else:
            loop.default_exception_handler(context)

    return handler


def install_exception_filter(loop: asyncio.AbstractEventLoop | None = None) -> None:
    """Install the filter on ``loop``, or the running loop."""
    loop = loop or asyncio.get_running_loop()
    loop.set_exception_handler(make_exception_handler(loop.get_exception_handler()))
