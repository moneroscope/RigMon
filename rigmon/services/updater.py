"""Downloading and installing mining software from GitHub releases.

Everything in this module blocks. Handlers must call it via
``asyncio.to_thread``.

Fixes over ``updater.py``:

* ``zipfile.extractall`` honours ``../`` and absolute paths in archive
  entries, so a hostile or corrupted archive could write anywhere the process
  could reach — and this process runs elevated. :func:`safe_extract` validates
  every member first.
* Downloaded executables were never verified. Checksums are now fetched from
  the release and compared. Controlled by ``[Updater] RequireChecksum``,
  which defaults to True; set it to False to install unverified binaries
  anyway (logged loudly).
* ``update_software`` returned True unconditionally while every helper's
  return value was discarded, so failed updates reported success to the
  operator. Each step is checked.
* ``get_latest_file`` picked the newest file by modification time rather than
  the file just downloaded. The download path is threaded through instead.
* No request had a timeout.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import httpx

from rigmon.settings import SoftwarePaths

logger = logging.getLogger(__name__)

DOWNLOAD_TIMEOUT = httpx.Timeout(120.0, connect=10.0)
API_TIMEOUT = httpx.Timeout(30.0, connect=10.0)

# Release asset names that look like checksum manifests.
_CHECKSUM_NAMES = re.compile(r"(sha256|checksum)", re.IGNORECASE)
_SHA256_RE = re.compile(r"\b([a-fA-F0-9]{64})\b")

# Release asset names change. XMRig went from "xmrig-6.x-gcc-win64.zip" to
# "xmrig-6.x-windows-gcc-x64.zip", which silently broke matching on a fixed
# substring. Assets are scored on what they are instead: a Windows 64-bit zip,
# never ARM, with a per-package build preference.
#
# The preference preserves the original bot's choice of the GCC build for
# XMRig, which is often faster for RandomX than the MSVC one.
BUILD_PREFERENCE: dict[str, tuple[str, ...]] = {
    "xmrig": ("gcc",),
    "xmrig-proxy": (),
    "p2pool": (),
}

_WINDOWS_TOKENS = ("windows", "win64", "win-", "-win")
_X64_TOKENS = ("x64", "win64", "amd64", "x86_64")
_EXCLUDE_TOKENS = ("arm", "aarch", "linux", "macos", "freebsd", "x86_32", "win32")


def score_asset(name: str, preferred: tuple[str, ...] = ()) -> int:
    """Score a release asset as a Windows x64 build. 0 means unusable."""
    lowered = name.lower()

    if not lowered.endswith(".zip"):
        return 0
    if any(token in lowered for token in _EXCLUDE_TOKENS):
        return 0
    if not any(token in lowered for token in _WINDOWS_TOKENS):
        return 0
    if not any(token in lowered for token in _X64_TOKENS):
        return 0

    score = 100
    if preferred:
        # A preferred build wins; a non-preferred Windows x64 zip is still
        # usable, just second choice.
        score += 50 if any(token in lowered for token in preferred) else 0
    return score


def select_asset(assets: list[dict], software: str, override: str = "") -> dict | None:
    """Pick the best Windows x64 asset, or None if the release has none."""
    if override:
        for asset in assets:
            if override.lower() in asset.get("name", "").lower():
                return asset
        logger.warning(
            "[%s] AssetPattern %r matched nothing; falling back to automatic "
            "selection",
            software,
            override,
        )

    preferred = BUILD_PREFERENCE.get(software, ())
    scored = [
        (score_asset(asset.get("name", ""), preferred), asset) for asset in assets
    ]
    usable = [(score, asset) for score, asset in scored if score > 0]
    if not usable:
        return None
    return max(usable, key=lambda pair: pair[0])[1]


class UpdateError(RuntimeError):
    """Raised when an update cannot be completed safely."""


@dataclass(frozen=True, slots=True)
class UpdateResult:
    """Outcome of one update attempt, for reporting back to the operator."""

    software: str
    success: bool
    detail: str
    version: str = ""

    @classmethod
    def failed(cls, software: str, detail: str) -> UpdateResult:
        logger.error("[update:%s] %s", software, detail)
        return cls(software=software, success=False, detail=detail)


# --- Archive handling -------------------------------------------------------

def safe_extract(archive: Path, destination: Path) -> Path:
    """Extract a zip archive, rejecting any member that escapes ``destination``.

    Raises UpdateError rather than extracting a traversal path.
    """
    destination = destination.resolve()
    destination.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(archive) as zf:
        for member in zf.infolist():
            target = (destination / member.filename).resolve()
            if not target.is_relative_to(destination):
                raise UpdateError(
                    f"Archive {archive.name} contains an unsafe path: {member.filename!r}"
                )
        zf.extractall(destination)

    logger.info("Extracted %s to %s", archive.name, destination)
    return destination


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def find_executable(root: Path, name: str) -> Path | None:
    """Locate ``<name>.exe`` anywhere under ``root``, preferring shallow paths."""
    matches = sorted(root.rglob(f"{name}.exe"), key=lambda p: len(p.parts))
    return matches[0] if matches else None


# --- GitHub release lookup --------------------------------------------------

@dataclass(frozen=True, slots=True)
class ReleaseAsset:
    name: str
    url: str
    expected_sha256: str | None = None
    version: str = ""


def _fetch_release(git_url: str) -> dict:
    with httpx.Client(timeout=API_TIMEOUT, follow_redirects=True) as client:
        response = client.get(git_url, headers={"Accept": "application/vnd.github+json"})
        if response.status_code == 403:
            # GitHub allows 60 unauthenticated API requests per hour per IP.
            # Reporting this as "could not reach GitHub" sends you looking at
            # your network for an hour-long, self-clearing limit.
            remaining = response.headers.get("x-ratelimit-remaining")
            reset = response.headers.get("x-ratelimit-reset")
            if remaining == "0":
                raise UpdateError(
                    "GitHub API rate limit reached (60 requests per hour for "
                    "unauthenticated clients). It resets automatically"
                    + (f" at unix time {reset}." if reset else ".")
                )
            raise UpdateError(f"GitHub returned 403 Forbidden: {response.text[:200]}")
        response.raise_for_status()
        return response.json()


def _checksum_from_manifest(assets: list[dict], target_name: str) -> str | None:
    """Download any checksum manifest in the release and find our entry."""
    manifests = [
        asset
        for asset in assets
        if _CHECKSUM_NAMES.search(asset.get("name", ""))
        and not asset.get("name", "").endswith(".asc")
        and not asset.get("name", "").endswith(".sig")
    ]
    if not manifests:
        return None

    with httpx.Client(timeout=API_TIMEOUT, follow_redirects=True) as client:
        for manifest in manifests:
            try:
                body = client.get(manifest["browser_download_url"]).text
            except httpx.HTTPError as exc:
                logger.warning("Could not fetch %s: %s", manifest.get("name"), exc)
                continue
            for line in body.splitlines():
                if target_name in line:
                    match = _SHA256_RE.search(line)
                    if match:
                        logger.info(
                            "Found checksum for %s in %s", target_name, manifest.get("name")
                        )
                        return match.group(1).lower()
    return None


def resolve_release_asset(
    git_url: str, software: str, asset_pattern: str = ""
) -> ReleaseAsset:
    """Find the Windows x64 archive for the latest release, plus its checksum."""
    payload = _fetch_release(git_url)
    version = str(payload.get("tag_name") or payload.get("name") or "")
    assets = payload.get("assets") or []

    asset = select_asset(assets, software, asset_pattern)
    if asset is None:
        raise UpdateError(
            f"No Windows x64 zip in the latest {software} release. "
            f"Available: {[a.get('name') for a in assets]}"
        )
    name = asset["name"]
    return ReleaseAsset(
        name=name,
        url=asset["browser_download_url"],
        expected_sha256=_checksum_from_manifest(assets, name),
        version=version,
    )


def resolve_monerod_asset(git_url: str) -> ReleaseAsset:
    """Monero publishes its Windows binary as a link inside the release body.

    The body also contains a hash table, so we look for a 64-hex string near
    the Windows 64-bit entry.
    """
    payload = _fetch_release(git_url)
    body = payload.get("body") or ""
    version = str(payload.get("tag_name") or "")

    match = re.search(r"\[Windows,?\s*64-?bit\]\((\S+?)\)", body, re.IGNORECASE)
    if not match:
        raise UpdateError("No Windows 64-bit download link found in the monerod release body")
    url = match.group(1)

    # Look for a sha256 on the same line or the two lines that follow.
    checksum: str | None = None
    lines = body.splitlines()
    for index, line in enumerate(lines):
        if url in line:
            window = " ".join(lines[index : index + 3])
            found = _SHA256_RE.search(window)
            if found:
                checksum = found.group(1).lower()
            break

    return ReleaseAsset(
        name=url.rsplit("/", 1)[-1],
        url=url,
        expected_sha256=checksum,
        version=version,
    )


# --- Download and install ---------------------------------------------------

def download(asset: ReleaseAsset, destination_folder: Path) -> Path:
    """Stream an asset to disk and return its path."""
    destination_folder.mkdir(parents=True, exist_ok=True)
    target = destination_folder / asset.name
    partial = target.with_suffix(target.suffix + ".part")

    with httpx.Client(timeout=DOWNLOAD_TIMEOUT, follow_redirects=True) as client:
        with client.stream("GET", asset.url) as response:
            response.raise_for_status()
            with open(partial, "wb") as handle:
                for chunk in response.iter_bytes(chunk_size=1 << 16):
                    handle.write(chunk)

    partial.replace(target)
    logger.info("Downloaded %s (%d bytes)", target.name, target.stat().st_size)
    return target


def verify(archive: Path, asset: ReleaseAsset, *, required: bool) -> bool:
    """Compare the archive against the release checksum.

    With ``required=False`` an absent checksum is accepted, and the computed
    digest is logged so you can record it. A *mismatched* checksum always
    fails, regardless of this flag.
    """
    actual = sha256_of(archive)

    if asset.expected_sha256 is None:
        if required:
            logger.error(
                "No checksum published for %s. Computed sha256 is %s. "
                "Set [Updater] RequireChecksum = False to install anyway.",
                asset.name,
                actual,
            )
            return False
        logger.warning(
            "Installing %s without checksum verification. Computed sha256: %s",
            asset.name,
            actual,
        )
        return True

    if actual != asset.expected_sha256:
        logger.error(
            "Checksum mismatch for %s: expected %s, got %s. Refusing to install.",
            asset.name,
            asset.expected_sha256,
            actual,
        )
        return False

    logger.info("Checksum verified for %s", asset.name)
    return True


_last_errors: dict[str, str] = {}


def last_error(software: str) -> str | None:
    """Why the most recent lookup for this package failed."""
    return _last_errors.get(software)


def peek_latest(paths: SoftwarePaths) -> ReleaseAsset | None:
    """Look up the latest release without downloading anything.

    Lets the confirmation step name the exact version you are about to install,
    rather than asking you to approve an unspecified "latest".

    Blocking; call from a worker thread.
    """
    try:
        if paths.name == "monerod":
            asset = resolve_monerod_asset(paths.git_url)
        else:
            asset = resolve_release_asset(
                paths.git_url, paths.name, paths.asset_pattern
            )
    except (httpx.HTTPError, UpdateError, KeyError, ValueError) as exc:
        logger.error("[peek:%s] could not resolve the latest release: %s", paths.name, exc)
        _last_errors[paths.name] = str(exc)
        return None
    _last_errors.pop(paths.name, None)
    return asset


VERSION_SUFFIX = ".version.json"


def version_path(paths: SoftwarePaths) -> Path:
    """Where the installed release tag is recorded, next to the executable."""
    return paths.main_folder / f"{paths.name}{VERSION_SUFFIX}"


def write_version(paths: SoftwarePaths, asset: ReleaseAsset) -> None:
    """Record what was just installed. Failure is logged, never fatal."""
    document = {
        "version": asset.version,
        "asset": asset.name,
        "sha256": asset.expected_sha256,
        "installed_at": datetime.now(tz=timezone.utc).isoformat(timespec="seconds"),
    }
    try:
        version_path(paths).write_text(json.dumps(document, indent=2), encoding="utf-8")
    except OSError as exc:
        logger.warning("[update:%s] could not record the installed version: %s", paths.name, exc)


def read_version(paths: SoftwarePaths) -> str | None:
    """The release tag recorded at install time, or None."""
    try:
        document = json.loads(version_path(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(document, dict):
        return None
    value = document.get("version")
    return str(value) if value else None


def installed_version(paths: SoftwarePaths) -> str | None:
    """What is installed, as precisely as we know it.

    The release tag when this bot installed it. Otherwise the executable's
    date — which is the date inside the release archive, since ``copy2``
    preserves it, not the date of the update. Labelled as such, so a date is
    never mistaken for a version.
    """
    recorded = read_version(paths)
    if recorded:
        return recorded
    exe = paths.executable
    try:
        if not exe.is_file():
            return None
        stamp = datetime.fromtimestamp(exe.stat().st_mtime, tz=timezone.utc)
        return f"unknown (binary dated {stamp.strftime('%Y-%m-%d')})"
    except OSError:
        return None


def same_version(installed: str | None, latest: str | None) -> bool:
    """Whether two release tags name the same version, ignoring a 'v' prefix."""
    if not installed or not latest:
        return False
    return installed.strip().lower().lstrip("v") == latest.strip().lower().lstrip("v")


def install(paths: SoftwarePaths, *, require_checksum: bool) -> UpdateResult:
    """Download, verify, extract and install the latest release.

    Extraction goes into a timestamped folder under ``versions_folder`` so
    concurrent or repeated runs cannot pick up each other's files.
    """
    name = paths.name
    try:
        asset = (
            resolve_monerod_asset(paths.git_url)
            if name == "monerod"
            else resolve_release_asset(paths.git_url, name, paths.asset_pattern)
        )
    except (httpx.HTTPError, UpdateError, KeyError, ValueError) as exc:
        return UpdateResult.failed(name, f"Could not resolve the latest release: {exc}")

    try:
        archive = download(asset, paths.versions_folder)
    except (httpx.HTTPError, OSError) as exc:
        return UpdateResult.failed(name, f"Download failed: {exc}")

    if not verify(archive, asset, required=require_checksum):
        return UpdateResult.failed(name, "Checksum verification failed; see the log")

    stamp = datetime.now(tz=timezone.utc).strftime("%Y%m%d-%H%M%S")
    extract_dir = paths.versions_folder / f"{name}-{stamp}"
    try:
        safe_extract(archive, extract_dir)
    except (UpdateError, zipfile.BadZipFile, OSError) as exc:
        return UpdateResult.failed(name, f"Extraction failed: {exc}")

    source = find_executable(extract_dir, name)
    if source is None:
        return UpdateResult.failed(name, f"{name}.exe not found in the extracted archive")

    try:
        paths.main_folder.mkdir(parents=True, exist_ok=True)
        backup = backup_path(paths)
        if paths.executable.is_file():
            shutil.copy2(paths.executable, backup)
            # The version record travels with the backup, so a rollback can
            # say what it restored. Absent on the first update, which is fine.
            _copy_or_remove(version_path(paths), _backup_version_path(paths))
        shutil.copy2(source, paths.executable)
    except OSError as exc:
        return UpdateResult.failed(name, f"Could not install the new binary: {exc}")

    write_version(paths, asset)
    prune_versions(paths)

    detail = f"installed {asset.version or 'latest'}" if asset.version else "installed"
    logger.info("[update:%s] %s from %s", name, detail, asset.name)
    return UpdateResult(software=name, success=True, detail=detail, version=asset.version)


# --- Rollback ---------------------------------------------------------------

BACKUP_SUFFIX = ".exe.previous"


def backup_path(paths: SoftwarePaths) -> Path:
    return paths.main_folder / f"{paths.name}{BACKUP_SUFFIX}"


def _backup_version_path(paths: SoftwarePaths) -> Path:
    return paths.main_folder / f"{paths.name}{VERSION_SUFFIX}.previous"


def _copy_or_remove(source: Path, target: Path) -> None:
    """Mirror ``source`` onto ``target``: copy it, or delete ``target`` if absent.

    Leaving a stale target behind would label a binary with another build's
    version.
    """
    if source.is_file():
        shutil.copy2(source, target)
    else:
        target.unlink(missing_ok=True)


def has_backup(paths: SoftwarePaths) -> bool:
    """Whether a previous version is available to roll back to."""
    try:
        return backup_path(paths).is_file()
    except OSError:
        return False


def backup_age_secs(paths: SoftwarePaths) -> float | None:
    """How long ago the backup was taken, for showing in the menu."""
    backup = backup_path(paths)
    try:
        if not backup.is_file():
            return None
        return max(0.0, datetime.now(tz=timezone.utc).timestamp() - backup.stat().st_mtime)
    except OSError:
        return None


def rollback(paths: SoftwarePaths) -> UpdateResult:
    """Restore the previous binary kept aside during the last update.

    Every install copies the outgoing executable to ``<name>.exe.previous``.
    Nothing read it before this, so a broken update meant copying files by hand
    at exactly the moment mining was down.

    The backup is left in place afterwards, so rolling back twice is a no-op
    rather than flip-flopping between versions. Run /updater again to move
    forward.
    """
    name = paths.name
    backup = backup_path(paths)

    if not backup.is_file():
        return UpdateResult.failed(
            name, "No previous version is stored; nothing to roll back to."
        )

    try:
        # Keep the version being replaced, so a rollback is itself undoable
        # without a network round trip.
        if paths.executable.is_file():
            shutil.copy2(paths.executable, paths.main_folder / f"{name}.exe.rolledback")
            _copy_or_remove(
                version_path(paths),
                paths.main_folder / f"{name}{VERSION_SUFFIX}.rolledback",
            )
        shutil.copy2(backup, paths.executable)
        _copy_or_remove(_backup_version_path(paths), version_path(paths))
    except OSError as exc:
        return UpdateResult.failed(name, f"Could not restore the previous binary: {exc}")

    restored = read_version(paths)
    logger.info("[rollback:%s] restored %s (%s)", name, backup.name, restored or "version unknown")
    detail = (
        f"rolled back to {restored}" if restored else "rolled back to the previous version"
    )
    return UpdateResult(software=name, success=True, detail=detail, version=restored or "")


def prune_versions(paths: SoftwarePaths, keep: int = 3) -> int:
    """Delete all but the newest ``keep`` downloads and extraction folders.

    Every update leaves a zip and a timestamped directory. Across four packages
    over a year that is real disk on a machine that also stores a blockchain.
    Returns how many entries were removed.
    """
    folder = paths.versions_folder
    if not folder.is_dir():
        return 0

    removed = 0
    # Zips and extraction folders are pruned independently, so keeping three of
    # each does not let one crowd out the other.
    #
    # The type filter is load-bearing: extraction folders are named
    # "xmrig-20260826-193000" and release archives "xmrig-6.21.0-gcc-win64.zip",
    # so the folder glob matches the zips too. Without the is_dir/is_file
    # check the folder pass deletes archives the zip pass just decided to keep.
    passes = (
        ("*.zip", lambda item: item.is_file()),
        (f"{paths.name}-*", lambda item: item.is_dir()),
    )
    for pattern, keep_type in passes:
        try:
            entries = sorted(
                (item for item in folder.glob(pattern) if item.exists() and keep_type(item)),
                key=lambda item: item.stat().st_mtime,
                reverse=True,
            )
        except OSError as exc:
            logger.warning("[prune:%s] could not list %s: %s", paths.name, folder, exc)
            continue

        for stale in entries[keep:]:
            try:
                if stale.is_dir():
                    shutil.rmtree(stale)
                else:
                    stale.unlink()
                removed += 1
            except OSError as exc:
                logger.warning("[prune:%s] could not remove %s: %s", paths.name, stale, exc)

    if removed:
        logger.info("[prune:%s] removed %d stale entries", paths.name, removed)
    return removed
