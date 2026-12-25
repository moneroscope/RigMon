"""Standalone sensor diagnostic: ``python -m rigmon.diagnose``.

Run this on the rig when /sensors reports nothing. It checks each link in the
chain separately and prints the real error at every step, rather than the
single "unavailable" the bot can show in a chat message.

Needs no config file and does not start the bot.
"""

from __future__ import annotations

import os
import platform
import sys
from pathlib import Path


def _line(text: str = "") -> None:
    print(text, flush=True)


def _heading(text: str) -> None:
    _line()
    _line(text)
    _line("-" * len(text))


def check_environment() -> None:
    _heading("Environment")
    _line(f"Python      : {sys.version.split()[0]} ({platform.architecture()[0]})")
    _line(f"Platform    : {platform.platform()}")
    _line(f"Processor   : {platform.processor() or 'unknown'}")
    _line(f"CWD         : {Path.cwd()}")
    _line(f"RIGMON_HOME : {os.environ.get('RIGMON_HOME', '(not set)')}")

    if sys.platform != "win32":
        _line()
        _line("NOTE: not Windows. Hardware monitoring will not work here.")
        return

    try:
        import ctypes

        elevated = bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception as exc:
        elevated = False
        _line(f"Elevation   : could not determine ({exc})")
    else:
        _line(f"Elevated    : {'yes' if elevated else 'NO'}")
        if not elevated:
            _line()
            _line(
                "PROBLEM: reading CPU temperature requires administrator. "
                "Run the bot via the elevated shortcut."
            )


def check_pythonnet() -> bool:
    _heading("pythonnet")
    try:
        import clr  # noqa: F401  -- the import itself is the test
    except ImportError as exc:
        _line(f"NOT INSTALLED: {exc}")
        _line("Fix: .venv\\Scripts\\pip install pythonnet")
        return False

    _line("Imported OK")
    try:
        import clr_loader

        _line(f"clr_loader   : {clr_loader.__version__}")
    except Exception as exc:
        _line(f"clr_loader   : version unavailable ({exc})")
    try:
        import System

        _line(f"Runtime      : {System.Environment.Version}")
        _line(f"Runtime dir  : {System.AppDomain.CurrentDomain.BaseDirectory}")
    except Exception as exc:
        _line(f"Could not query the .NET runtime: {exc}")
    return True


def check_files() -> list:
    from rigmon.services import sensors

    _heading("Library files")
    _line("Searching:")
    for root in sensors.search_roots():
        marker = "exists" if root.is_dir() else "missing"
        _line(f"  {root}  [{marker}]")

    _line()
    found = []
    for _, filename, _ in sensors.LIBRARY_FILES:
        path = sensors.find_library(filename)
        if path is None:
            _line(f"  {filename:34s} NOT FOUND")
            continue
        blocked = sensors.is_blocked(path)
        status = "BLOCKED" if blocked else "ok"
        _line(f"  {filename:34s} {path}  [{status}]")
        found.append((filename, path, blocked))

    if not found:
        return found

    # Everything shipped alongside matters: LibreHardwareMonitorLib pulls in
    # HidSharp and, since 0.9.6, System.IO.Ports and System.Management. A
    # missing dependency loads fine and then fails on first use, which looks
    # identical to "no sensors".
    folder = found[0][1].parent
    _heading(f"All assemblies in {folder}")
    siblings = sorted(folder.glob("*.dll"))
    if not siblings:
        _line("  none")
    blocked_siblings = []
    for dll in siblings:
        blocked = sensors.is_blocked(dll)
        if blocked:
            blocked_siblings.append(dll)
        _line(f"  {dll.name:40s} {dll.stat().st_size:>12,} bytes  "
              f"[{'BLOCKED' if blocked else 'ok'}]")

    present = {dll.name for dll in siblings}
    expected = {
        "HidSharp.dll": "USB/HID device access",
        "System.IO.Ports.dll": "serial devices (bumped in LHM 0.9.6)",
        "System.Management.dll": "WMI queries (bumped in LHM 0.9.6)",
    }
    missing = {
        name: why
        for name, why in expected.items()
        if name not in present and "LibreHardwareMonitorLib.dll" in present
    }
    if missing:
        _line()
        _line("POSSIBLY MISSING dependencies of LibreHardwareMonitorLib:")
        for name, why in missing.items():
            _line(f"  {name} - {why}")
        _line()
        _line("Copy EVERY .dll from the LibreHardwareMonitor release zip, not")
        _line("just LibreHardwareMonitorLib.dll. A missing dependency loads")
        _line("fine and then fails when sensors are enumerated.")

    if blocked_siblings:
        _line()
        _line("PROBLEM: .NET silently refuses to load blocked assemblies.")
        _line("Extracting a downloaded zip marks every file inside it.")
        _line("Fix, in PowerShell:")
        _line(f"  Get-ChildItem '{folder}' -Recurse -Filter *.dll | Unblock-File")
    return found


