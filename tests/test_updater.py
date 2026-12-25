"""Updater tests.

The Zip Slip cases are the important ones: ``zipfile.extractall`` honours
``../`` and absolute paths in member names, and this code runs elevated.
"""

from __future__ import annotations

import hashlib
import zipfile

import pytest

from rigmon.services import updater
from rigmon.services.updater import ReleaseAsset, UpdateError


def make_zip(path, members: dict[str, bytes]):
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return path


def test_safe_extract_handles_a_normal_archive(tmp_path):
    archive = make_zip(tmp_path / "ok.zip", {"xmrig-6.21/xmrig.exe": b"binary"})
    destination = updater.safe_extract(archive, tmp_path / "out")
    assert (destination / "xmrig-6.21" / "xmrig.exe").read_bytes() == b"binary"


def test_safe_extract_rejects_parent_traversal(tmp_path):
    archive = make_zip(tmp_path / "evil.zip", {"../../pwned.exe": b"x"})
    with pytest.raises(UpdateError, match="unsafe path"):
        updater.safe_extract(archive, tmp_path / "out")
    assert not (tmp_path.parent / "pwned.exe").exists()


def test_safe_extract_rejects_nested_traversal(tmp_path):
    archive = make_zip(tmp_path / "evil2.zip", {"a/b/../../../pwned.exe": b"x"})
    with pytest.raises(UpdateError, match="unsafe path"):
        updater.safe_extract(archive, tmp_path / "out")


def test_safe_extract_writes_nothing_when_any_member_is_unsafe(tmp_path):
    """Validation runs over every member before extraction begins."""
    archive = make_zip(
        tmp_path / "mixed.zip", {"good.txt": b"ok", "../escape.txt": b"bad"}
    )
    destination = tmp_path / "out"
    with pytest.raises(UpdateError):
        updater.safe_extract(archive, destination)
    assert not (destination / "good.txt").exists()


def test_sha256_of_matches_hashlib(tmp_path):
    target = tmp_path / "blob.bin"
    payload = b"monero" * 5000
    target.write_bytes(payload)
    assert updater.sha256_of(target) == hashlib.sha256(payload).hexdigest()


def test_find_executable_prefers_the_shallowest_match(tmp_path):
    deep = tmp_path / "a" / "b" / "c"
    deep.mkdir(parents=True)
    (deep / "xmrig.exe").write_bytes(b"deep")
    shallow = tmp_path / "xmrig.exe"
    shallow.write_bytes(b"shallow")
    assert updater.find_executable(tmp_path, "xmrig") == shallow


def test_find_executable_returns_none_when_absent(tmp_path):
    assert updater.find_executable(tmp_path, "nothing") is None


def _blob(tmp_path, data: bytes = b"payload"):
    target = tmp_path / "asset.zip"
    target.write_bytes(data)
    return target


def test_verify_accepts_a_matching_checksum(tmp_path):
    archive = _blob(tmp_path)
    digest = hashlib.sha256(b"payload").hexdigest()
    asset = ReleaseAsset(name="asset.zip", url="https://x", expected_sha256=digest)
    assert updater.verify(archive, asset, required=True) is True


def test_verify_rejects_a_mismatch_even_when_not_required(tmp_path):
    """A wrong checksum always fails; RequireChecksum only governs a missing one."""
    archive = _blob(tmp_path)
    asset = ReleaseAsset(name="asset.zip", url="https://x", expected_sha256="00" * 32)
    assert updater.verify(archive, asset, required=False) is False


def test_verify_refuses_a_missing_checksum_when_required(tmp_path):
    archive = _blob(tmp_path)
    asset = ReleaseAsset(name="asset.zip", url="https://x", expected_sha256=None)
    assert updater.verify(archive, asset, required=True) is False


def test_verify_allows_a_missing_checksum_when_not_required(tmp_path):
    archive = _blob(tmp_path)
    asset = ReleaseAsset(name="asset.zip", url="https://x", expected_sha256=None)
    assert updater.verify(archive, asset, required=False) is True


