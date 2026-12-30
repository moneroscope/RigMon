"""/updater — install the latest mining software, or roll back the last update.

Two flows, one menu. Selecting a package looks the release up on GitHub and
shows the exact version, release file and checksum status *before* anything is
downloaded, so the confirmation names what it will install rather than asking
you to approve an unspecified "latest".

Rollback is a button on the same menu, shown only when a stored previous
version exists. It used to be reachable only via a hidden /rollback command,
which is not much of a recovery path if you have to already know it is there.

The download-extract-restart chain runs in a worker thread; it used to run
inside the coroutine and froze the bot for minutes.
"""

from __future__ import annotations

import asyncio
import logging

from telegram import Update
from telegram.ext import ContextTypes

from rigmon import constants
from rigmon.bot import formatting, guards, keyboards, maintenance, statestore
from rigmon.bot.state import get_state
from rigmon.services import node, processes, updater
from rigmon.settings import Settings

logger = logging.getLogger(__name__)

# Which processes must be stopped before updating each package, and which are
# restarted afterwards. Ordering matters: dependents go down first, up last.
DEPENDENCIES: dict[str, tuple[str, ...]] = {
    "p2pool": ("p2pool", "monerod"),
    "monerod": ("xmrig", "xmrig-proxy", "p2pool", "monerod"),
    "xmrig": ("xmrig",),
    "xmrig-proxy": ("xmrig-proxy",),
}

_KILLERS = {
    "p2pool": processes.kill_p2pool,
    "monerod": processes.kill_monerod,
    "xmrig": processes.kill_xmrig,
    "xmrig-proxy": processes.kill_xmrig_proxy,
}


# --- Menu -------------------------------------------------------------------

def _restorable(settings: Settings) -> tuple[str, ...]:
    return tuple(
        name for name, paths in settings.software.items() if updater.has_backup(paths)
    )


def _menu_content(settings: Settings):
    """Body and keyboard for the updater menu, shared by command and callback."""
    available = tuple(name for name in keyboards.UPDATABLE if name in settings.software)
    if not available:
        return (
            "No software is configured. Check config_updater_"
            f"{settings.environment.lower()}.ini.",
            None,
        )

    restorable = _restorable(settings)

    message = formatting.headline("Software Updater")
    message += (
        "\n\nPick a package. The next screen shows the exact version from "
        "GitHub before anything is downloaded."
    )
    message += "\n\nStopped and restarted by each update:"
    for name in available:
        affected = ", ".join(DEPENDENCIES.get(name, ()))
        message += (
            f"\n{constants.BULLET} <b>{formatting.esc(name)}</b> "
            f"{constants.RIGHTWARDS_ARROW} {formatting.esc(affected)}"
        )
    if restorable:
        message += (
            f"\n\nA previous version is stored for "
            f"{formatting.esc(', '.join(restorable))}, so <b>Roll back</b> below "
            f"can undo an update."
        )
    if not settings.require_checksum:
        message += (
            f"\n\n{constants.RED_CIRCLE} Checksum verification is disabled "
            "([Updater] RequireChecksum)."
        )
    return message, keyboards.updater_menu(available, restorable)


async def updater_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/updater — pick a package to update, or roll one back."""
    body, markup = _menu_content(get_state(context).settings)
    await guards.reply(update, context, body, reply_markup=markup)


# --- Update flow ------------------------------------------------------------

async def on_updater_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Route the updater menu, version screen and execution."""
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

    if action == "menu":
        body, markup = _menu_content(settings)
        await guards.edit(query, context, body, reply_markup=markup)
        return

    if action == "rollback":
        body, markup = _rollback_content(settings)
        await guards.edit(query, context, body, reply_markup=markup)
        return

    software = parts[2] if len(parts) > 2 else ""
    if software not in settings.software:
        await guards.edit(query, context, f"Unknown package: {formatting.esc(software)}")
        return

    if action == "select":
        await _show_version(query, context, settings, software)
        return

    if action == "run":
        window = maintenance.get(context.bot_data)
        if window.busy:
            # A separate message, not an edit: the running action owns this
            # one and will put its result here.
            await guards.send(update, context, maintenance.busy_message(window))
            return
        async with window.hold(
            f"update of {software}", maintenance.quiet_secs_for(settings)
        ):
            await guards.edit(query, context, _stopping(settings, software))
            result_message = await asyncio.to_thread(_run_update, settings, software)
            _release_restarted(context, software)
        await guards.edit(query, context, result_message)


