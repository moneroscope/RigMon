"""/home and the quick-button keyboard: every screen one tap away.

Two ways in:

* **The Home grid** (/home, /start, or the Home button under any status
  view): a message with a button for every screen and a one-line verdict on
  top, so the first thing you see is whether all is well.
* **The quick keyboard**: four buttons that replace the top of the phone
  keyboard and stay there — Miners, Health, Earnings, Live — plus Home.
  Tapping one sends its label as a message, which this module matches
  exactly and routes to the command.

A Home button opens its screen as a new message below and leaves the grid in
place, so it can be used again.
"""

from __future__ import annotations

import logging

from telegram import ReplyKeyboardRemove, Update
from telegram.ext import ContextTypes

from rigmon import version
from rigmon.bot import formatting, guards, keyboards
from rigmon.bot.handlers import (
    admin,
    diagnostics,
    history,
    live,
    processes,
    settings,
    stats,
    status,
    updater,
    watcher,
)
from rigmon.bot.state import get_state
from rigmon.services import proxy_api

logger = logging.getLogger(__name__)

# Screen name (as carried by the buttons) -> the command that renders it.
SCREENS = {
    "miners": status.miners,
    "health": diagnostics.health_check,
    "rig": status.rig,
    "earnings": stats.earnings,
    "forecast": stats.forecast,
    "history": history.show,
    "live": live.live,
    "proc": processes.proc_menu,
    "watcher": watcher.watcher_menu,
    "updater": updater.updater_menu,
    "settings": settings.settings_menu,
    "power": admin.power_menu,
    "debug": diagnostics.debug_menu,
}


async def _home_text(context: ContextTypes.DEFAULT_TYPE) -> str:
    workers = await proxy_api.fetch_workers(get_state(context))
    return (
        f"{formatting.fleet_verdict(workers)}\n\n"
        f"{formatting.title('RigMon')}\n"
        f"Tap a screen. Commands still work; /help lists them all.\n\n"
        f"{formatting.updated_line()}"
    )


async def home(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/home — the grid of every screen, with the current verdict on top."""
    await guards.reply(
        update, context, await _home_text(context), reply_markup=keyboards.home_menu()
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/start — turn the quick keyboard on, then show Home."""
    await guards.reply(
        update,
        context,
        f"RigMon v{formatting.esc(version.__version__)}. Quick buttons are on, "
        f"below the message box. /keyboard off hides them.",
        reply_markup=keyboards.quick_keyboard(),
    )
    await home(update, context)


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/help — every command, including the ones not in the menu."""
    await guards.send(update, context, formatting.help_text(version.__version__))


async def keyboard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/keyboard — show the quick buttons. /keyboard off — hide them."""
    argument = context.args[0].lower() if context.args else ""
    if argument in {"off", "hide", "remove"}:
        await guards.reply(
            update,
            context,
            "Quick buttons hidden. /keyboard brings them back.",
            reply_markup=ReplyKeyboardRemove(),
        )
        return
    await guards.reply(
        update,
        context,
        "Quick buttons are on, below the message box.",
        reply_markup=keyboards.quick_keyboard(),
    )


async def open_screen(
    update: Update, context: ContextTypes.DEFAULT_TYPE, screen: str
) -> None:
    """Render one screen as a new message, as if its command had been typed."""
    if screen == "menu":
        await home(update, context)
        return
    handler = SCREENS.get(screen)
    if handler is None:
        logger.warning("[home] unknown screen %r", screen)
        return
    # Screens that take arguments (/forecast, /live) must see none.
    context.args = []
    await handler(update, context)


async def on_home_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """A button on the Home grid, or the Home button under a view."""
    query = update.callback_query
    if query is None or query.data is None:
        return
    await guards.acknowledge(query)
    screen = query.data.split(":", 1)[1] if ":" in query.data else ""
    await open_screen(update, context, screen)


async def on_quick_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """A tap on the quick keyboard: its label arrives as a message."""
    if update.message is None or not update.message.text:
        return
    screen = keyboards.quick_labels().get(update.message.text.strip())
    if screen is not None:
        await open_screen(update, context, screen)