def test_update_result_failed_is_falsy_and_carries_detail():
    result = updater.UpdateResult.failed("xmrig", "download exploded")
    assert result.success is False
    assert "exploded" in result.detail
    assert result.software == "xmrig"


# --- Asset selection --------------------------------------------------------
# Matching on a fixed substring broke silently when XMRig renamed its assets
# from "xmrig-6.x-gcc-win64.zip" to "xmrig-6.x-windows-gcc-x64.zip". These use
# real asset lists from both naming eras.

XMRIG_CURRENT = [
    "SHA256SUMS",
    "xmrig-6.26.0-focal-x64.tar.gz",
    "xmrig-6.26.0-macos-arm64.tar.gz",
    "xmrig-6.26.0-windows-arm64.zip",
    "xmrig-6.26.0-windows-gcc-x64.zip",
    "xmrig-6.26.0-windows-x64.zip",
]
XMRIG_LEGACY = ["xmrig-6.21.0-gcc-win64.zip", "xmrig-6.21.0-msvc-win64.zip"]
PROXY_CURRENT = [
    "SHA256SUMS",
    "xmrig-proxy-6.26.0-gcc-win32.zip",
    "xmrig-proxy-6.26.0-windows-arm64.zip",
    "xmrig-proxy-6.26.0-windows-x64.zip",
]
P2POOL_CURRENT = ["p2pool-v4.18-linux-x64.tar.gz", "p2pool-v4.18-windows-x64.zip"]


def _assets(names):
    return [{"name": name} for name in names]


def test_current_xmrig_naming_resolves():
    chosen = updater.select_asset(_assets(XMRIG_CURRENT), "xmrig")
    assert chosen["name"] == "xmrig-6.26.0-windows-gcc-x64.zip"


def test_legacy_xmrig_naming_still_resolves():
    """The rename must not break, in either direction."""
    chosen = updater.select_asset(_assets(XMRIG_LEGACY), "xmrig")
    assert chosen["name"] == "xmrig-6.21.0-gcc-win64.zip"


def test_xmrig_prefers_the_gcc_build():
    """Matching the original bot's choice: GCC is often faster for RandomX."""
    assert "gcc" in updater.select_asset(_assets(XMRIG_CURRENT), "xmrig")["name"]


def test_proxy_and_p2pool_take_the_plain_windows_build():
    assert (
        updater.select_asset(_assets(PROXY_CURRENT), "xmrig-proxy")["name"]
        == "xmrig-proxy-6.26.0-windows-x64.zip"
    )
    assert (
        updater.select_asset(_assets(P2POOL_CURRENT), "p2pool")["name"]
        == "p2pool-v4.18-windows-x64.zip"
    )


@pytest.mark.parametrize(
    "name",
    [
        "xmrig-6.26.0-windows-arm64.zip",
        "xmrig-6.26.0-linux-static-x64.tar.gz",
        "xmrig-proxy-6.26.0-gcc-win32.zip",
        "xmrig-6.26.0-macos-arm64.tar.gz",
        "SHA256SUMS",
        "SHA256SUMS.sig",
    ],
)
def test_wrong_platform_assets_score_zero(name):
    assert updater.score_asset(name) == 0


def test_no_windows_asset_returns_none():
    assert updater.select_asset(_assets(["only-linux-x64.tar.gz"]), "xmrig") is None


def test_asset_pattern_override_wins():
    chosen = updater.select_asset(
        _assets(XMRIG_CURRENT), "xmrig", override="windows-x64.zip"
    )
    assert chosen["name"] == "xmrig-6.26.0-windows-x64.zip"


def test_a_pattern_that_matches_nothing_falls_back():
    """A stale override must not leave you unable to update."""
    chosen = updater.select_asset(_assets(XMRIG_CURRENT), "xmrig", override="nonsense")
    assert chosen is not None


def test_build_preference_is_only_configured_for_known_packages():
    assert set(updater.BUILD_PREFERENCE) == {"p2pool", "xmrig", "xmrig-proxy"}