async def _show_version(query, context, settings: Settings, software: str) -> None:
    """Resolve the release and show exactly what is about to be installed."""
    await guards.edit(
        query, context, f"Checking GitHub for the latest {formatting.esc(software)}…"
    )

    paths = settings.software[software]
    asset, current = await asyncio.gather(
        asyncio.to_thread(updater.peek_latest, paths),
        asyncio.to_thread(updater.installed_version, paths),
    )

    if asset is None:
        reason = updater.last_error(software) or "see bot_log.log for details"
        available = tuple(n for n in keyboards.UPDATABLE if n in settings.software)
        await guards.edit(
            query,
            context,
            f"{constants.RED_CIRCLE} Could not resolve the latest "
            f"<b>{formatting.esc(software)}</b> release.\n\n"
            f"{formatting.esc(reason)}",
            reply_markup=keyboards.updater_menu(available, _restorable(settings)),
        )
        return

    affected = ", ".join(DEPENDENCIES.get(software, ()))
    message = formatting.headline(f"Update {software}?")

    message += formatting.field("Latest version", asset.version or "unknown")
    message += formatting.field("Release file", asset.name)
    if current:
        message += formatting.field("Installed", current)
    if updater.same_version(current, asset.version):
        message += (
            f"\n\n{constants.GREEN_CIRCLE} This version is already installed. "
            f"Updating reinstalls it."
        )
    message += formatting.field(
        "Checksum",
        "published, will be verified"
        if asset.expected_sha256
        else "not published by this release",
    )
    if not asset.expected_sha256 and settings.require_checksum:
        message += (
            f"\n\n{constants.RED_CIRCLE} No checksum is published and "
            f"[Updater] RequireChecksum is True, so this install will be "
            f"refused. Set it to False to proceed anyway."
        )
    message += (
        f"\n\nStopped and restarted: {formatting.esc(affected)}. "
        f"Mining pauses for the duration."
    )
    message += "\nThe current binary is kept, so this can be rolled back."

    await guards.edit(
        query,
        context,
        message,
        reply_markup=keyboards.updater_confirm(software, asset.version),
    )


def _stopping(settings: Settings, software: str) -> str:
    if settings.node_script and software in node.PROGRAMS:
        return (
            "Stopping monerod and p2pool cleanly. This can take a few minutes "
            "while monerod saves the blockchain…"
        )
    return f"Stopping {formatting.esc(software)}…"


def _stop_for(settings: Settings, software: str) -> str:
    """Stop everything this package needs stopped. Returns "" or why it failed.

    A supervised node goes first: it is the slow one, and the only one that can
    refuse, so giving up there leaves the miners running.
    """
    names = DEPENDENCIES.get(software, (software,))
    script = settings.node_script
    node_stopped = False
    if script and set(names) & set(node.PROGRAMS):
        problem = node.stop(script)
        if problem:
            return f"{constants.RED_CIRCLE} {formatting.esc(problem)}"
        node_stopped = True
        names = tuple(name for name in names if name not in node.PROGRAMS)

    for name in names:
        killer = _KILLERS.get(name)
        if killer and not killer():
            message = f"{constants.RED_CIRCLE} Could not stop <b>{formatting.esc(name)}</b>."
            if node_stopped:
                problem = node.start(script)
                message += formatting.esc(
                    f" monerod and p2pool were not started again: {problem}"
                    if problem
                    else " monerod was started again."
                )
            return message
    return ""


def _run_update(settings: Settings, software: str) -> str:
    """Stop dependents, install, restart. Blocking; runs in a worker thread."""
    problem = _stop_for(settings, software)
    if problem:
        return f"{problem}\n\nUpdate aborted; nothing was installed."

    result = updater.install(
        settings.software[software], require_checksum=settings.require_checksum
    )
    restart_note = _restart_after(settings, software)

    if not result.success:
        return (
            f"{constants.RED_CIRCLE} <b>{formatting.esc(software)}</b> update failed: "
            f"{formatting.esc(result.detail)}{restart_note}"
        )

    version_text = f" ({formatting.esc(result.version)})" if result.version else ""
    return (
        f"{constants.GREEN_CIRCLE} <b>{formatting.esc(software)}</b>{version_text} "
        f"updated successfully.{restart_note}"
        f"\n\n<i>If the new build misbehaves, /updater has a Roll back button.</i>"
    )


