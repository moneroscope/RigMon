"""Hardware temperature reading, vendor-neutral.

Nothing here is specific to AMD, Intel, or any particular board. The original
code named two sensors outright — ``CPU Core #2`` and ``CPU CCD Max`` — which
are an Intel core sensor and an OpenHardwareMonitor AMD sensor. Move the bot to
different hardware and neither exists, so the reading silently becomes N/A.

**Library.** LibreHardwareMonitor first, OpenHardwareMonitor second. LHM is the
maintained fork; OHM's last release was 2020, so it does not know AMD family
19h (Zen 3+) or Alder Lake onwards and will misreport rather than fail. Both
expose nearly the same .NET API. DLLs live in their own folder (see
:data:`DEFAULT_LIBRARY_FOLDER`) rather than cluttering the bot directory.

**Sensor selection.** Sensors are scored by what they *mean*, matched on
semantic patterns rather than a list of known product names:

    package aggregate  >  die aggregate  >  computed max  >  computed average
    >  per-die  >  per-core  >  any CPU temperature  >  board "CPU" sensor

Within a tier the hottest reading wins, because for a thermal alarm the hottest
die is the one that matters. Nothing in the ladder mentions a vendor, so an
unfamiliar CPU still lands somewhere sensible instead of nowhere.

Sensors that are *not* temperatures despite appearing in the temperature list
are excluded outright — Intel's "Distance to TjMax" is a margin in degrees, so
it reads like a plausible temperature and is completely wrong.

``[Temperature] CpuSensorNames`` overrides all of this if the automatic choice
is ever wrong for a specific board.
"""

from __future__ import annotations

import logging
import os
import re
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

# Monitoring DLLs go here, not in the bot's own directory.
DEFAULT_LIBRARY_FOLDER = "sensors"

# Anything outside this range is a bad read, not a temperature.
PLAUSIBLE_MIN_C = 1.0
PLAUSIBLE_MAX_C = 125.0


# --- Sensor classification --------------------------------------------------
# Matched against the sensor name, case-insensitively. Order does not matter;
# the highest-scoring rule wins.

# Never usable as a temperature, even though the library reports them as one.
EXCLUDE_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Intel reports headroom below the throttle point, in degrees. A CPU at
    # 40 C below TjMax reads "40", which is indistinguishable from a real
    # temperature and roughly half the true value.
    re.compile(r"distance\s+to\s+tjmax", re.IGNORECASE),
    re.compile(r"\btjmax\b", re.IGNORECASE),
    re.compile(r"\boffset\b", re.IGNORECASE),
    re.compile(r"\bdelta\b", re.IGNORECASE),
)

# (pattern, score, description). Higher score wins.
SCORING_RULES: tuple[tuple[re.Pattern[str], int, str], ...] = (
    # Whole-package aggregates: what the vendor considers "the" CPU temperature.
    (re.compile(r"\bpackage\b", re.IGNORECASE), 100, "package aggregate"),
    (re.compile(r"tctl\s*/\s*tdie", re.IGNORECASE), 100, "package aggregate"),
    # Die temperature. Preferred over Tctl, which on some parts carries a fixed
    # offset above the true die reading.
    (re.compile(r"\btdie\b", re.IGNORECASE), 90, "die temperature"),
    (re.compile(r"\btctl\b", re.IGNORECASE), 85, "control temperature"),
    # Library-computed aggregates. Max before average: an alarm should track
    # the hottest part, not the mean.
    (re.compile(r"\bmax(imum)?\b", re.IGNORECASE), 80, "computed maximum"),
    (re.compile(r"\baverage\b|\bavg\b", re.IGNORECASE), 75, "computed average"),
    (re.compile(r"^cpu cores?$", re.IGNORECASE), 78, "core aggregate"),
    # Per-die or per-cluster on chiplet and hybrid designs.
    (re.compile(r"^ccd\s*\d+", re.IGNORECASE), 70, "per-die"),
    (re.compile(r"\bcluster\b", re.IGNORECASE), 70, "per-cluster"),
    (re.compile(r"\b[pe]-?core\b", re.IGNORECASE), 68, "per-core-type"),
    # Individual cores.
    (re.compile(r"\bcore\s*#?\s*\d+", re.IGNORECASE), 60, "individual core"),
    # Anything else named for the CPU.
    (re.compile(r"\bcpu\b", re.IGNORECASE), 50, "generic CPU sensor"),
)

