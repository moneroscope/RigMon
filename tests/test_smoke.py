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
    "headline",
    "split_message",
    "format_duration",
    "format_timedelta",
    "format_utc",
    "temperature_badge",
    "ip_line",
    "hashrate_line",
    "bytes_to_gib",
    "node_info",
    "active_miners",
    "offline_workers",
    "rig_summary",
    "moneroocean_stats",
    "earnings",
    "miners_view",
    "miners_messages",
    "pack_blocks",
    "entity_count",
    "rig_view",
    "earnings_view",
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
    name="rig-a", ip="1.2.3.4", connections=1, accepted=100, hashrate_1m=1.5, found=True
)
MINER = Miner(miner_id="1", ip="1.2.3.4", user="wallet.a", rig_id="rig-a", stats=WORKER)
SUMMARY = RigSummary(proxy_id="abc", miners_now=1, accepted=100, memory_total=4096)
NODE = NodeInfo(height=3_200_000, synchronized=True, status="OK")
EARNINGS = Earnings(paid_xmr=1.0, due_xmr=0.2, total_xmr=1.2, price_eur=150.0)


@pytest.mark.parametrize("show_active", [True, False])
@pytest.mark.parametrize("show_offline", [True, False])
def test_miners_view_renders_every_combination(show_active, show_offline):
    """/miners, /a and /o all route through this."""
    body = formatting.miners_view(
        [MINER], [WORKER], show_active=show_active, show_offline=show_offline
    )
    assert isinstance(body, str)


def test_miners_view_handles_a_failed_fetch():
    body = formatting.miners_view(None, None)
    assert "failed" in body.lower() or "check" in body.lower()


@pytest.mark.parametrize("show_node", [True, False])
@pytest.mark.parametrize("show_rig", [True, False])
def test_rig_view_renders_every_combination(show_node, show_rig):
    """/rig, /n and /s all route through this."""
    body = formatting.rig_view(
        NODE,
        150.0,
        SUMMARY,
        uptime_secs=3600,
        free_disk_gib=100.0,
        cpu_temp=67.0,
        show_node=show_node,
        show_rig=show_rig,
    )
    assert isinstance(body, str)


def test_rig_view_handles_everything_being_none():
    body = formatting.rig_view(
        None, None, None, uptime_secs=None, free_disk_gib=None, cpu_temp=None
    )
    assert isinstance(body, str)


@pytest.mark.parametrize("show_money", [True, False])
@pytest.mark.parametrize("show_pool", [True, False])
def test_earnings_view_renders_every_combination(show_money, show_pool):
    """/earnings and /stats both route through this."""
    body = formatting.earnings_view(
        EARNINGS, {"XMR Paid": "1.0 XMR"}, [], show_money=show_money, show_pool=show_pool
    )
    assert isinstance(body, str)


def test_earnings_view_handles_no_data():
    body = formatting.earnings_view(None, {}, [])
    assert isinstance(body, str)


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
        formatting.miners_view([MINER] * 50, [WORKER] * 50),
        formatting.rig_view(
            NODE, 150.0, SUMMARY, uptime_secs=1, free_disk_gib=1.0, cpu_temp=1.0
        ),
        formatting.earnings_view(EARNINGS, {"a": "b"}, [{"c": "d"}]),
        formatting.help_text("9.9.9"),
    ]
    for body in bodies:
        for chunk in formatting.split_message(body):
            assert len(chunk) <= 4096
