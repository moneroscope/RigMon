"""/proc — start, stop and restart mining processes.

Fills the largest gap in the old bot: if xmrig crashed, there was no way to
restart it from Telegram short of running a full update, which downloads and
reinstalls the binary just to get the process running again.

``services/processes.py`` already had ``start_program``, ``kill_program`` and
``is_process_running``; nothing called three of them.

p2pool and monerod are started through the configured PowerShell launch script
rather than directly, because they need pool arguments the bare executable does
not carry. Stopping them individually works unless that script supervises both
(``LaunchConfig`` is set); then they are one entry, handled by services/node.py.
"""

from __future__ import annotations

import asyncio
import logging

from telegram import Update
from telegram.ext import ContextTypes

from rigmon import constants
from rigmon.bot import formatting, guards, keyboards, maintenance, statestore
from rigmon.bot.state import get_state
from rigmon.services import node, processes
from rigmon.settings import Settings

logger = logging.getLogger(__name__)

MANAGED = ("p2pool", "monerod", "xmrig", "xmrig-proxy")

# These are launched by the p2pool PowerShell script, not as bare executables.
SCRIPT_LAUNCHED = frozenset({"p2pool", "monerod"})


def _image_name(software: str) -> str:
    return f"{software}.exe"


async def _statuses() -> dict[str, bool]:
    """Which managed processes are currently running."""

    def collect() -> dict[str, bool]:
        found = processes.running_images([_image_name(name) for name in MANAGED])
        return {name: found[_image_name(name)] for name in MANAGED}

    return await asyncio.to_thread(collect)


def _status_message(
    statuses: dict[str, bool], settings: Settings, held: frozenset[str] = frozenset()
) -> str:
    message = formatting.headline("Processes")
    supervised = (
        set(settings.supervisor.processes)
        if getattr(settings, "supervisor", None) and settings.supervisor.enabled
        else set()
    )
    for name, running in statuses.items():
        circle = constants.GREEN_CIRCLE if running else constants.RED_CIRCLE
        label = "running" if running else "stopped"
        message += f"\n{constants.ARROWHEAD} <b>{formatting.esc(name)}</b>: {label} {circle}"
        if name not in settings.software:
            message += " <i>(not configured)</i>"
        elif name in supervised:
            message += (
                " <i>(auto-restart paused: stopped here)</i>"
                if name in held
                else " <i>(auto-restart on)</i>"
            )

    script = _launch_script(settings)
    if script is None:
        message += (
            f"\n\n{constants.ORANGE_CIRCLE} <i>No launch script configured, so "
            "p2pool and monerod cannot be started from here. Set MonerodPackage "
            "in the [p2pool] section of your updater config.</i>"
        )
    return message


def _launch_script(settings: Settings):
    paths = settings.software.get("p2pool")
    return paths.launch_script if paths else None


async def proc_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/proc — show process status with control buttons."""
    settings = get_state(context).settings
    statuses = await _statuses()
    if update.effective_chat is not None:
        await guards.reply(
            update,
            context,
            _status_message(statuses, settings, _held(context)),
            reply_markup=_keyboard(statuses, settings),
        )


def _keyboard(statuses: dict[str, bool], settings: Settings):
    return keyboards.proc_menu(statuses, node_as_unit=settings.node_script is not None)


def _held(context) -> frozenset[str]:
    return frozenset(statestore.supervisor_state(context.bot_data).held)


async def on_proc_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle the start, stop, restart and refresh buttons."""
    query = update.callback_query
    if query is None or query.data is None:
        return
    await query.answer()

    parts = query.data.split(":")
    action = parts[1] if len(parts) > 1 else ""
    settings = get_state(context).settings

    if action == keyboards.CANCEL:
        await guards.edit(query, context, "Cancelled.")
        return

    if action == "refresh":
        statuses = await _statuses()
        await guards.edit(
            query,
            context,
            _status_message(statuses, settings, _held(context)),
            reply_markup=_keyboard(statuses, settings),
        )
        return

    software = parts[2] if len(parts) > 2 else ""
    as_unit = settings.node_script is not None
    if as_unit and software in SCRIPT_LAUNCHED:
        # A button from before the launch script was configured.
        statuses = await _statuses()
        await guards.edit(
            query,
            context,
            f"{constants.ORANGE_CIRCLE} monerod and p2pool now start and stop "
            f"together. Nothing was changed; use the buttons below.\n\n"
            f"{_status_message(statuses, settings, _held(context))}",
            reply_markup=_keyboard(statuses, settings),
        )
        return
    is_node = as_unit and software == keyboards.NODE
    if software not in MANAGED and not is_node:
        await guards.edit(query, context, f"Unknown process: {formatting.esc(software)}")
        return

    window = maintenance.get(context.bot_data)
    if window.busy:
        await guards.send(update, context, maintenance.busy_message(window))
        return

    async with window.hold(
        f"{action} of {software}", maintenance.quiet_secs_for(settings)
    ):
        # Record intent before acting, so the supervisor cannot restart a
        # process in the gap between the kill and this handler returning.
        if is_node:
            note = (
                "Starting monerod…"
                if action == "start"
                else "Stopping monerod and p2pool cleanly. This can take a few "
                "minutes while monerod saves the blockchain…"
            )
            await guards.edit(query, context, note)
            outcome = await asyncio.to_thread(_apply_node, settings, action)
        else:
            _record_intent(context, action, software)
            await guards.edit(query, context, f"Working on {formatting.esc(software)}…")
            outcome = await asyncio.to_thread(_apply, settings, action, software)

    statuses = await _statuses()
    await guards.edit(
        query,
        context,
        f"{outcome}\n\n{_status_message(statuses, settings, _held(context))}",
        reply_markup=_keyboard(statuses, settings),
    )