# --- VRM / MOSFET classification -------------------------------------------
# Motherboard power-stage temperature. Named differently by every vendor:
# "VRM MOS" on Gigabyte, "VRM" on ASUS, "MOS" or "Power Stage" elsewhere. As
# with the CPU ladder, these match meaning rather than product names.
VRM_SCORING_RULES: tuple[tuple[re.Pattern[str], int, str], ...] = (
    (re.compile(r"\bvrm\b.*\bmos\b|\bmos\b.*\bvrm\b", re.IGNORECASE), 100, "VRM MOSFET"),
    (re.compile(r"\bvrm\b", re.IGNORECASE), 90, "VRM"),
    (re.compile(r"\bmos(fet)?\b", re.IGNORECASE), 85, "MOSFET"),
    (re.compile(r"power\s*stage", re.IGNORECASE), 80, "power stage"),
    (re.compile(r"\bvcore\b.*\btemp", re.IGNORECASE), 70, "vcore area"),
    (re.compile(r"\bvr\b", re.IGNORECASE), 60, "voltage regulator"),
)

# VRM sensors live on the motherboard, so the CPU-hardware bonus does not apply
# and a CPU-hosted sensor is the wrong answer here.
VRM_MIN_SCORE = 60

# Fallback score for a temperature sensor on CPU hardware that matches nothing.
UNCLASSIFIED_CPU_SCORE = 40
# Board sensors are a last resort: a SuperIO "CPU" reading is a socket-adjacent
# probe, not the die, and lags several degrees behind.
BOARD_SENSOR_PENALTY = 30


@dataclass(frozen=True, slots=True)
class SensorSample:
    """One temperature reading, with enough context to score it."""

    hardware: str
    name: str
    value: float | None
    hardware_type: str = "cpu"

    @property
    def is_cpu(self) -> bool:
        return "cpu" in self.hardware_type.lower()


_handle = None
_library: str | None = None
_chosen_sensor: str | None = None
_library_folder: Path | None = None
_auto_unblock = True
_lock = threading.RLock()
_unavailable = False


def configure(library_folder: Path | None, auto_unblock: bool = True) -> None:
    """Point the loader at a specific folder of monitoring DLLs.

    ``auto_unblock`` lets the loader clear Windows' downloaded-from-the-internet
    mark from DLLs in the folder it loads from. See :func:`unblock_folder`.
    """
    global _library_folder, _auto_unblock
    _library_folder = library_folder
    _auto_unblock = auto_unblock


# --- Library loading --------------------------------------------------------
# Assembly file names, best library first. Searched for on disk rather than
# passed straight to AddReference: probing by bare name relies on .NET's
# assembly resolution finding the file, which depends on the working directory
# and on how pythonnet initialised the runtime. Locating the file ourselves and
# putting its folder on sys.path makes the outcome predictable, and lets us say
# "found but would not load" rather than a blanket "not available".
# (namespace, assembly file, flags to enable).
#
# The motherboard flag is not optional. VRM and MOSFET sensors live on the
# board's SuperIO chip, not the CPU — on some boards, for example, "VRM
# MOS" sits under Mainboard > an ITE SuperIO. With only the CPU enabled the
# library never enumerates that branch, so the sensor appears not to exist.
LIBRARY_FILES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "LibreHardwareMonitor",
        "LibreHardwareMonitorLib.dll",
        ("IsCpuEnabled", "IsMotherboardEnabled"),
    ),
    (
        "OpenHardwareMonitor",
        "OpenHardwareMonitorLib.dll",
        ("CPUEnabled", "MainboardEnabled"),
    ),
)

# Legacy locations, kept so an existing install keeps working. New installs
# should use the dedicated folder set by configure().
LEGACY_SUBFOLDERS: tuple[str, ...] = (
    "lib",
    "LibreHardwareMonitor",
    "OpenHardwareMonitor",
    "OpenHardwareMonitor/2",
    ".",
)

