"""Read-only status commands: /start, /n, /a, /o, /s, /sensors.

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

from telegram import Update
from telegram.ext import ContextTypes

from rigmon import version
from rigmon.bot import formatting, guards, keyboards
from rigmon.bot.state import get_state
from rigmon.services import price, proxy_api, temperature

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


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show the command list."""
    await guards.send(update, context, formatting.help_text(version.__version__))


# Refreshable miner views: name -> (show_active, show_offline). The name is
# what the Refresh button carries.
MINER_VIEWS: dict[str, tuple[bool, bool]] = {
    "miners": (True, True),
    "active": (True, False),
    "offline": (False, True),
}


async def miners_content(context: ContextTypes.DEFAULT_TYPE, view: str) -> list[str]:
    """Ready-to-send messages for one miner view, with an 'Updated' line.

    Shared by the commands and the Refresh button. Always issues one pair of
    requests, even when only one section is shown, so the shortcuts cannot
    diverge from the merged view.
    """
    show_active, show_offline = MINER_VIEWS[view]
    state = get_state(context)
    miners_list, workers = await proxy_api.fetch_miners_and_workers(state)
    # A list of complete messages: guards sends each as-is rather than
    # re-splitting on lines, so no miner is cut in half.
    messages = formatting.miners_messages(
        miners_list, workers, show_active=show_active, show_offline=show_offline
    )
    messages[-1] += "\n\n" + formatting.updated_line()
    return messages


async def _render_miners(
    update: Update, context: ContextTypes.DEFAULT_TYPE, view: str
) -> None:
    await guards.reply(
        update,
        context,
        await miners_content(context, view),
        reply_markup=keyboards.refresh_button(view),
    )


async def miners(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/miners — active and offline in one message."""
    await _render_miners(update, context, "miners")


async def active_miners(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/a — shortcut to the active section only."""
    await _render_miners(update, context, "active")


async def offline_miners(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/o — shortcut to the offline section only."""
    await _render_miners(update, context, "offline")


async def _render_rig(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    show_node: bool,
    show_rig: bool,
) -> None:
    """Shared implementation for /rig, /n and /s."""
    state = get_state(context)
    settings = state.settings

    info = eur = summary = None
    uptime = free_disk = None
    temps = temperature.Temperatures()

    if show_node and show_rig:
        info, eur, summary, metrics, temps = await asyncio.gather(
            proxy_api.fetch_node_info(state),
            price.get_monero_price_eur(),
            proxy_api.fetch_summary(state),
            _system_metrics(),
            asyncio.to_thread(temperature.read_all, settings),
        )
        uptime, free_disk = metrics
    elif show_node:
        info, eur = await asyncio.gather(
            proxy_api.fetch_node_info(state), price.get_monero_price_eur()
        )
    else:
        summary, metrics, temps = await asyncio.gather(
            proxy_api.fetch_summary(state),
            _system_metrics(),
            asyncio.to_thread(temperature.read_all, settings),
        )
        uptime, free_disk = metrics

    await guards.send(
        update,
        context,
        formatting.rig_view(
            info,
            eur,
            summary,
            uptime_secs=uptime,
            free_disk_gib=free_disk,
            cpu_temp=temps.cpu_celsius,
            cpu_sensor=temps.cpu.sensor if temps.cpu else None,
            vrm_temp=temps.vrm_celsius,
            vrm_sensor=temps.vrm.sensor if temps.vrm else None,
            show_node=show_node,
            show_rig=show_rig,
        ),
    )


async def rig(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/rig — node status and rig performance in one message."""
    await _render_rig(update, context, show_node=True, show_rig=True)


async def node_info(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/n — shortcut to the node section only."""
    await _render_rig(update, context, show_node=True, show_rig=False)


async def rig_summary(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/s — shortcut to the rig section only."""
    await _render_rig(update, context, show_node=False, show_rig=True)