def _restart_after(settings: Settings, software: str) -> str:
    """Relaunch whatever the update stopped. Returns a status suffix."""
    notes: list[str] = []
    node_started = False

    if software in node.PROGRAMS and settings.node_script:
        problem = node.start(settings.node_script)
        if problem:
            notes.append(f"monerod and p2pool did not start: {problem.rstrip('.')}")
        else:
            node_started = True
    elif software in node.PROGRAMS:
        paths = settings.software.get("p2pool")
        script = paths.launch_script if paths else None
        if script is None:
            notes.append("no launch script configured; start p2pool/monerod manually")
        elif not processes.run_powershell_script(script):
            notes.append("the p2pool/monerod launch script did not start")

    for name in ("xmrig-proxy", "xmrig"):
        if name in DEPENDENCIES.get(software, ()) and name in settings.software:
            if not processes.start_program(settings.software[name].executable):
                notes.append(f"{name} did not restart")

    if not notes:
        if node_started:
            return "\n\nmonerod is running. p2pool starts once it is synced."
        return "\n\nAll stopped processes were restarted."
    return "\n\n" + constants.ORANGE_CIRCLE + " " + formatting.esc("; ".join(notes)) + "."


# --- Rollback ---------------------------------------------------------------

def _rollback_content(settings: Settings):
    """Body and keyboard for the rollback screen."""
    restorable = {
        name: updater.backup_age_secs(paths)
        for name, paths in settings.software.items()
        if updater.has_backup(paths)
    }
    if not restorable:
        return (
            "No previous versions are stored. A backup is kept the first time "
            "each package is updated through /updater.",
            None,
        )

    message = formatting.headline("Roll back")
    message += "\n\nStored previous versions:"
    for name, age in restorable.items():
        when = formatting.ago(age) if age is not None else "unknown age"
        message += (
            f"\n{constants.BULLET} <b>{formatting.esc(name)}</b> "
            f"({formatting.esc(when)})"
        )
    message += (
        "\n\nRolling back stops the process, restores the previous binary and "
        "restarts it. The backup is left in place, so rolling back twice does "
        "nothing further."
    )
    return message, keyboards.rollback_menu(tuple(restorable))


async def rollback_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/rollback — hidden shortcut; the button lives on /updater."""
    body, markup = _rollback_content(get_state(context).settings)
    await guards.reply(update, context, body, reply_markup=markup)


async def on_rollback_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle rollback selection and confirmation."""
    query = update.callback_query
    if query is None or query.data is None:
        return
    await query.answer()

    parts = query.data.split(":")
    action = parts[1] if len(parts) > 1 else ""
    if action == keyboards.CANCEL:
        await guards.edit(query, context, "Cancelled.")
        return

    software = parts[2] if len(parts) > 2 else ""
    settings = get_state(context).settings
    if software not in settings.software:
        await guards.edit(query, context, f"Unknown package: {formatting.esc(software)}")
        return

    if action == "select":
        age = updater.backup_age_secs(settings.software[software])
        when = formatting.ago(age) if age is not None else "unknown age"
        await guards.edit(
            query,
            context,
            f"Roll <b>{formatting.esc(software)}</b> back to the version stored "
            f"{formatting.esc(when)}?\n\n"
            f"It will be stopped and restarted.",
            reply_markup=keyboards.rollback_confirm(software),
        )
        return

    if action == "run":
        window = maintenance.get(context.bot_data)
        if window.busy:
            await guards.send(update, context, maintenance.busy_message(window))
            return
        async with window.hold(
            f"rollback of {software}", maintenance.quiet_secs_for(settings)
        ):
            await guards.edit(
                query,
                context,
                f"Rolling {formatting.esc(software)} back…\n{_stopping(settings, software)}",
            )
            result_message = await asyncio.to_thread(_run_rollback, settings, software)
            _release_restarted(context, software)
        await guards.edit(query, context, result_message)


def _release_restarted(context, software: str) -> None:
    """An update restarts its dependents on purpose; supervise them again.

    Without this, an xmrig you once stopped through /proc and then updated
    would stay excluded from auto-restart indefinitely.
    """
    supervisor = statestore.supervisor_state(context.bot_data)
    changed = False
    for name in DEPENDENCIES.get(software, (software,)):
        if name in supervisor.held:
            supervisor.release(name)
            changed = True
    if changed:
        statestore.save_state(context.bot_data)


def _run_rollback(settings: Settings, software: str) -> str:
    """Stop, restore, restart. Blocking; runs in a worker thread."""
    problem = _stop_for(settings, software)
    if problem:
        return f"{problem}\n\nRollback aborted; nothing was restored."

    result = updater.rollback(settings.software[software])
    restart_note = _restart_after(settings, software)

    if not result.success:
        return (
            f"{constants.RED_CIRCLE} Rollback of <b>{formatting.esc(software)}</b> "
            f"failed: {formatting.esc(result.detail)}{restart_note}"
        )
    return (
        f"{constants.GREEN_CIRCLE} <b>{formatting.esc(software)}</b> "
        f"{formatting.esc(result.detail)}.{restart_note}"
    )
