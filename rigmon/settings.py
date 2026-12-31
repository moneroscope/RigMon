"""Configuration loading.

Secrets are read from the environment first, then from ``config.ini``. Your
existing INI keeps working unchanged; setting an environment variable
overrides it. Nothing sensitive is hardcoded here — the previous version
shipped live bot tokens, a bearer token and a wallet address as defaults in
source, which is why they had to be rotated.

Environment variable names are listed in ``ENV_OVERRIDES`` below and in
docs/CONFIGURATION.md.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from rigmon.infra import ini

logger = logging.getLogger(__name__)

# Config files live next to the package, not inside it, so an upgrade that
# replaces the source tree does not clobber them.
BASE_DIR = Path(os.environ.get("RIGMON_HOME", Path.cwd()))
MAIN_CONFIG = BASE_DIR / "config.ini"
WATCHER_CONFIG = BASE_DIR / "config_watcher.ini"
PROD_CONFIG = BASE_DIR / "config_updater_prod.ini"
DEV_CONFIG = BASE_DIR / "config_updater_dev.ini"

DEFAULT_CHECK_INTERVAL_SECS = 300

# (section, key) -> environment variable that overrides it.
ENV_OVERRIDES: dict[tuple[str, str], str] = {
    ("MainConfig", "Environment"): "RIGMON_ENV",
    ("MainConfig", "Wallet"): "RIGMON_WALLET",
    ("MainConfig", "TelegramId"): "RIGMON_TELEGRAM_ID",
    ("TelegramConfig", "TokenPROD"): "RIGMON_TOKEN_PROD",
    ("TelegramConfig", "TokenDEV"): "RIGMON_TOKEN_DEV",
    ("APIConfig", "MainNodeURL"): "RIGMON_NODE_URL",
    ("APIConfig", "XmrigProxyNodePort"): "RIGMON_NODE_PORT",
    ("APIConfig", "XmrigProxyApiPort"): "RIGMON_API_PORT",
    ("APIConfig", "BearerTokenPROD"): "RIGMON_BEARER_PROD",
    ("APIConfig", "BearerTokenDEV"): "RIGMON_BEARER_DEV",
    ("Temperature", "LibraryFolder"): "RIGMON_SENSOR_LIB",
    ("Heartbeat", "Url"): "RIGMON_HEARTBEAT_URL",
}


class ConfigError(RuntimeError):
    """Raised when a required setting is missing or invalid."""


def _get(section: str, key: str) -> str | None:
    """Environment first, INI second."""
    env_name = ENV_OVERRIDES.get((section, key))
    if env_name:
        value = os.environ.get(env_name)
        if value:
            return value.strip()
    return ini.read_value(MAIN_CONFIG, section, key)


def _read_float(section: str, key: str, default: float) -> float:
    raw = _get(section, key)
    if raw is None:
        return default
    try:
        return float(raw.strip())
    except ValueError:
        logger.warning("Cannot parse %r as a number in [%s] %s; using %s", raw, section, key, default)
        return default


def _require(section: str, key: str) -> str:
    value = _get(section, key)
    if not value:
        env_name = ENV_OVERRIDES.get((section, key), "")
        hint = f" (or set {env_name})" if env_name else ""
        raise ConfigError(
            f"Missing required setting [{section}] {key} in {MAIN_CONFIG}{hint}"
        )
    return value


@dataclass(frozen=True)
class SoftwarePaths:
    """Filesystem layout for one piece of mining software."""

    name: str
    git_url: str
    versions_folder: Path
    main_folder: Path
    launch_script: Path | None = None
    # Optional substring to pin a specific release asset, for when a project
    # renames its files and automatic selection picks the wrong build.
    asset_pattern: str = ""
    # Set when the launch script supervises monerod and p2pool together; see
    # services/node.py. ``launch_config`` holds the script's parameters.
    launch_config: Path | None = None
    stop_file: Path | None = None

    @property
    def executable(self) -> Path:
        return self.main_folder / f"{self.name}.exe"


@dataclass(frozen=True)
class NodeScript:
    """A script that runs monerod and p2pool as one unit."""

    script: Path
    config: Path
    stop_file: Path


@dataclass(frozen=True)
class AlertSettings:
    """Thresholds for the temperature and proxy-availability alarms.

    Temperature uses hysteresis: it alarms above ``temp_warn_c`` and only
    clears below ``temp_clear_c``. A single threshold flaps, sending a pair of
    messages every time the reading crosses it.
    """

    enabled: bool = True
    check_interval_secs: int = 120
    temp_warn_c: float = 80.0
    temp_clear_c: float = 75.0
    temp_critical_c: float = 95.0
    # "none" or "shutdown". Powering the rig off on a sensor reading is a real
    # risk if the sensor misreports, so this is opt-in.
    temp_critical_action: str = "none"
    proxy_down_after_checks: int = 3
    # Used by /health only; there is no disk alarm yet.
    disk_warn_gib: float = 20.0
    # VRM MOSFETs run hotter than the CPU by design, so they get their own
    # thresholds rather than reusing the CPU ones.
    vrm_clear_c: float = 70.0
    vrm_warn_c: float = 90.0
    vrm_critical_c: float = 105.0

    def validate(self) -> AlertSettings:
        if self.temp_clear_c >= self.temp_warn_c:
            raise ConfigError(
                f"TempClearCelsius ({self.temp_clear_c}) must be below "
                f"TempWarnCelsius ({self.temp_warn_c}); otherwise the alarm flaps."
            )
        if self.temp_critical_c <= self.temp_warn_c:
            raise ConfigError(
                f"TempCriticalCelsius ({self.temp_critical_c}) must be above "
                f"TempWarnCelsius ({self.temp_warn_c})."
            )
        if self.vrm_clear_c >= self.vrm_warn_c:
            raise ConfigError(
                f"VrmClearCelsius ({self.vrm_clear_c}) must be below "
                f"VrmWarnCelsius ({self.vrm_warn_c}); otherwise the alarm flaps."
            )
        if self.vrm_critical_c <= self.vrm_warn_c:
            raise ConfigError(
                f"VrmCriticalCelsius ({self.vrm_critical_c}) must be above "
                f"VrmWarnCelsius ({self.vrm_warn_c})."
            )
        if self.temp_critical_action not in {"none", "shutdown"}:
            raise ConfigError(
                f"TempCriticalAction must be 'none' or 'shutdown', "
                f"got {self.temp_critical_action!r}"
            )
        return self


WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


SUPERVISABLE = ("xmrig-proxy", "xmrig")


@dataclass(frozen=True)
class SupervisorSettings:
    """Automatic restart of crashed miners.

    Off by default: restarting something you closed by hand outside the bot is
    surprising the first time it happens. Processes stopped through ``/proc``
    are never restarted, whatever this says.

    Only xmrig and xmrig-proxy. p2pool and monerod start through a launch
    script with pool arguments, and a crash loop there usually means a corrupt
    database or a bad config that a restart will not fix.
    """

    enabled: bool = False
    check_interval_secs: int = 60
    processes: tuple[str, ...] = SUPERVISABLE
    # Consecutive checks a process must be missing before it is restarted, so
    # a restart you are doing by hand is not raced.
    missing_checks: int = 2
    max_restarts: int = 3
    window_secs: int = 3600

    def validate(self) -> SupervisorSettings:
        unknown = [name for name in self.processes if name not in SUPERVISABLE]
        if unknown:
            raise ConfigError(
                f"[Supervisor] Processes may only list {', '.join(SUPERVISABLE)}; "
                f"got {', '.join(unknown)}"
            )
        if self.max_restarts < 1:
            raise ConfigError("[Supervisor] MaxRestarts must be at least 1")
        return self


@dataclass(frozen=True)
class Settings:
    """Fully resolved configuration. Built once at startup by ``load()``."""

    environment: str
    home: Path
    telegram_token: str
    telegram_id: int
    wallet: str
    node_url: str
    node_port: int
    api_port: int
    bearer_token: str
    sensor_library_folder: Path
    cpu_sensor_names: tuple[str, ...]
    vrm_sensor_names: tuple[str, ...]
    moneroocean_miners: tuple[str, ...]
    require_checksum: bool
    alerts: AlertSettings = field(default_factory=AlertSettings)
    software: dict[str, SoftwarePaths] = field(default_factory=dict)
    supervisor: SupervisorSettings = field(default_factory=SupervisorSettings)
    # After an update, rollback, /proc action or automatic restart, the
    # watcher, proxy alarm and supervisor hold their state this long while
    # miners reconnect.
    maintenance_quiet_secs: int = 180
    # Clear the Windows download mark from DLLs in the sensors folder before
    # loading them, instead of needing Unblock-File by hand.
    auto_unblock_sensor_dlls: bool = True
    # Telegram message when MoneroOcean pays out, checked this often.
    payout_alerts: bool = True
    payout_check_secs: int = 900
    # Where p2pool writes its payouts. None when there is no p2pool here.
    p2pool_log: Path | None = None
    # External heartbeat (healthchecks.io, Uptime Kuma push, ...). Empty URL
    # turns it off. The URL is a secret: anyone holding it can fake pings.
    heartbeat_url: str = ""
    heartbeat_interval_secs: int = 120
    heartbeat_report_mining: bool = True
    # Alert when xmrig-proxy's wallet or pool differs from the approved one.
    pool_guard: bool = True
    pool_guard_check_secs: int = 60
    # Tell you about an internet outage once it is over.
    internet_alerts: bool = True
    weekly_summary: bool = True
    weekly_day: int = 6  # Monday is 0.
    weekly_time: tuple[int, int] = (18, 0)
    # How messages show times: "2:20 PM" and "Jan 31", or "14:20" and "31.01.".
    twelve_hour: bool = True

    @property
    def localhost_url(self) -> str:
        return "http://127.0.0.1"

    @property
    def node_script(self) -> NodeScript | None:
        """Set when monerod and p2pool are handled as one unit."""
        paths = self.software.get("p2pool")
        if paths is None or not (paths.launch_script and paths.launch_config):
            return None
        return NodeScript(
            script=paths.launch_script,
            config=paths.launch_config,
            stop_file=paths.stop_file or _stop_file(paths.launch_config, paths.main_folder),
        )

    def private_values(self) -> dict[str, str]:
        """Values that must never appear in a log, by label."""
        return {
            "telegram-token": self.telegram_token,
            "bearer-token": self.bearer_token,
            "wallet": self.wallet,
            "heartbeat-url": self.heartbeat_url,
            "rig-host": urlsplit(self.node_url).hostname or "",
            "telegram-id": str(self.telegram_id),
        }

    def api_base(self, *, closed: bool) -> str:
        """Base URL for the xmrig-proxy API, depending on its bind address."""
        return self.localhost_url if closed else self.node_url


# Block comments, then comments that take a whole line.
_PSD1_COMMENTS = re.compile(r"<#.*?#>|^[ \t]*#[^\n]*", re.DOTALL | re.MULTILINE)
_P2POOL_DATA_DIR = re.compile(
    r"""^[ \t]*(?:@\{[ \t]*)?['"]?P2PoolDataDir['"]?[ \t]*=[ \t]*(?:'([^'\n]+)'|"([^"\n]+)")""",
    re.IGNORECASE | re.MULTILINE,
)


def _stop_file(launch_config: Path, main_folder: Path) -> Path:
    """Where the launch script looks for a stop request."""
    return _p2pool_folder(launch_config, main_folder) / "stop.request"


def _p2pool_log(configured: str | None, p2pool: SoftwarePaths | None) -> Path | None:
    """p2pool writes its log to the folder it was started in."""
    configured = (configured or "").strip().strip('"')
    if configured:
        return Path(configured)
    if p2pool is None:
        return None
    folder = p2pool.main_folder
    if p2pool.launch_config is not None:
        folder = _p2pool_folder(p2pool.launch_config, folder)
    return folder / "p2pool.log"


def _p2pool_folder(launch_config: Path, main_folder: Path) -> Path:
    """The launch script's p2pool data folder, from the script's own config.

    A second copy of the path in the updater config goes stale unnoticed, and
    then a stop request lands in a folder nobody watches.
    """
    try:
        raw = launch_config.read_bytes()
    except OSError as exc:
        logger.warning("Could not read %s: %s", launch_config, exc)
        return main_folder
    wide = raw.startswith((b"\xff\xfe", b"\xfe\xff"))
    text = raw.decode("utf-16" if wide else "utf-8-sig", errors="replace").replace("\r\n", "\n")
    found = _P2POOL_DATA_DIR.search(_PSD1_COMMENTS.sub("", text))
    return Path(found.group(1) or found.group(2)) if found else main_folder


def _software_paths(config_file: Path, name: str) -> SoftwarePaths | None:
    git_url = ini.read_value(config_file, name, "GitUrl")
    versions = ini.read_value(config_file, name, "VersionsFolder")
    main = ini.read_value(config_file, name, "MainFolder")
    if not (git_url and versions and main):
        logger.warning("Incomplete [%s] section in %s; skipping", name, config_file)
        return None
    script = ini.read_value(config_file, name, "MonerodPackage")
    launch_config = ini.read_value(config_file, name, "LaunchConfig")
    stop_file = ini.read_value(config_file, name, "StopFile")
    return SoftwarePaths(
        name=name,
        git_url=git_url,
        versions_folder=Path(versions),
        main_folder=Path(main),
        launch_script=Path(script) if script else None,
        asset_pattern=ini.read_value(config_file, name, "AssetPattern") or "",
        launch_config=Path(launch_config) if launch_config else None,
        stop_file=Path(stop_file) if stop_file else None,
    )


def bootstrap() -> None:
    """Create empty config files on first run, then stop.

    Deliberately writes blank values. The old version shipped working
    production credentials as defaults, which meant a fresh checkout of the
    source contained live secrets.
    """
    if ini.exists(MAIN_CONFIG):
        return

    skeleton = {
        "MainConfig": ["Environment", "Wallet", "TelegramId"],
        "TelegramConfig": ["TokenPROD", "TokenDEV"],
        "APIConfig": [
            "MainNodeURL",
            "XmrigProxyNodePort",
            "XmrigProxyApiPort",
            "BearerTokenPROD",
            "BearerTokenDEV",
        ],
        "Temperature": ["LibraryFolder", "CpuSensorNames", "VrmSensorNames"],
        "MoneroOcean": ["Miners"],
        "Updater": ["RequireChecksum"],
        "Alerts": [
            "Enabled",
            "CheckIntervalSecs",
            "TempWarnCelsius",
            "TempClearCelsius",
            "TempCriticalCelsius",
            "TempCriticalAction",
            "ProxyDownAfterChecks",
            "DiskWarnGiB",
            "VrmClearCelsius",
            "VrmWarnCelsius",
            "VrmCriticalCelsius",
        ],
    }
    for section, keys in skeleton.items():
        for key in keys:
            ini.set_value(MAIN_CONFIG, section, key, "")
    ini.set_value(MAIN_CONFIG, "MainConfig", "Environment", "PROD")
    ini.set_value(MAIN_CONFIG, "APIConfig", "XmrigProxyNodePort", "18089")
    ini.set_value(MAIN_CONFIG, "APIConfig", "XmrigProxyApiPort", "15666")
    ini.set_value(MAIN_CONFIG, "Temperature", "LibraryFolder", "sensors")
    ini.set_value(MAIN_CONFIG, "Updater", "RequireChecksum", "True")
    for key, value in (
        ("Enabled", "True"),
        ("CheckIntervalSecs", "120"),
        ("TempWarnCelsius", "80"),
        ("TempClearCelsius", "75"),
        ("TempCriticalCelsius", "95"),
        ("TempCriticalAction", "none"),
        ("ProxyDownAfterChecks", "3"),
        ("DiskWarnGiB", "20"),
        ("VrmClearCelsius", "70"),
        ("VrmWarnCelsius", "90"),
        ("VrmCriticalCelsius", "105"),
    ):
        ini.set_value(MAIN_CONFIG, "Alerts", key, value)

    raise ConfigError(
        f"Created {MAIN_CONFIG} with empty values. Fill it in and start again. "
        f"See docs/CONFIGURATION.md."
    )


# Default paths written into a freshly generated updater config. PROD and DEV
# differ only in the root folder.
_UPDATER_TEMPLATE: dict[str, dict[str, str]] = {
    "p2pool": {
        "GitUrl": "https://api.github.com/repos/SChernykh/p2pool/releases/latest",
        "VersionsFolder": r"{root}\p2pool\versions",
        "MainFolder": r"{root}\p2pool",
        "MonerodPackage": r"{root}\p2pool\start.ps1",
    },
    "xmrig": {
        "GitUrl": "https://api.github.com/repos/xmrig/xmrig/releases/latest",
        "VersionsFolder": r"{root}\xmrig\versions",
        "MainFolder": r"{root}\xmrig",
    },
    "xmrig-proxy": {
        "GitUrl": "https://api.github.com/repos/xmrig/xmrig-proxy/releases/latest",
        "VersionsFolder": r"{root}\xmrig-proxy\versions",
        "MainFolder": r"{root}\xmrig-proxy",
    },
    "monerod": {
        "GitUrl": "https://api.github.com/repos/monero-project/monero/releases/latest",
        "VersionsFolder": r"{root}\monerod\versions",
        "MainFolder": r"{root}\monerod",
    },
}

UPDATER_DEFAULT_ROOTS = {"PROD": r"c:\MONERO", "DEV": r"c:\MONERO\dev"}


def bootstrap_updater(environment: str) -> bool:
    """Write an updater config template if the file is missing.

    Returns True if a template was created. The bot keeps running: a template
    with unverified paths is better than a hard failure, and the /updater menu
    hides any package whose folders do not resolve.
    """
    target = PROD_CONFIG if environment == "PROD" else DEV_CONFIG
    if ini.exists(target):
        return False

    root = UPDATER_DEFAULT_ROOTS.get(environment, r"c:\MONERO")
    for section, keys in _UPDATER_TEMPLATE.items():
        for key, value in keys.items():
            ini.set_value(target, section, key, value.format(root=root))

    logger.warning(
        "Created %s from a template using %s as the root. Check the paths match "
        "your installation before running /updater.",
        target,
        root,
    )
    return True


SENSOR_FOLDER_README = """\
Put hardware monitoring libraries in this folder.

RigMon looks here first for a .NET monitoring library, so the DLLs stay out of
the main bot directory.

Recommended: LibreHardwareMonitor (maintained fork of OpenHardwareMonitor).

  1. Download LibreHardwareMonitor.zip from
     https://github.com/LibreHardwareMonitor/LibreHardwareMonitor/releases
  2. Unblock the zip BEFORE extracting. Windows marks downloaded files and
     .NET silently refuses to load a blocked assembly:

       Unblock-File .\\LibreHardwareMonitor.zip

  3. Extract everything into this folder, then unblock again for safety:

       Expand-Archive .\\LibreHardwareMonitor.zip -DestinationPath . -Force
       Get-ChildItem . -Recurse -Filter *.dll | Unblock-File

Copy EVERY .dll, not just LibreHardwareMonitorLib.dll. It depends on
HidSharp.dll and, since 0.9.6, System.IO.Ports.dll and System.Management.dll.
A missing dependency loads fine and then fails when sensors are read, which
looks exactly like "no sensors available".

OpenHardwareMonitorLib.dll also works but has had no release since 2020, so it
does not recognise AMD Zen 3 or newer, or Intel Alder Lake or newer. On those
parts it reports a plausible-looking but meaningless number.

Verify with:  python -m rigmon.diagnose
"""


def bootstrap_sensor_folder(folder: Path) -> None:
    """Create the sensor library folder with instructions, if absent."""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        readme = folder / "README.txt"
        if not readme.exists():
            readme.write_text(SENSOR_FOLDER_README, encoding="utf-8")
            logger.info("Created sensor library folder at %s", folder)
    except OSError as exc:
        logger.warning("Could not create the sensor folder %s: %s", folder, exc)


def bootstrap_watcher() -> None:
    """Create the watcher config on first run. Safe to call repeatedly."""
    if ini.exists(WATCHER_CONFIG):
        return
    ini.set_value(WATCHER_CONFIG, "WatcherActive", "Active", "False")
    ini.set_value(
        WATCHER_CONFIG, "WatcherActive", "CheckIntervalSecs", str(DEFAULT_CHECK_INTERVAL_SECS)
    )
    ini.set_value(WATCHER_CONFIG, "MinersToWatch", "Miners", "")
    logger.info("Created default watcher config at %s", WATCHER_CONFIG)


def load() -> Settings:
    """Read and validate all configuration. Raises ConfigError on any problem."""
    bootstrap()
    bootstrap_watcher()

    environment = (_get("MainConfig", "Environment") or "PROD").upper()
    if environment not in {"PROD", "DEV"}:
        raise ConfigError(f"Environment must be PROD or DEV, got {environment!r}")

    suffix = environment
    telegram_token = _require("TelegramConfig", f"Token{suffix}")
    bearer_token = _require("APIConfig", f"BearerToken{suffix}")

    raw_id = _require("MainConfig", "TelegramId")
    try:
        telegram_id = int(raw_id)
    except ValueError as exc:
        raise ConfigError(f"TelegramId must be an integer, got {raw_id!r}") from exc

    node_url = _require("APIConfig", "MainNodeURL").rstrip("/")
    if node_url.startswith("http://") and not node_url.startswith("http://127."):
        logger.warning(
            "MainNodeURL uses plain HTTP. The bearer token is sent in "
            "cleartext whenever the API is open. Use HTTPS or keep the API closed "
            "and reach the rig over VPN."
        )

    bootstrap_updater(environment)
    updater_config = PROD_CONFIG if environment == "PROD" else DEV_CONFIG
    software: dict[str, SoftwarePaths] = {}
    for name in ("p2pool", "xmrig", "xmrig-proxy", "monerod"):
        paths = _software_paths(updater_config, name)
        if paths:
            software[name] = paths

    alerts = AlertSettings(
        enabled=ini.read_bool(MAIN_CONFIG, "Alerts", "Enabled", True),
        check_interval_secs=max(30, ini.read_int(MAIN_CONFIG, "Alerts", "CheckIntervalSecs", 120)),
        temp_warn_c=_read_float("Alerts", "TempWarnCelsius", 80.0),
        temp_clear_c=_read_float("Alerts", "TempClearCelsius", 75.0),
        temp_critical_c=_read_float("Alerts", "TempCriticalCelsius", 95.0),
        temp_critical_action=(
            _get("Alerts", "TempCriticalAction") or "none"
        ).strip().lower(),
        proxy_down_after_checks=max(
            1, ini.read_int(MAIN_CONFIG, "Alerts", "ProxyDownAfterChecks", 3)
        ),
        disk_warn_gib=_read_float("Alerts", "DiskWarnGiB", 20.0),
        vrm_clear_c=_read_float("Alerts", "VrmClearCelsius", 70.0),
        vrm_warn_c=_read_float("Alerts", "VrmWarnCelsius", 90.0),
        vrm_critical_c=_read_float("Alerts", "VrmCriticalCelsius", 105.0),
    ).validate()

    # No default sensor names. Selection is automatic and vendor-neutral; this
    # is an override for the rare board where the automatic choice is wrong.
    sensor_names = ini.read_list(MAIN_CONFIG, "Temperature", "CpuSensorNames")
    vrm_names = ini.read_list(MAIN_CONFIG, "Temperature", "VrmSensorNames")

    folder_raw = _get("Temperature", "LibraryFolder") or "sensors"
    library_folder = Path(folder_raw.strip('"'))
    if not library_folder.is_absolute():
        library_folder = BASE_DIR / library_folder
    library_folder = library_folder.resolve()
    bootstrap_sensor_folder(library_folder)

    return Settings(
        environment=environment,
        home=BASE_DIR,
        telegram_token=telegram_token,
        telegram_id=telegram_id,
        wallet=_require("MainConfig", "Wallet"),
        node_url=node_url,
        node_port=ini.read_int(MAIN_CONFIG, "APIConfig", "XmrigProxyNodePort", 18089),
        api_port=ini.read_int(MAIN_CONFIG, "APIConfig", "XmrigProxyApiPort", 15666),
        bearer_token=bearer_token,
        sensor_library_folder=library_folder,
        cpu_sensor_names=tuple(sensor_names),
        vrm_sensor_names=tuple(vrm_names),
        moneroocean_miners=tuple(ini.read_list(MAIN_CONFIG, "MoneroOcean", "Miners")),
        require_checksum=ini.read_bool(MAIN_CONFIG, "Updater", "RequireChecksum", True),
        alerts=alerts,
        software=software,
        supervisor=_load_supervisor(),
        maintenance_quiet_secs=max(
            0, ini.read_int(MAIN_CONFIG, "Alerts", "MaintenanceQuietSecs", 180)
        ),
        auto_unblock_sensor_dlls=ini.read_bool(
            MAIN_CONFIG, "Temperature", "AutoUnblock", True
        ),
        payout_alerts=ini.read_bool(MAIN_CONFIG, "MoneroOcean", "PayoutAlerts", True),
        # Payouts arrive a few times a day at most; checking more often than
        # every five minutes only adds load on the pool's API.
        payout_check_secs=max(
            300, ini.read_int(MAIN_CONFIG, "MoneroOcean", "PayoutCheckSecs", 900)
        ),
        p2pool_log=_p2pool_log(_get("P2Pool", "LogFile"), software.get("p2pool")),
        heartbeat_url=_heartbeat_url(),
        heartbeat_interval_secs=max(
            30, ini.read_int(MAIN_CONFIG, "Heartbeat", "IntervalSecs", 120)
        ),
        heartbeat_report_mining=ini.read_bool(
            MAIN_CONFIG, "Heartbeat", "ReportMining", True
        ),
        pool_guard=ini.read_bool(MAIN_CONFIG, "WalletGuard", "Enabled", True),
        pool_guard_check_secs=max(
            30, ini.read_int(MAIN_CONFIG, "WalletGuard", "CheckIntervalSecs", 60)
        ),
        internet_alerts=ini.read_bool(MAIN_CONFIG, "Reports", "InternetAlerts", True),
        weekly_summary=ini.read_bool(MAIN_CONFIG, "Reports", "WeeklySummary", True),
        weekly_day=_weekday(_get("Reports", "WeeklySummaryDay")),
        weekly_time=_time_of_day(_get("Reports", "WeeklySummaryTime")),
        twelve_hour=(_get("MainConfig", "TimeFormat") or "12").strip() != "24",
    )


def _weekday(raw: str | None) -> int:
    """6 for "Sunday" or "sun". A typo must not keep the bot from starting."""
    text = (raw or "").strip().lower()
    for index, name in enumerate(WEEKDAYS):
        if len(text) >= 3 and name.lower().startswith(text):
            return index
    if text:
        logger.warning("[Reports] WeeklySummaryDay %r is not a weekday; using Sunday", raw)
    return 6


def _time_of_day(raw: str | None) -> tuple[int, int]:
    """(18, 0) for "18:00"."""
    text = (raw or "").strip()
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", text)
    if match and int(match[1]) < 24 and int(match[2]) < 60:
        return int(match[1]), int(match[2])
    if text:
        logger.warning("[Reports] WeeklySummaryTime %r is not a time; using 18:00", raw)
    return 18, 0


def _heartbeat_url() -> str:
    """The heartbeat URL, or "" if unset or unusable.

    A bad URL turns the heartbeat off with a warning rather than stopping the
    bot: the monitoring must not be what keeps the monitor from starting.
    The URL itself is never logged; it works like a password.
    """
    raw = (_get("Heartbeat", "Url") or "").strip().strip('"')
    if not raw:
        return ""
    if not raw.lower().startswith(("https://", "http://")):
        logger.warning(
            "[Heartbeat] Url must start with https:// — the heartbeat is off "
            "until it does."
        )
        return ""
    return raw.rstrip("/")


def _load_supervisor() -> SupervisorSettings:
    listed = ini.read_list(MAIN_CONFIG, "Supervisor", "Processes")
    return SupervisorSettings(
        enabled=ini.read_bool(MAIN_CONFIG, "Supervisor", "Enabled", False),
        check_interval_secs=max(
            30, ini.read_int(MAIN_CONFIG, "Supervisor", "CheckIntervalSecs", 60)
        ),
        processes=tuple(name.strip().lower() for name in listed) or SUPERVISABLE,
        missing_checks=max(
            1, ini.read_int(MAIN_CONFIG, "Supervisor", "MissingChecks", 2)
        ),
        max_restarts=ini.read_int(MAIN_CONFIG, "Supervisor", "MaxRestarts", 3),
        window_secs=max(
            60, ini.read_int(MAIN_CONFIG, "Supervisor", "WindowSecs", 3600)
        ),
    ).validate()
