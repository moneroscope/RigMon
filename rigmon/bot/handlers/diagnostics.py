"""/health, /debug and /log.

They answer "what is going on" without needing access to the
machine. Every failure path elsewhere ends with "check bot_log.log", which
until now meant getting onto the rig.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from pathlib import Path

from telegram import Update
from telegram.ext import ContextTypes

from rigmon import constants
from rigmon.bot import formatting, guards, keyboards, statestore
from rigmon.bot.handlers import processes as proc_handlers
from rigmon.bot.handlers import status as status_handlers
from rigmon.bot.state import get_state
from rigmon.infra.redact import scrub
from rigmon.services import health, proxy_api, sensors, temperature

logger = logging.getLogger(__name__)

DEFAULT_LOG_LINES = 30
MAX_LOG_LINES = 100
# Read at most this much of the tail; log lines are short.
LOG_TAIL_BYTES = 128 * 1024

# The log is masked as it is written (infra/redact.py). It is masked again on
# the way to Telegram, for lines written before 5.16.1, with two broader rules
# that would garble ordinary messages in the file but are right for the chat.
_REDACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)bearer\s+\S+"), "Bearer <redacted>"),
    (re.compile(r"(?i)(token|password|secret)\s*[=:]\s*\S+"), r"\1=<redacted>"),
)


def redact(text: str) -> str:
    """Mask anything credential-shaped in text bound for the chat."""
    text = scrub(text)
    for pattern, replacement in _REDACTIONS:
        text = pattern.sub(replacement, text)
    return text


async def health_check(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/health — one verdict across every subsystem."""
    await guards.reply(
        update,
        context,
        await health_content(context),
        reply_markup=keyboards.refresh_button(HEALTH_VIEW),
    )


HEALTH_VIEW = "health"


async def health_content(context: ContextTypes.DEFAULT_TYPE) -> list[str]:
    """Ready-to-send messages for /health. Shared with Refresh."""
    state = get_state(context)
    settings = state.settings

    summary, info, statuses, metrics, temps = await asyncio.gather(
        proxy_api.fetch_summary(state),
        proxy_api.fetch_node_info(state),
        proc_handlers._statuses(),
        status_handlers._system_metrics(),
        asyncio.to_thread(temperature.read_all, settings),
    )
    _uptime, free_disk = metrics

    report = health.HealthReport()
    report.checks.append(health.check_proxy(summary))
    report.checks.append(health.check_node(info))
    report.checks.append(
        health.check_processes(statuses, set(settings.software))
    )
    report.checks.append(health.check_temperature(temps.cpu_celsius, settings.alerts))
    report.checks.append(health.check_vrm(temps.vrm_celsius, settings.alerts))
    report.checks.append(health.check_disk(free_disk, settings.alerts.disk_warn_gib))
    report.checks.append(
        health.check_api_exposure(state.api_closed, settings.node_url)
    )
    guard = context.bot_data.get("poolguard_state")
    report.checks.append(
        health.check_pool_guard(
            enabled=settings.pool_guard, changed=guard.changed if guard else None
        )
    )
    beat = context.bot_data.get("heartbeat_state")
    report.checks.append(
        health.check_heartbeat(
            configured=bool(getattr(settings, "heartbeat_url", "")),
            last_ok_age_secs=(
                time.time() - beat.last_ok_at if beat and beat.last_ok_at else None
            ),
            last_error=beat.last_error if beat else "",
            failures_in_a_row=beat.failures_in_a_row if beat else 0,
        )
    )

    return formatting.health_messages(report)


def _tail_lines(path: Path, count: int) -> list[str]:
    """Read the last ``count`` lines without loading the whole file."""
    with open(path, "rb") as handle:
        handle.seek(0, 2)
        start = max(0, handle.tell() - LOG_TAIL_BYTES)
        handle.seek(start)
        chunk = handle.read()
    lines = chunk.decode("utf-8", errors="replace").splitlines()
    if start > 0 and lines:
        lines = lines[1:]  # the seek may have landed mid-line
    return lines[-count:]


async def _log_body(settings, count: int) -> list[str]:
    """Render the log tail as ready-to-send chunks.

    Returns a list because a <pre> block must be closed within each message.
    """
    log_file = settings.home / "bot_log.log"
    if not log_file.is_file():
        return [f"No log file at {formatting.esc(log_file)}."]

    try:
        lines = await asyncio.to_thread(_tail_lines, log_file, count)
    except OSError as exc:
        return [f"Could not read the log: {formatting.esc(exc)}"]

    if not lines:
        return ["The log is empty."]

    body = redact("\n".join(lines))
    # Each chunk gets its own <pre>: wrapping the whole body first and
    # splitting afterwards leaves an unclosed tag in one chunk and an orphan
    # closing tag in the next, which Telegram rejects.
    return formatting.split_preformatted(
        body, header=formatting.title(f"Log (last {len(lines)} lines)")
    )


