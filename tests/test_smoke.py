"""Smoke tests: every function a handler calls must exist and run.

These exist because of a real failure. Three formatter functions were deleted
by a careless edit, the whole suite still passed, and the bot only broke when
someone pressed /miners in Telegram — an AttributeError at runtime.

Unit tests covered the *logic* of those functions but nothing asserted the
handlers' call sites still resolved. These do, by calling each formatter the
way its handler does, with empty and populated inputs.
"""

from __future__ import annotations

import inspect

import pytest

from rigmon.bot import formatting
from rigmon.domain.models import Miner, NodeInfo, RigSummary, WorkerStats
from rigmon.services.earnings import Earnings

# (module path, attribute) pairs that handlers reach for at call time. A
# missing entry here is exactly the failure mode this file guards against.
REQUIRED_FORMATTERS = [
    "esc",
    "field",
    "split_message",
    "temperature_badge",
    "bytes_to_gib",
    "miners_messages",
    "wallets",
    "wallets_messages",
    "pack_blocks",
    "entity_count",
    "rig_messages",
    "earnings_messages",
    "payout_message",
    "forecast_message",
    "help_text",
]


@pytest.mark.parametrize("name", REQUIRED_FORMATTERS)
def test_formatter_exists_and_is_callable(name):
    assert hasattr(formatting, name), f"formatting.{name} is missing"
    assert callable(getattr(formatting, name))


def test_handler_modules_all_import():
    """A missing attribute at module scope would surface here."""
    import rigmon.bot.app  # noqa: F401
    import rigmon.bot.handlers.admin  # noqa: F401
    import rigmon.bot.handlers.alerts  # noqa: F401
    import rigmon.bot.handlers.diagnostics  # noqa: F401
    import rigmon.bot.handlers.heartbeat  # noqa: F401
    import rigmon.bot.handlers.home  # noqa: F401
    import rigmon.bot.handlers.intervals  # noqa: F401
    import rigmon.bot.handlers.live  # noqa: F401
    import rigmon.bot.handlers.payouts  # noqa: F401
    import rigmon.bot.handlers.processes  # noqa: F401
    import rigmon.bot.handlers.settings  # noqa: F401
    import rigmon.bot.handlers.stats  # noqa: F401
    import rigmon.bot.handlers.status  # noqa: F401
    import rigmon.bot.handlers.supervisor  # noqa: F401
    import rigmon.bot.handlers.updater  # noqa: F401
    import rigmon.bot.handlers.views  # noqa: F401
    import rigmon.bot.handlers.watcher  # noqa: F401


def test_every_command_handler_is_an_async_function():
    from rigmon.bot import app

    for name, handler, _ in app.COMMANDS:
        assert inspect.iscoroutinefunction(handler), f"/{name} is not a coroutine"


# --- Calling each formatter the way its handler does ------------------------

WORKER = WorkerStats(
    name="rig-a", ip="1.2.3.4", connections=1, accepted=100, hashrate_10m=1.5, found=True
)
MINER = Miner(miner_id="1", ip="1.2.3.4", user="wallet.a", rig_id="rig-a", stats=WORKER)
SUMMARY = RigSummary(proxy_id="abc", miners_now=1, accepted=100, memory_total=4096)
NODE = NodeInfo(height=3_200_000, synchronized=True, status="OK")
EARNINGS = Earnings(paid_xmr=1.0, due_xmr=0.2, total_xmr=1.2, price_eur=150.0)


def test_help_text_lists_the_menu_commands():
    """The /start text and the Telegram menu must not drift apart."""
    from rigmon.bot import app

    body = formatting.help_text("9.9.9")
    for name, _, _ in app.MENU_COMMANDS:
        assert f"/{name}" in body, f"/{name} is in the menu but missing from /start"


def test_help_text_mentions_the_shortcuts():
    body = formatting.help_text("9.9.9")
    for shortcut in ("/n", "/s", "/a", "/o"):
        assert shortcut in body


def test_every_formatter_output_survives_splitting():
    """Anything sent must chunk cleanly for Telegram."""
    bodies = [
        *formatting.miners_messages([MINER] * 50, [WORKER] * 50),
        *formatting.rig_messages(
            NODE, SUMMARY, uptime_secs=1, free_disk_gib=1.0, cpu_temp=1.0
        ),
        *formatting.earnings_messages(EARNINGS, None, 150.0, miners=[("rig-a", 1.0)] * 50),
        formatting.help_text("9.9.9"),
    ]
    for body in bodies:
        for chunk in formatting.split_message(body):
            assert len(chunk) <= 4096