# Service names these libraries register their kernel driver under.
#
# PawnIO is the important one. Recent LibreHardwareMonitor uses it instead of
# WinRing0, which Microsoft blocklisted. The LHM *GUI* offers to install PawnIO
# on first run; the library used programmatically does not, and simply returns
# null for every CPU sensor if it is missing. That is a silent failure that
# looks identical to a permissions problem.
PAWNIO_SERVICE = "PawnIO"

DRIVER_SERVICES = (
    PAWNIO_SERVICE,
    "WinRing0_1_2_0",
    "WinRing0x64",
    "LibreHardwareMonitor",
    "R0LibreHardwareMonitor",
    "OpenHardwareMonitor",
)

DRIVER_FILES = (
    "WinRing0x64.sys",
    "LibreHardwareMonitorLib.sys",
    "OpenHardwareMonitorLib.sys",
)


def _service_state(name: str) -> str | None:
    """Query a Windows service. None if it does not exist."""
    import subprocess

    try:
        result = subprocess.run(
            ["sc", "query", name], capture_output=True, text=True, timeout=10
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    for line in result.stdout.splitlines():
        if "STATE" in line:
            return line.split(":", 1)[-1].strip()
    return "unknown"


def check_pawnio() -> bool:
    """Is PawnIO installed?

    Recent LibreHardwareMonitor reads CPU sensors through PawnIO rather than
    WinRing0. Without it, every reading comes back null with no error, which is
    indistinguishable from a permissions or blocklist problem.
    """
    _heading("PawnIO driver")

    if sys.platform != "win32":
        _line("  skipped: not Windows")
        return True

    state = _service_state(PAWNIO_SERVICE)
    if state is None:
        _line("  NOT INSTALLED")
        _line()
        _line("  This is the most likely reason sensors list but read as zero.")
        _line("  Recent LibreHardwareMonitor uses PawnIO instead of WinRing0,")
        _line("  which Microsoft blocklisted. The library gives no error when")
        _line("  PawnIO is missing -- it just returns null for every sensor.")
        _line()
        _line("  Fix: run LibreHardwareMonitor.exe once as administrator and")
        _line("  accept the PawnIO installation prompt, then restart the bot.")
        _line("  The GUI offers this; the library on its own does not.")
        return False

    _line(f"  installed, service state: {state}")
    if "RUNNING" not in state.upper():
        _line("  WARNING: the service is installed but not running.")
        return False
    return True


def check_driver() -> None:
    """Is the kernel driver present and running?

    The libraries extract a .sys alongside their DLL and register it as a
    service. If Defender quarantined the file, or the service failed to
    install, sensors still enumerate but every reading is null or zero.
    """
    _heading("Kernel driver")

    if sys.platform != "win32":
        _line("  skipped: not Windows")
        return

    from rigmon.services import sensors

    folders = {sensors.library_folder()}
    for filename in (name for _, name, _ in sensors.LIBRARY_FILES):
        found = sensors.find_library(filename)
        if found:
            folders.add(found.parent)

    seen_any = False
    for folder in folders:
        for filename in DRIVER_FILES:
            path = folder / filename
            if path.is_file():
                seen_any = True
                blocked = sensors.is_blocked(path)
                _line(
                    f"  {filename:32s} {path}  "
                    f"({path.stat().st_size:,} bytes)"
                    f"{'  [BLOCKED]' if blocked else ''}"
                )
    if not seen_any:
        _line("  No .sys driver file found next to the DLL.")
        _line("  The library extracts it on first run, so this can be normal")
        _line("  before the first successful load -- but if the library has")
        _line("  already run, it means the file was quarantined or the folder")
        _line("  is not writable.")

    _line()
    import subprocess

    for service in DRIVER_SERVICES:
        try:
            result = subprocess.run(
                ["sc", "query", service],
                capture_output=True,
                text=True,
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            _line(f"  {service:28s} could not query ({exc})")
            continue

        if result.returncode != 0:
            continue
        state = "unknown"
        for line in result.stdout.splitlines():
            if "STATE" in line:
                state = line.split(":", 1)[-1].strip()
        _line(f"  service {service:22s} {state}")

    _line()
    _line("  If no service is listed and readings are null, the driver never")
    _line("  installed. Check Windows Security > Protection history for")
    _line("  Winring0 detections, and remember that turning off the vulnerable")
    _line("  driver blocklist requires a REBOOT to take effect.")


def check_reference_app() -> None:
    """Point at the decisive manual test."""
    _heading("Reference check")
    from rigmon.services import sensors

    folder = sensors.library_folder()
    exe = folder / "LibreHardwareMonitor.exe"
    _line("  The single most useful test is whether the vendor's own GUI can")
    _line("  read the sensors on this machine.")
    _line()
    if exe.is_file():
        _line(f"  Run as administrator:  {exe}")
    else:
        _line("  Run LibreHardwareMonitor.exe (from the same release zip) as")
        _line("  administrator.")
    _line()
    _line("  If the GUI shows CPU temperatures but this bot does not, the")
    _line("  driver works and the fault is in the bot -- report that.")
    _line("  If the GUI is also blank, the driver is not loading and no")
    _line("  Python-side change will help.")


def check_load() -> bool:
    from rigmon.services import sensors

    _heading("Loading")
    sensors.reset()
    library = sensors.library_name()

    for note in sensors.diagnostics():
        _line(f"  {note}")

    if library is None:
        _line()
        _line("No library loaded. Address the problems above and re-run.")
        _line()
        _line("If every file is present and unblocked, the most likely cause is")
        _line("a .NET target mismatch: use the net472 build of")
        _line("LibreHardwareMonitorLib.dll, not the net6.0 or net8.0 one.")
        return False

    _line()
    _line(f"Loaded: {library}")
    return True


def check_sensors() -> None:
    from rigmon.services import sensors

    _heading("Sensors")
    readings = sensors.list_sensors()
    if not readings:
        _line("The library loaded but reported no sensors at all.")
        _line("This usually means the process is not elevated.")
        return

    for hardware, name, value in readings:
        shown = "n/a" if value is None else f"{value:.1f}"
        _line(f"  {hardware:40s} {name:34s} {shown:>8s}")

    _heading("Automatic selection")
    temperature = sensors.get_cpu_temperature()
    if temperature is None:
        _line("No usable CPU temperature was found among the sensors above.")
        _line("")
        if readings and all(value is None for _, _, value in readings):
            _line("Every sensor read as null. The library enumerated the hardware")
            _line("but its kernel driver did not attach.")
            _line("")
            _line("MOST LIKELY CAUSE: PawnIO is not installed. See the PawnIO")
            _line("section above. Recent LibreHardwareMonitor reads CPU sensors")
            _line("through PawnIO, and returns null for everything when it is")
            _line("missing, with no error of any kind.")
            _line("")
            _line("Fix: run LibreHardwareMonitor.exe once as administrator and")
            _line("accept the PawnIO installation prompt.")
            _line("")
            _line("Less likely, if PawnIO IS installed: the older WinRing0 path")
            _line("is blocked. Microsoft classified it as a vulnerable driver")
            _line("(CVE-2020-14979) and Defender quarantines it. Check Windows")
            _line("Security > Protection history for Winring0 detections.")
        else:
            _line("Pick one by name and set it in config.ini:")
            _line("  [Temperature]")
            _line("  CpuSensorNames = <name>")
        return

    _line(f"Chosen sensor : {sensors.chosen_sensor()}")
    _line(f"Reading       : {temperature} C")
    _line()
    _line("Compare against LibreHardwareMonitor's own GUI. If they disagree,")
    _line("set CpuSensorNames to the sensor the GUI shows.")


def main() -> int:
    _line("RigMon sensor diagnostic")
    _line("=" * 24)

    check_environment()
    if not check_pythonnet():
        return 1
    check_files()
    check_pawnio()
    check_driver()
    if not check_load():
        check_reference_app()
        return 1
    check_sensors()
    check_reference_app()

    _heading("Done")
    _line("Paste this entire output when reporting a sensor problem.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