async def show_log(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/log [n] — hidden shortcut; the menu route is /debug."""
    settings = get_state(context).settings
    count = DEFAULT_LOG_LINES
    if context.args:
        try:
            count = max(1, min(MAX_LOG_LINES, int(context.args[0])))
        except ValueError:
            await guards.send(update, context, f"Usage: /log [1-{MAX_LOG_LINES}]")
            return
    await guards.send(update, context, await _log_body(settings, count))


async def _sensors_body(settings) -> str:
    """Render the sensor report. Shown by the debug menu.

    Clears any latched load failure first, so adding the DLLs and re-running
    works without restarting the bot.
    """
    await asyncio.to_thread(sensors.reset)
    temps = await asyncio.to_thread(temperature.read_all, settings)
    readings = await asyncio.to_thread(sensors.list_sensors)

    header = formatting.title("Temperature")
    header += formatting.field("Library", sensors.library_name() or "not loaded")
    header += formatting.field("CPU", str(temps.cpu) if temps.cpu else "unavailable")
    header += formatting.field(
        "VRM", str(temps.vrm) if temps.vrm else "no sensor on this board"
    )
    header += "\n\n"

    if not readings:
        message = header + formatting.title("Monitoring library unavailable")
        message += "\n\nWhat the loader found:"
        for note in sensors.diagnostics() or ["no diagnostics recorded"]:
            message += f"\n{constants.BULLET} {formatting.esc(note)}"
        message += (
            "\n\n<b>Most common causes:</b>"
            f"\n{constants.BULLET} The DLL is blocked by Windows. Run "
            f"<code>Get-ChildItem .\\sensors -Recurse -Filter *.dll | "
            f"Unblock-File</code>."
            f"\n{constants.BULLET} Only some DLLs were copied. "
            f"LibreHardwareMonitorLib needs HidSharp.dll and, since 0.9.6, "
            f"System.IO.Ports.dll and System.Management.dll."
            f"\n{constants.BULLET} Wrong .NET target. Use the <code>net472</code> build."
            f"\n{constants.BULLET} The bot is not running elevated."
            f"\n\nDLLs go in <code>{formatting.esc(settings.sensor_library_folder)}</code>; "
            f"its README.txt has the exact steps."
            "\n\nRun <code>python -m rigmon.diagnose</code> on the rig for the full "
            "picture."
        )
        return message

    message = header + formatting.title("Library sensors")
    message += formatting.field("Library", sensors.library_name() or "unknown")
    message += formatting.field("Folder", settings.sensor_library_folder)

    scored = await asyncio.to_thread(sensors.temperature_report)
    if scored:
        message += "\n\n<b>Temperature candidates, best first</b>"
        for index, (_hardware, name, value, score, reason) in enumerate(scored):
            shown = "N/A" if value is None else f"{value:.1f}"
            mark = " <-- selected" if index == 0 and score > 0 else ""
            message += (
                f"\n<b>{formatting.esc(name)}</b>: {shown} "
                f"<i>({formatting.esc(reason)}, score {score})</i>{formatting.esc(mark)}"
            )

    others = [row for row in readings if "(Temperature)" not in row[1]]
    if others:
        message += "\n\n<b>Other sensors</b>"
        for hardware, name, value in others[:30]:
            shown = "N/A" if value is None else value
            message += (
                f"\n{formatting.esc(hardware)} / {formatting.esc(name)}: "
                f"{formatting.esc(shown)}"
            )

    message += (
        "\n\nSelection is automatic and vendor-neutral. Override it only if the "
        "chosen sensor is wrong, via [Temperature] CpuSensorNames in config.ini."
    )
    return message


# --- /debug menu ------------------------------------------------------------
# Things you touch rarely, behind one menu. /log also takes a line count.


def _debug_body() -> str:
    message = formatting.title("Debug")
    message += (
        f"\n\n{constants.BULLET} <b>Recent log</b> — last {DEFAULT_LOG_LINES} lines, "
        f"credentials masked"
        f"\n{constants.BULLET} <b>Sensors</b> — every temperature candidate with its "
        f"score"
        f"\n{constants.BULLET} <b>Reset saved state</b> — forget which miners "
        f"were online and which alerts were sent"
        f"\n\nFor a deeper look, run <code>python -m rigmon.diagnose</code> on the rig."
    )
    return message


async def debug_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/debug — diagnostics menu."""
    if update.effective_chat is not None:
        await guards.reply(update, context, _debug_body(), reply_markup=keyboards.debug_menu()
        )


async def on_debug_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Route the debug menu."""
    query = update.callback_query
    if query is None or query.data is None:
        return
    in_time = await guards.acknowledge(query)

    action = query.data.split(":")[1] if ":" in query.data else ""

    if action == keyboards.CANCEL:
        await guards.edit(query, context, "Closed.")
        return

    if not in_time:
        await guards.reject_late_press(update, context)
        return

    if action == "menu":
        await guards.edit(query, context, _debug_body(), reply_markup=keyboards.debug_menu()
        )
        return

    if action == "log":
        settings = get_state(context).settings
        body = await _log_body(settings, DEFAULT_LOG_LINES)
        await guards.edit(query, context, body, reply_markup=keyboards.debug_menu()
        )
        return

    if action == "sensors":
        await guards.edit(query, context, "Reading sensors…")
        body = await _sensors_body(get_state(context).settings)
        await guards.edit(query, context, body, reply_markup=keyboards.debug_menu()
        )
        return

    if action == "askreset":
        await guards.edit(query, context,
            "Clear saved watcher and alarm state?\n\n"
            "Miner up/down tracking and alarm levels start fresh on the next "
            "check. Nothing else is affected.",
            reply_markup=keyboards.debug_reset_confirm(),
        )
        return

    if action == "reset":
        statestore.reset_state(context.bot_data)
        await guards.edit(query, context, f"{constants.GREEN_CIRCLE} Saved state cleared.", reply_markup=keyboards.debug_menu(),
        )