def _record_intent(context, action: str, software: str) -> None:
    """Tell the supervisor whether this process should be running.

    Stop holds it, so auto-restart leaves it alone. Start and restart release
    it. Both survive a bot restart via the state file.
    """
    supervisor = statestore.supervisor_state(context.bot_data)
    if action == "stop":
        supervisor.hold(software)
    elif action in {"start", "restart"}:
        supervisor.release(software)
    else:
        return
    statestore.save_state(context.bot_data)


def _apply_node(settings: Settings, action: str) -> str:
    """Start, stop or restart monerod and p2pool together. Blocking."""
    if action not in {"start", "stop", "restart"}:
        return f"Unknown action: {formatting.esc(action)}"
    problem = ""
    if action != "start":
        problem = node.stop(settings.node_script)
    if not problem and action != "stop":
        problem = node.start(settings.node_script)
    if problem:
        return f"{constants.RED_CIRCLE} {formatting.esc(problem)}"
    if action == "stop":
        return f"{constants.GREEN_CIRCLE} monerod and p2pool stopped cleanly."
    return f"{constants.GREEN_CIRCLE} monerod is running. p2pool starts once it is synced."


def _apply(settings: Settings, action: str, software: str) -> str:
    """Run one process action. Blocking; called in a worker thread."""
    if action == "stop":
        ok = processes.kill_program(_image_name(software))
        return _outcome(ok, software, "stopped", "could not be stopped")

    if action == "start":
        return _start(settings, software)

    if action == "restart":
        if not processes.kill_program(_image_name(software)):
            return (
                f"{constants.RED_CIRCLE} <b>{formatting.esc(software)}</b> could not "
                f"be stopped; it was not restarted."
            )
        return _start(settings, software)

    return f"Unknown action: {formatting.esc(action)}"


def _start(settings: Settings, software: str) -> str:
    if software in SCRIPT_LAUNCHED:
        script = _launch_script(settings)
        if script is None:
            return (
                f"{constants.ORANGE_CIRCLE} No launch script configured, so "
                f"<b>{formatting.esc(software)}</b> cannot be started from here."
            )
        ok = processes.run_powershell_script(script)
        return _outcome(
            ok,
            "p2pool/monerod launch script",
            "started",
            "did not start",
        )

    paths = settings.software.get(software)
    if paths is None:
        return (
            f"{constants.RED_CIRCLE} <b>{formatting.esc(software)}</b> has no "
            f"configured folder; check your updater config."
        )
    ok = processes.start_program(paths.executable)
    return _outcome(ok, software, "started", "did not start (already running?)")


def _outcome(ok: bool, subject: str, good: str, bad: str) -> str:
    circle = constants.GREEN_CIRCLE if ok else constants.RED_CIRCLE
    verb = good if ok else bad
    return f"{circle} <b>{formatting.esc(subject)}</b> {verb}."
