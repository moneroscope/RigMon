"""Rollback and version-pruning tests.

Every install kept a `.exe.previous` backup that nothing ever read, so a broken
update meant copying files by hand while mining was down.
"""

from __future__ import annotations

import pytest

from rigmon.services import updater
from rigmon.settings import SoftwarePaths


@pytest.fixture
def paths(tmp_path):
    main = tmp_path / "xmrig"
    versions = main / "versions"
    main.mkdir(parents=True)
    versions.mkdir(parents=True)
    return SoftwarePaths(
        name="xmrig",
        git_url="https://example/releases/latest",
        versions_folder=versions,
        main_folder=main,
    )


def test_has_backup_is_false_initially(paths):
    assert updater.has_backup(paths) is False
    assert updater.backup_age_secs(paths) is None


def test_rollback_without_a_backup_fails_cleanly(paths):
    result = updater.rollback(paths)
    assert result.success is False
    assert "nothing to roll back" in result.detail.lower()


def test_rollback_restores_the_previous_binary(paths):
    paths.executable.write_bytes(b"new broken build")
    updater.backup_path(paths).write_bytes(b"old working build")

    result = updater.rollback(paths)
    assert result.success is True
    assert paths.executable.read_bytes() == b"old working build"


def test_rollback_keeps_the_replaced_version(paths):
    """So a rollback is itself undoable without a network round trip."""
    paths.executable.write_bytes(b"new")
    updater.backup_path(paths).write_bytes(b"old")
    updater.rollback(paths)
    assert (paths.main_folder / "xmrig.exe.rolledback").read_bytes() == b"new"


def test_rolling_back_twice_is_idempotent(paths):
    paths.executable.write_bytes(b"new")
    updater.backup_path(paths).write_bytes(b"old")
    updater.rollback(paths)
    updater.rollback(paths)
    assert paths.executable.read_bytes() == b"old"


def test_backup_age_is_reported_once_one_exists(paths):
    updater.backup_path(paths).write_bytes(b"old")
    age = updater.backup_age_secs(paths)
    assert age is not None
    assert age >= 0


# --- Installed version record --------------------------------------------------

def _asset(version):
    return updater.ReleaseAsset(name=f"xmrig-{version}.zip", url="u", version=version)


def test_installed_version_prefers_the_recorded_tag(paths):
    paths.executable.write_bytes(b"exe")
    updater.write_version(paths, _asset("v6.22.1"))
    assert updater.installed_version(paths) == "v6.22.1"


def test_without_a_record_the_date_is_labelled_as_a_date(paths):
    """A bare date read like a version, and it was the archive's date anyway."""
    paths.executable.write_bytes(b"exe")
    shown = updater.installed_version(paths)
    assert shown.startswith("unknown (binary dated ")


def test_nothing_installed_shows_nothing(paths):
    assert updater.installed_version(paths) is None


def test_a_corrupt_record_falls_back_to_the_date(paths):
    paths.executable.write_bytes(b"exe")
    updater.version_path(paths).write_text("{not json", encoding="utf-8")
    assert updater.installed_version(paths).startswith("unknown")


def test_rollback_restores_the_previous_version_record(paths):
    paths.executable.write_bytes(b"new")
    updater.write_version(paths, _asset("v6.22.1"))
    updater.backup_path(paths).write_bytes(b"old")
    updater.write_version(paths, _asset("v6.21.0"))
    (paths.main_folder / "xmrig.version.json.previous").write_bytes(
        updater.version_path(paths).read_bytes()
    )
    updater.write_version(paths, _asset("v6.22.1"))

    result = updater.rollback(paths)
    assert result.success is True
    assert updater.installed_version(paths) == "v6.21.0"
    assert "v6.21.0" in result.detail


def test_rollback_without_a_previous_record_clears_the_current_one(paths):
    """Otherwise the old binary would be labelled with the new version."""
    paths.executable.write_bytes(b"new")
    updater.write_version(paths, _asset("v6.22.1"))
    updater.backup_path(paths).write_bytes(b"old")

    updater.rollback(paths)
    assert updater.read_version(paths) is None


@pytest.mark.parametrize(
    "installed,latest,same",
    [
        ("v6.22.1", "v6.22.1", True),
        ("6.22.1", "v6.22.1", True),
        ("v6.22.0", "v6.22.1", False),
        ("unknown (binary dated 2026-01-15)", "v6.22.1", False),
        (None, "v6.22.1", False),
    ],
)
def test_same_version(installed, latest, same):
    assert updater.same_version(installed, latest) is same


# --- Pruning ----------------------------------------------------------------

def _make_versions(paths, zips: int, folders: int):
    import os
    import time

    now = time.time()
    for index in range(zips):
        target = paths.versions_folder / f"xmrig-{index}.zip"
        target.write_bytes(b"x")
        os.utime(target, (now - index * 100, now - index * 100))
    for index in range(folders):
        target = paths.versions_folder / f"xmrig-2026010{index}-000000"
        target.mkdir()
        (target / "xmrig.exe").write_bytes(b"x")
        os.utime(target, (now - index * 100, now - index * 100))


def test_prune_keeps_the_newest_entries(paths):
    _make_versions(paths, zips=6, folders=0)
    removed = updater.prune_versions(paths, keep=3)
    assert removed == 3
    assert len(list(paths.versions_folder.glob("*.zip"))) == 3


def test_prune_keeps_the_newest_folders(paths):
    _make_versions(paths, zips=0, folders=5)
    updater.prune_versions(paths, keep=2)
    assert len([p for p in paths.versions_folder.iterdir() if p.is_dir()]) == 2


def test_prune_counts_zips_and_folders_independently(paths):
    """Keeping three of each stops one crowding out the other."""
    _make_versions(paths, zips=5, folders=5)
    updater.prune_versions(paths, keep=3)
    assert len(list(paths.versions_folder.glob("*.zip"))) == 3
    assert len([p for p in paths.versions_folder.iterdir() if p.is_dir()]) == 3


def test_prune_is_a_noop_when_nothing_to_remove(paths):
    _make_versions(paths, zips=2, folders=0)
    assert updater.prune_versions(paths, keep=3) == 0


def test_prune_handles_a_missing_folder(paths, tmp_path):
    missing = SoftwarePaths(
        name="xmrig",
        git_url="x",
        versions_folder=tmp_path / "does-not-exist",
        main_folder=tmp_path,
    )
    assert updater.prune_versions(missing) == 0