# Populated by _open_handle so /sensors can explain a failure instead of just
# reporting nothing.
_diagnostics: list[str] = []


def diagnostics() -> list[str]:
    """Human-readable notes about the last load attempt."""
    return list(_diagnostics)


def library_folder() -> Path:
    """The dedicated folder monitoring DLLs are expected in."""
    if _library_folder is not None:
        return _library_folder
    home = os.environ.get("RIGMON_HOME")
    root = Path(home) if home else Path.cwd()
    return (root / DEFAULT_LIBRARY_FOLDER).resolve()


def search_roots() -> list[Path]:
    """Directories to search, dedicated folder first, then legacy locations."""
    roots: list[Path] = [library_folder()]

    bases: list[Path] = []
    home = os.environ.get("RIGMON_HOME")
    if home:
        bases.append(Path(home))
    bases.append(Path.cwd())
    # The package lives inside the install folder, so its parent is a good bet
    # when the working directory is something unexpected.
    bases.append(Path(__file__).resolve().parent.parent.parent)

    for base in bases:
        for sub in LEGACY_SUBFOLDERS:
            roots.append((base / sub).resolve())

    seen: list[Path] = []
    for root in roots:
        if root not in seen:
            seen.append(root)
    return seen


def find_library(filename: str) -> Path | None:
    """Locate a monitoring DLL on disk."""
    for folder in search_roots():
        candidate = folder / filename
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


def is_blocked(path: Path) -> bool:
    """Whether Windows has tagged the file as downloaded from the internet.

    .NET refuses to load blocked assemblies, and does so without a useful
    error. This is the single most common reason a freshly downloaded
    LibreHardwareMonitorLib.dll does not load.

    The check opens the stream for reading rather than calling
    ``Path.exists()``. The existence check goes through file-attribute calls
    that are not reliable for a ``file:stream`` path, and a wrong answer there
    made the loader refuse a DLL that was not blocked at all. Opening the
    stream either succeeds or fails with "not found"; there is no ambiguity.
    """
    try:
        with open(f"{path}:Zone.Identifier", "rb"):
            return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        # Present but unreadable still means present.
        logger.debug("Zone.Identifier on %s exists but is unreadable: %s", path, exc)
        return True


def _delete_stream(stream: str) -> None:
    """Delete one alternate data stream. Raises OSError with the real cause.

    On Windows this calls ``DeleteFileW`` directly, the documented way to
    delete a named stream. Elsewhere — tests, where the "stream" is an
    ordinary file — ``os.remove`` does the same job.
    """
    if sys.platform != "win32":
        os.remove(stream)
        return
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.DeleteFileW.argtypes = [ctypes.c_wchar_p]
    kernel32.DeleteFileW.restype = ctypes.c_int
    if not kernel32.DeleteFileW(stream):
        code = ctypes.get_last_error()
        raise ctypes.WinError(code)


def unblock(path: Path) -> bool:
    """Remove the Zone.Identifier mark from one file. True if it is gone.

    This is exactly what ``Unblock-File`` does: delete the alternate data
    stream Windows attaches to downloaded files. Every failure is logged with
    its cause; an earlier version swallowed "not found" and the loader then
    refused the DLL with no explanation.
    """
    stream = f"{path}:Zone.Identifier"
    try:
        _delete_stream(stream)
    except FileNotFoundError:
        logger.info("No Zone.Identifier on %s; nothing to unblock", path)
        return not is_blocked(path)
    except OSError as exc:
        logger.error(
            "Could not unblock %s: %s. Run as administrator, clear the file's "
            "read-only attribute, or run: Unblock-File -Path '%s'",
            path,
            exc,
            path,
        )
        return False

    if is_blocked(path):
        logger.error("Unblocked %s but the mark is still there", path)
        return False
    return True


