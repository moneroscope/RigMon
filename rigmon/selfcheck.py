"""Offline self-check: ``python -m rigmon.selfcheck``.

Verifies everything the bot depends on *without* starting it and without
needing a chat to talk to. Useful on a VM, or on the rig before the first real
run.

What it covers:

* config loads and validates
* the Telegram token is accepted by the API (a ``getMe`` call — no chat needed)
* the xmrig-proxy and monerod endpoints answer
* the hardware monitoring library loads and reports a temperature
* the configured mining processes are running
* the updater paths exist and GitHub is reachable

Nothing here sends a message or polls for updates, so it is safe to run while
the real bot is running. Add ``--offline`` to skip every network call.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

# Result labels. Named PASS/FAIL so the output columns line up.
PASS = "PASS"  # noqa: S105 - a label, not a credential
FAIL = "FAIL"
WARN = "WARN"
SKIP = "SKIP"

_results: list[tuple[str, str, str]] = []


def _record(status: str, name: str, detail: str = "") -> None:
    _results.append((status, name, detail))
    line = f"  [{status}] {name}"
    if detail:
        line += f"\n         {detail}"
    print(line, flush=True)


def _heading(text: str) -> None:
    print(f"\n{text}\n{'-' * len(text)}", flush=True)


# --- Checks -----------------------------------------------------------------

def check_config():
    """Load and validate configuration. Returns Settings, or None."""
    _heading("Configuration")
    try:
        from rigmon.settings import ConfigError, load

        settings = load()
    except ConfigError as exc:
        _record(FAIL, "config loads", str(exc))
        return None
    except Exception as exc:
        _record(FAIL, "config loads", f"{type(exc).__name__}: {exc}")
        return None

    _record(PASS, "config loads", f"environment {settings.environment}")
    _record(PASS, "telegram id", str(settings.telegram_id))
    _record(PASS, "node url", settings.node_url)

    if settings.node_url.startswith("http://") and "127.0.0.1" not in settings.node_url:
        _record(
            WARN,
            "node url uses plain HTTP",
            "the bearer token is sent in cleartext whenever the API is open",
        )

    if settings.software:
        _record(PASS, "updater packages", ", ".join(settings.software))
    else:
        _record(WARN, "updater packages", "none configured; /updater will be empty")

    if not settings.moneroocean_miners:
        _record(WARN, "moneroocean miners", "none listed; /earnings shows wallet totals only")

    alerts = settings.alerts
    _record(
        PASS,
        "alert thresholds",
        f"warn {alerts.temp_warn_c}C, clear {alerts.temp_clear_c}C, "
        f"critical {alerts.temp_critical_c}C ({alerts.temp_critical_action})",
    )
    if alerts.temp_critical_c >= 95:
        _record(
            WARN,
            "critical threshold looks high",
            "most CPUs throttle at 90-100C; an alarm above Tjmax can never fire",
        )
    return settings


def check_paths(settings) -> None:
    """Do the configured folders actually exist?"""
    _heading("Paths")
    _record(
        PASS if settings.home.is_dir() else FAIL, "home folder", str(settings.home)
    )

    folder = settings.sensor_library_folder
    _record(
        PASS if folder.is_dir() else WARN,
        "sensor library folder",
        str(folder) if folder.is_dir() else f"{folder} does not exist yet",
    )

    for name, paths in settings.software.items():
        missing = [
            str(path)
            for path in (paths.main_folder, paths.versions_folder)
            if not path.is_dir()
        ]
        if missing:
            _record(WARN, f"{name} folders", "missing: " + ", ".join(missing))
        elif paths.executable.is_file():
            _record(PASS, f"{name} executable", str(paths.executable))
        else:
            _record(WARN, f"{name} executable", f"{paths.executable} not found")


def check_sensors(settings) -> None:
    """Check every temperature source, then take a reading through the chain."""
    _heading("Temperature")
    from rigmon.services import processes, sensors, temperature

    sensors.configure(
        settings.sensor_library_folder,
        auto_unblock=getattr(settings, "auto_unblock_sensor_dlls", True),
    )
    sensors.reset()

    library = sensors.library_name()
    if library:
        _record(PASS, "monitoring library", library)
    else:
        _record(FAIL, "monitoring library", "none loaded")
        for note in sensors.diagnostics():
            print(f"         {note}", flush=True)

    if sensors.library_name() == "OpenHardwareMonitor":
        _record(
            WARN,
            "library is unmaintained",
            "no release since 2020; misreports Zen 3+ and Alder Lake+",
        )

    if processes.IS_WINDOWS and not _pawnio_installed():
        _record(
            WARN,
            "PawnIO not installed",
            "recent LibreHardwareMonitor reads CPU sensors through PawnIO and "
            "returns null for everything without it. Run "
            "LibreHardwareMonitor.exe once as administrator and accept the "
            "install prompt.",
        )

    temps = temperature.read_all(settings)
    if temps.cpu is None:
        _record(FAIL, "cpu temperature", "no reading")
        print("\n         Run: python -m rigmon.diagnose", flush=True)
        return

    _record(PASS, "cpu temperature", str(temps.cpu))
    if temps.cpu.celsius >= settings.alerts.temp_warn_c:
        _record(WARN, "cpu above the warning threshold", f"{temps.cpu.celsius}C")

    if temps.vrm is None:
        _record(
            WARN,
            "vrm temperature",
            "no VRM sensor found. Many boards have none; if yours does, check "
            "that motherboard monitoring is enabled: Sensors in /debug.",
        )
    else:
        _record(PASS, "vrm temperature", str(temps.vrm))
        if temps.vrm.celsius >= settings.alerts.vrm_warn_c:
            _record(WARN, "vrm above the warning threshold", f"{temps.vrm.celsius}C")

    sensors.close()


def check_processes(settings) -> None:
    """Which mining processes are running?"""
    _heading("Processes")
    from rigmon.services import processes

    instances = _running_bot_instances()
    if len(instances) > 1:
        _record(
            FAIL,
            "multiple bot instances",
            "Telegram allows one getUpdates consumer per token; a second "
            "instance makes commands intermittently unanswered. PIDs: "
            + ", ".join(str(pid) for pid, _ in instances),
        )
        for pid, cmdline in instances:
            print(f"         {pid}: {cmdline}", flush=True)
    elif instances:
        _record(PASS, "bot instances", f"one other running (pid {instances[0][0]})")
    else:
        _record(PASS, "bot instances", "no other instance running")

    if not processes.IS_WINDOWS:
        _record(SKIP, "mining process control", "not Windows")
        return

    for name in ("p2pool", "monerod", "xmrig", "xmrig-proxy"):
        running = processes.is_process_running(f"{name}.exe")
        _record(PASS if running else WARN, name, "running" if running else "stopped")

    if processes.is_process_running("xmrig.exe"):
        _record(
            WARN,
            "xmrig is running now",
            "start the bot BEFORE xmrig so it can claim WinRing0 and let xmrig "
            "apply the MSR mod",
        )


def _pawnio_installed() -> bool:
    """Whether the PawnIO kernel driver service exists."""
    import subprocess

    try:
        result = subprocess.run(
            ["sc", "query", "PawnIO"], capture_output=True, text=True, timeout=10
        )
    except (OSError, subprocess.SubprocessError):
        return True  # cannot tell; do not cry wolf
    return result.returncode == 0


def _running_bot_instances() -> list[tuple[int, str]]:
    """Find other Python processes that look like a RigMon bot.

    Catches the classic failure: an old main.py still running from a startup
    shortcut or a scheduled task, quietly stealing every other update.
    """
    import os

    import psutil

    ours = os.getpid()
    found: list[tuple[int, str]] = []
    for process in psutil.process_iter(attrs=["pid", "name", "cmdline"]):
        try:
            info = process.info
            if info["pid"] == ours:
                continue
            if "python" not in (info["name"] or "").lower():
                continue
            cmdline = " ".join(info["cmdline"] or [])
            lowered = cmdline.lower()
            # Match the new entry point and the old one it replaced.
            if "rigmon" in lowered or "main.py" in lowered:
                if "selfcheck" in lowered or "diagnose" in lowered:
                    continue
                found.append((info["pid"], cmdline))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return found


async def check_telegram(settings) -> None:
    """Verify the token without needing a chat.

    ``getMe`` authenticates and returns the bot's own identity. It sends no
    message, so this is safe to run while the real bot is polling.
    """
    _heading("Telegram")
    try:
        from telegram import Bot
        from telegram.error import InvalidToken, TelegramError

        bot = Bot(token=settings.telegram_token)
        async with bot:
            me = await bot.get_me()
        _record(PASS, "token accepted", f"@{me.username} (id {me.id})")
    except InvalidToken:
        _record(FAIL, "token rejected", "check the token for this environment")
    except TelegramError as exc:
        _record(FAIL, "telegram unreachable", str(exc))
    except Exception as exc:
        _record(FAIL, "telegram check failed", f"{type(exc).__name__}: {exc}")


async def check_api(settings) -> None:
    """Can we reach xmrig-proxy and monerod?"""
    _heading("Mining API")
    from rigmon.infra import http
    from rigmon.services import proxy_api

    state = proxy_api.RigState(settings=settings, api_closed=True)

    detected = await proxy_api.detect_api_closed(state)
    if detected is None:
        _record(FAIL, "xmrig-proxy config endpoint", "unreachable on both addresses")
    else:
        state.api_closed = detected
        _record(
            PASS,
            "xmrig-proxy reachable",
            f"API is {'closed (loopback)' if detected else 'OPEN to the internet'}",
        )
        if not detected:
            _record(WARN, "api is open", "anyone with the bearer token can rewrite pools")

    summary = await proxy_api.fetch_summary(state)
    if summary is None:
        _record(FAIL, "proxy summary", "no response")
    else:
        _record(
            PASS,
            "proxy summary",
            f"{summary.miners_now} miner(s), {round(summary.hashrate_1h, 2)} kH/s over 1h",
        )

    miners, workers = await proxy_api.fetch_miners_and_workers(state)
    if miners is None:
        _record(WARN, "miners endpoint", "no response")
    else:
        _record(PASS, "miners endpoint", f"{len(miners)} active, {len(workers or [])} known")

    info = await proxy_api.fetch_node_info(state)
    if info is None:
        _record(FAIL, "monerod", "unreachable")
    elif info.synchronized is False:
        _record(WARN, "monerod not synchronised", f"height {info.height}")
    else:
        _record(PASS, "monerod", f"height {info.height}")

    await http.aclose()


async def check_external(settings) -> None:
    """Price and pool APIs."""
    _heading("External services")
    from rigmon.infra import http
    from rigmon.services import moneroocean, price

    eur = await price.get_monero_price_eur()
    _record(PASS if eur else WARN, "xmr price", f"{eur} EUR" if eur else "no source answered")

    stats = await moneroocean.get_raw_stats(settings)
    if stats:
        _record(PASS, "moneroocean", f"{len(stats)} fields returned")
    else:
        _record(WARN, "moneroocean", "no data (wrong wallet, or no shares yet)")

    await http.aclose()


# --- Entry point ------------------------------------------------------------

def summarise() -> int:
    _heading("Summary")
    counts = {status: 0 for status in (PASS, WARN, FAIL, SKIP)}
    for status, _, _ in _results:
        counts[status] += 1

    print(
        f"  {counts[PASS]} passed, {counts[WARN]} warnings, "
        f"{counts[FAIL]} failed, {counts[SKIP]} skipped",
        flush=True,
    )

    failures = [name for status, name, _ in _results if status == FAIL]
    if failures:
        print("\n  Failed:", flush=True)
        for name in failures:
            print(f"    - {name}", flush=True)
        return 1

    if counts[WARN]:
        print("\n  Warnings are not necessarily problems on a test machine.", flush=True)
    return 0


async def run(offline: bool) -> int:
    print("RigMon self-check")
    print("=" * 17)
    print(f"Python {sys.version.split()[0]} on {sys.platform}")
    print(f"Working directory: {Path.cwd()}")

    settings = check_config()
    if settings is None:
        return summarise()

    check_paths(settings)
    check_sensors(settings)
    check_processes(settings)

    if offline:
        _heading("Network checks")
        _record(SKIP, "all network checks", "--offline was given")
    else:
        await check_telegram(settings)
        await check_api(settings)
        await check_external(settings)

    return summarise()


def main() -> int:
    parser = argparse.ArgumentParser(description="Check the bot's dependencies.")
    parser.add_argument(
        "--offline", action="store_true", help="skip every network call"
    )
    args = parser.parse_args()

    # Errors only: the check prints its own findings.
    import logging

    from rigmon.infra import logging as log_setup

    log_setup.setup(console=True, to_file=False, level=logging.ERROR)

    return asyncio.run(run(args.offline))


if __name__ == "__main__":
    raise SystemExit(main())
