"""Read-only status commands: /miners, /a, /o, /rig, /n, /s.

The old versions used ``try/except/finally`` where ``finally`` sent the
message unconditionally, so the early ``return`` statements inside ``try`` did
not actually prevent delivery — they only skipped the rest of the body. That
worked by accident. These are linear: build the message, send it, done.

The old ``except Exception as error_msg: msg = error_msg`` also assigned an
*exception object* to the message variable, so ``len(msg)`` in the sender
raised TypeError and hit its recursive error path.
"""

from __future__ import annotations

import asyncio
import logging
import shutil

from telegram import InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from rigmon.bot import formatting, guards, keyboards
from rigmon.bot.handlers import poolwatch, watcher
from rigmon.bot.state import get_state
from rigmon.services import proxy_api, temperature

logger = logging.getLogger(__name__)


async def _system_metrics(disk_root: str = "C:") -> tuple[float | None, float | None]:
    """Return (uptime seconds, free disk GiB). Both blocking calls, threaded.

    The old module computed free disk space once at *import* time, so the /s
    command reported whatever was free when the bot started, forever.
    """

    def collect() -> tuple[float | None, float | None]:
        import psutil

        try:
            uptime = None
            boot = psutil.boot_time()
            if boot:
                import time

                uptime = time.time() - boot
        except (OSError, RuntimeError):
            uptime = None
        try:
            free = round(shutil.disk_usage(disk_root).free / (1024**3), 2)
        except OSError:
            free = None
        return uptime, free

    return await asyncio.to_thread(collect)


# Refreshable miner views: name -> (show_active, show_offline). The name is
# what the Refresh button carries.
MINER_VIEWS: dict[str, tuple[bool, bool]] = {
    "miners": (True, True),
    "active": (True, False),
    "offline": (False, True),
}


async def miners_content(
    context: ContextTypes.DEFAULT_TYPE, view: str
) -> tuple[list[str], InlineKeyboardMarkup]:
    """Ready-to-send messages for one miner view, and its buttons.

    Shared by the commands and the Refresh button. Always issues one pair of
    requests, even when only one kind is shown, so the shortcuts cannot
    diverge from the merged view.
    """
    show_active, show_offline = MINER_VIEWS[view]
    miners_list, workers = await proxy_api.fetch_miners_and_workers(get_state(context))
    # Count the monitored miners when there are any; otherwise every rig.
    summary = None
    watched = watcher.watched_miners()
    if watched and miners_list is not None:
        summary = formatting.watched_verdict(*watcher.watched_summary(miners_list, watched))
    messages = formatting.miners_messages(
        miners_list,
        workers,
        show_active=show_active,
        show_offline=show_offline,
        summary=summary,
        watched=watched,
    )
    found = formatting.wallets(
        miners_list, workers, show_active=show_active, show_offline=show_offline
    )
    return messages, keyboards.miners_buttons(view, wallets=bool(found))


async def wallets_content(context: ContextTypes.DEFAULT_TYPE, view: str) -> list[str]:
    """The full wallet addresses behind one miner view."""
    show_active, show_offline = MINER_VIEWS[view]
    miners_list, workers = await proxy_api.fetch_miners_and_workers(get_state(context))
    if workers is None:
        return [formatting.fleet_verdict(None)]
    return formatting.wallets_messages(
        formatting.wallets(
            miners_list, workers, show_active=show_active, show_offline=show_offline
        )
    )


async def _render_miners(
    update: Update, context: ContextTypes.DEFAULT_TYPE, view: str
) -> None:
    messages, markup = await miners_content(context, view)
    await guards.reply(update, context, messages, reply_markup=markup)


async def miners(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/miners — active and offline in one message."""
    await _render_miners(update, context, "miners")


async def active_miners(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/a — shortcut to the active section only."""
    await _render_miners(update, context, "active")


async def offline_miners(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/o — shortcut to the offline section only."""
    await _render_miners(update, context, "offline")


# Refreshable rig views: name -> (show_node, show_rig).
RIG_VIEWS: dict[str, tuple[bool, bool]] = {
    "rig": (True, True),
    "node": (True, False),
    "summary": (False, True),
}


async def rig_content(context: ContextTypes.DEFAULT_TYPE, view: str) -> list[str]:
    """Ready-to-send messages for /rig, /n or /s. Fetches only what is shown."""
    show_node, show_rig = RIG_VIEWS[view]
    state = get_state(context)

    async def rig_part():
        return await asyncio.gather(
            proxy_api.fetch_summary(state),
            _system_metrics(),
            asyncio.to_thread(temperature.read_all, state.settings),
        )

    info = summary = uptime = free_disk = None
    temps = temperature.Temperatures()
    if show_node and show_rig:
        info, (summary, (uptime, free_disk), temps) = await asyncio.gather(
            proxy_api.fetch_node_info(state), rig_part()
        )
    elif show_node:
        info = await proxy_api.fetch_node_info(state)
    else:
        summary, (uptime, free_disk), temps = await rig_part()

    return formatting.rig_messages(
        info,
        summary,
        uptime_secs=uptime,
        free_disk_gib=free_disk,
        cpu_temp=temps.cpu_celsius,
        vrm_temp=temps.vrm_celsius,
        has_vrm=temps.vrm is not None,
        show_node=show_node,
        show_rig=show_rig,
        pools=poolwatch.status_of(context.bot_data),
    )


async def _render_rig(
    update: Update, context: ContextTypes.DEFAULT_TYPE, view: str
) -> None:
    await guards.reply(
        update,
        context,
        await rig_content(context, view),
        reply_markup=keyboards.refresh_button(view),
    )


async def rig(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/rig — hashrate, computer and node in one message."""
    await _render_rig(update, context, "rig")


async def node_info(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/n — shortcut to the node part only."""
    await _render_rig(update, context, "node")


async def rig_summary(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/s — shortcut to the hashrate and computer parts."""
    await _render_rig(update, context, "summary")