def unblock_folder(folder: Path, *, recursive: bool) -> list[Path]:
    """Unblock every DLL in the folder a monitoring library loads from.

    The library depends on its siblings (HidSharp.dll, System.*.dll, the
    per-language resource DLLs in subfolders), and one blocked sibling fails
    the load as surely as a blocked main DLL, so they go together.

    Deliberately limited to ``*.dll`` in this one folder. Recursive only for
    the dedicated sensors folder, never for a legacy location such as the bot
    root. This trusts files you put there yourself; it is not a general way
    around Windows' download protection.
    """
    pattern = "**/*.dll" if recursive else "*.dll"
    cleared: list[Path] = []
    try:
        candidates = sorted(folder.glob(pattern))
    except OSError as exc:
        logger.warning("Could not list %s for unblocking: %s", folder, exc)
        return cleared
    blocked = [dll for dll in candidates if is_blocked(dll)]
    logger.info(
        "Auto-unblock: %d DLL(s) in %s, %d marked as downloaded",
        len(candidates),
        folder,
        len(blocked),
    )
    for dll in blocked:
        if unblock(dll):
            cleared.append(dll)
    if cleared:
        logger.warning(
            "Removed the Windows download block from %d DLL(s) in %s: %s. "
            "Set [Temperature] AutoUnblock = False to stop this.",
            len(cleared),
            folder,
            ", ".join(path.name for path in cleared),
        )
    return cleared


def _open_handle() -> tuple[object | None, str | None]:
    """Load the best available monitoring library and open a CPU handle."""
    global _unavailable
    _diagnostics.clear()

    try:
        import clr  # provided by pythonnet
    except ImportError as exc:
        note = (
            f"pythonnet is not installed ({exc}). Install it with: "
            f"pip install pythonnet"
        )
        logger.error("%s", note)
        _diagnostics.append(note)
        _unavailable = True
        return None, None

    found_any = False

    for namespace, filename, flags in LIBRARY_FILES:
        dll = find_library(filename)
        if dll is None:
            _diagnostics.append(f"{filename}: not found")
            continue

        found_any = True

        if _auto_unblock:
            dedicated = dll.parent.resolve() == library_folder()
            cleared = unblock_folder(dll.parent, recursive=dedicated)
            if cleared:
                _diagnostics.append(
                    f"Unblocked {len(cleared)} DLL(s) in {dll.parent} automatically"
                )
        else:
            logger.info("Auto-unblock is off ([Temperature] AutoUnblock = False)")

        if is_blocked(dll):
            note = (
                f"{filename}: found at {dll} but BLOCKED by Windows. "
                f"Run: Unblock-File -Path '{dll}'"
            )
            logger.error("%s", note)
            _diagnostics.append(note)
            continue

        # Put the DLL's folder on sys.path so .NET assembly resolution finds it
        # and its dependencies (HidSharp.dll for LibreHardwareMonitor).
        folder = str(dll.parent)
        if folder not in sys.path:
            sys.path.append(folder)

        try:
            clr.AddReference(dll.stem)
        except Exception as exc:
            note = f"{filename}: found at {dll} but would not load: {exc}"
            logger.error("%s", note)
            _diagnostics.append(note)
            continue

        try:
            module = __import__(namespace, fromlist=["Hardware"])
            computer = module.Hardware.Computer()
            for flag in flags:
                try:
                    setattr(computer, flag, True)
                except Exception as exc:
                    # A flag one library has and the other does not is fine;
                    # losing the motherboard branch only costs the VRM reading.
                    logger.debug("%s: could not set %s: %s", namespace, flag, exc)
            computer.Open()
        except Exception as exc:
            note = f"{namespace}: loaded but could not open the CPU handle: {exc}"
            logger.error("%s", note)
            _diagnostics.append(note)
            continue

        logger.info("Hardware monitoring: %s from %s", namespace, dll)
        _diagnostics.append(f"{namespace}: loaded from {dll}")
        if namespace == "OpenHardwareMonitor":
            logger.warning(
                "Using OpenHardwareMonitor, whose last release was 2020. It only "
                "knows AMD CPU family 17h (Zen 1/2) and pre-Alder-Lake Intel. On "
                "Zen 3 or newer (Ryzen 5000/7000/9000, family 19h+) it reports "
                "nonsense rather than failing outright, so a plausible-looking "
                "temperature here may be meaningless. Add "
                "LibreHardwareMonitorLib.dll and HidSharp.dll to the bot folder "
                "to switch to the maintained fork."
            )
        return computer, namespace

    if not found_any:
        note = (
            "No monitoring library found. Put LibreHardwareMonitorLib.dll and "
            "HidSharp.dll in: " + ", ".join(str(root) for root in search_roots()[:3])
        )
    else:
        note = "A monitoring library was found but none would load; see above."
    logger.error("%s", note)
    _diagnostics.append(note)
    _unavailable = True
    return None, None


def reset() -> None:
    """Clear the cached handle and allow another load attempt.

    ``_unavailable`` latched permanently on the first failure, so adding the
    DLLs and re-running /sensors could not work without restarting the bot.
    """
    global _handle, _library, _unavailable, _chosen_sensor
    with _lock:
        if _handle is not None:
            try:
                _handle.Close()
            except Exception as exc:
                # Best effort: we are discarding the handle regardless.
                logger.debug("Closing the old handle during reset failed: %s", exc)
        _handle = None
        _library = None
        _unavailable = False
        _chosen_sensor = None
        _diagnostics.clear()


def _get_handle():
    global _handle, _library
    if _unavailable:
        return None
    with _lock:
        if _handle is None:
            _handle, _library = _open_handle()
        return _handle


def library_name() -> str | None:
    """Which monitoring library is in use, once initialised."""
    _get_handle()
    return _library


# --- Sampling ---------------------------------------------------------------

def _plausible(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if PLAUSIBLE_MIN_C <= number <= PLAUSIBLE_MAX_C:
        return number
    return None


def _sample_all(computer) -> list[SensorSample]:
    """Read every temperature sensor, tagged with its hardware type.

    Board sensors are included so a machine whose CPU exposes nothing still
    gets a reading; they are penalised during scoring rather than excluded.
    """
    samples: list[SensorSample] = []
    for hardware in computer.Hardware:
        hardware_type = str(hardware.HardwareType)
        hardware.Update()
        for sensor in hardware.Sensors:
            if str(sensor.SensorType) != "Temperature":
                continue
            samples.append(
                SensorSample(
                    hardware=str(hardware.Name),
                    name=str(sensor.Name),
                    value=_plausible(sensor.Value),
                    hardware_type=hardware_type,
                )
            )
        for sub in getattr(hardware, "SubHardware", []) or []:
            sub.Update()
            for sensor in sub.Sensors:
                if str(sensor.SensorType) != "Temperature":
                    continue
                samples.append(
                    SensorSample(
                        hardware=f"{hardware.Name} / {sub.Name}",
                        name=str(sensor.Name),
                        value=_plausible(sensor.Value),
                        hardware_type=hardware_type,
                    )
                )
    return samples


def is_excluded(name: str) -> bool:
    """Whether a sensor reports something other than an actual temperature."""
    return any(pattern.search(name) for pattern in EXCLUDE_PATTERNS)


def score_sensor(sample: SensorSample) -> tuple[int, str]:
    """Score one sensor by what it represents. Returns (score, why).

    Vendor-neutral: rules match semantics ("package", "die", "max") rather than
    product names, so hardware nobody anticipated still lands somewhere useful.
    """
    if is_excluded(sample.name):
        return 0, "not a temperature"

    best_score = 0
    best_reason = "unclassified"
    for pattern, score, reason in SCORING_RULES:
        if score > best_score and pattern.search(sample.name):
            best_score, best_reason = score, reason

    if best_score == 0:
        if not sample.is_cpu:
            return 0, "not a CPU sensor"
        best_score, best_reason = UNCLASSIFIED_CPU_SCORE, "unclassified CPU sensor"

    if not sample.is_cpu:
        best_score = max(1, best_score - BOARD_SENSOR_PENALTY)
        best_reason = f"{best_reason} (board sensor)"

    return best_score, best_reason


def select_temperature(
    samples: list[SensorSample], overrides: tuple[str, ...] = ()
) -> tuple[float, str] | None:
    """Pick the best temperature from a set of samples.

    ``overrides`` (from ``[Temperature] CpuSensorNames``) wins outright, in the
    order given. Otherwise the highest-scoring sensor is used, and ties are
    broken by the hottest reading — on a multi-die part any single die can be
    the limiting one, so a thermal alarm should track the maximum.

    Returns ``(celsius, sensor_name)``, or None if nothing usable was found.
    Pure, so the whole ladder is testable without hardware.
    """
    readable = [
        sample
        for sample in samples
        if sample.value is not None and PLAUSIBLE_MIN_C <= sample.value <= PLAUSIBLE_MAX_C
    ]
    if not readable:
        return None

    for name in overrides:
        for sample in readable:
            if sample.name == name:
                return sample.value, sample.name

    scored = [(score_sensor(sample), sample) for sample in readable]
    usable = [(score, reason, sample) for (score, reason), sample in scored if score > 0]
    if not usable:
        return None

    best_score = max(score for score, _, _ in usable)
    contenders = [sample for score, _, sample in usable if score == best_score]
    winner = max(contenders, key=lambda sample: sample.value)
    return winner.value, winner.name


def explain_selection(samples: list[SensorSample]) -> list[tuple[str, int, str]]:
    """Score every sensor, for the /sensors diagnostic. Highest first."""
    rows = []
    for sample in samples:
        score, reason = score_sensor(sample)
        rows.append((sample.name, score, reason))
    return sorted(rows, key=lambda row: row[1], reverse=True)


def score_vrm(sample: SensorSample) -> tuple[int, str]:
    """Score one sensor as a VRM temperature candidate."""
    if is_excluded(sample.name):
        return 0, "not a temperature"

    best_score = 0
    best_reason = "not a VRM sensor"
    for pattern, score, reason in VRM_SCORING_RULES:
        if score > best_score and pattern.search(sample.name):
            best_score, best_reason = score, reason
    return best_score, best_reason


def select_vrm(
    samples: list[SensorSample], overrides: tuple[str, ...] = ()
) -> tuple[float, str] | None:
    """Pick the best VRM/MOSFET temperature, or None if the board reports none.

    Many boards expose no VRM sensor at all, so None is a normal outcome rather
    than a failure.
    """
    readable = [
        sample
        for sample in samples
        if sample.value is not None and PLAUSIBLE_MIN_C <= sample.value <= PLAUSIBLE_MAX_C
    ]
    if not readable:
        return None

    for name in overrides:
        for sample in readable:
            if sample.name == name:
                return sample.value, sample.name

    scored = [(score_vrm(sample), sample) for sample in readable]
    usable = [
        (score, sample) for (score, _), sample in scored if score >= VRM_MIN_SCORE
    ]
    if not usable:
        return None

    best_score = max(score for score, _ in usable)
    contenders = [sample for score, sample in usable if score == best_score]
    winner = max(contenders, key=lambda sample: sample.value)
    return winner.value, winner.name


def sample_all() -> list[SensorSample]:
    """Read every temperature sensor once, for callers that need several.

    Reading CPU and VRM separately would poll the driver twice per command.

    Holds the module lock for the whole read. /live, the alarm job, /health
    and /rig sample from separate worker threads, LibreHardwareMonitor is not
    thread-safe, and /sensors calls reset(), which closes the handle. Without
    the lock a reset could close the handle in the middle of another read.
    """
    with _lock:
        computer = _get_handle()
        if computer is None:
            return []
        try:
            return _sample_all(computer)
        except Exception as exc:
            logger.error("Sampling sensors failed: %s", exc)
            return []


def get_cpu_temperature(sensor_names: tuple[str, ...] = ()) -> float | None:
    """Read the CPU temperature in Celsius, or None if unavailable.

    Blocking. Call from a worker thread, not the event loop.

    ``sensor_names`` comes from ``[Temperature] CpuSensorNames`` and acts as an
    override; leave it empty to rely on automatic selection.
    """
    global _chosen_sensor

    with _lock:
        computer = _get_handle()
        if computer is None:
            return None
        try:
            samples = _sample_all(computer)
        except Exception as exc:
            logger.error("Reading CPU sensors failed: %s", exc)
            return None

    selected = select_temperature(samples, overrides=tuple(sensor_names))
    if selected is None:
        if _chosen_sensor is None:
            _warn_no_sensor(samples)
            _chosen_sensor = ""  # only warn once
        return None

    value, name = selected
    if _chosen_sensor != name:
        logger.info("Using CPU temperature sensor: %s (%.1f C)", name, value)
        _chosen_sensor = name
    return round(value, 1)


# Why sensors enumerate but read as null, in order of likelihood:
#
#   1. PawnIO is not installed. Recent LibreHardwareMonitor uses it instead of
#      WinRing0. The GUI prompts to install it on first run; the library used
#      programmatically does not, and fails silently.
#   2. WinRing0 is blocked. Microsoft classified it as a vulnerable driver
#      (CVE-2020-14979) and Defender quarantines it as of March 2025.
#   3. The process is not elevated.
DRIVER_ADVICE = (
    "Most likely PawnIO is not installed. Recent LibreHardwareMonitor reads CPU "
    "sensors through PawnIO rather than WinRing0, and returns null for every "
    "sensor when it is missing, with no error. The GUI offers to install it; "
    "the library does not. Fix: run LibreHardwareMonitor.exe once as "
    "administrator, accept the PawnIO prompt, then restart the bot. "
    "If PawnIO is already installed, check Windows Security > Protection "
    "history for 'VulnerableDriver:WinNT/Winring0'. Run "
    "'python -m rigmon.diagnose' for a full breakdown."
)


def _warn_no_sensor(samples: list[SensorSample]) -> None:
    """Explain why no reading was available, with the most likely cause first."""
    total = len(samples)
    null_valued = sum(1 for sample in samples if sample.value is None)

    if total == 0:
        detail = (
            "The library reported no temperature sensors at all. Either the "
            "process is not elevated, or the driver was blocked. "
            + DRIVER_ADVICE
        )
    elif null_valued == total:
        detail = (
            f"All {total} temperature sensors reported no value, so the sensor "
            f"was found but the kernel driver did not attach. Sensors seen: "
            + ", ".join(sorted({sample.name for sample in samples})[:8])
            + ". "
            + DRIVER_ADVICE
        )
    else:
        detail = (
            f"{total} sensors seen, none usable. Readings outside "
            f"{PLAUSIBLE_MIN_C}-{PLAUSIBLE_MAX_C}C are rejected as bad reads. "
            f"Sensors: "
            + ", ".join(
                f"{sample.name}={sample.value}" for sample in samples[:8]
            )
        )

    from rigmon.services import processes

    elevated = processes.is_elevated()
    if elevated is False:
        detail += " CONFIRMED: this process is NOT elevated."
    elif elevated is True:
        detail += " (This process IS elevated, so elevation is not the cause.)"

    logger.warning("No usable CPU temperature. %s Run /sensors for the full list.", detail)


def chosen_sensor() -> str | None:
    """Name of the sensor currently in use, once one has been selected."""
    return _chosen_sensor or None


def list_sensors() -> list[tuple[str, str, float | None]]:
    """Every sensor on every device, for the /sensors diagnostic command."""
    found: list[tuple[str, str, float | None]] = []
    with _lock:
        computer = _get_handle()
        if computer is None:
            return []
        try:
            for hardware in computer.Hardware:
                hardware.Update()
                for sensor in hardware.Sensors:
                    try:
                        value = float(sensor.Value) if sensor.Value is not None else None
                    except (TypeError, ValueError):
                        value = None
                    found.append(
                        (
                            f"{hardware.Name} [{hardware.HardwareType}]",
                            f"{sensor.Name} ({sensor.SensorType})",
                            value,
                        )
                    )
        except Exception as exc:
            logger.error("Enumerating sensors failed: %s", exc)
    return found


def temperature_report() -> list[tuple[str, str, float | None, int, str]]:
    """Every temperature sensor with its score, for explaining the choice.

    Returns (hardware, name, value, score, reason), highest score first.
    """
    samples = sample_all()

    rows = []
    for sample in samples:
        score, reason = score_sensor(sample)
        rows.append((sample.hardware, sample.name, sample.value, score, reason))
    return sorted(rows, key=lambda row: (row[3], row[2] or 0), reverse=True)


def close() -> None:
    """Release the hardware handle. Called from the shutdown hook."""
    global _handle, _library
    with _lock:
        if _handle is not None:
            try:
                _handle.Close()
                logger.info("Hardware monitor handle closed")
            except Exception as exc:
                logger.error("Closing the hardware monitor failed: %s", exc)
            _handle = None
            _library = None
