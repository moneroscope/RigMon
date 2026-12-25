"""Library discovery tests.

The loader previously reported "not available" for every failure mode, logged
the real exception at DEBUG where nobody saw it, and latched permanently on the
first failure so adding the DLLs could not work without a restart.
"""

from __future__ import annotations

import pytest

from rigmon.services import sensors


@pytest.fixture(autouse=True)
def _clean_state():
    """Clear both the cached handle and any configured folder.

    ``reset()`` deliberately leaves the configured folder alone — it is
    application config, not cached state — so tests must clear it themselves.
    """
    sensors.configure(None)
    sensors.reset()
    yield
    sensors.configure(None)
    sensors.reset()


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("RIGMON_HOME", str(tmp_path))
    return tmp_path


def test_dedicated_folder_is_searched_first(home):
    """DLLs live in their own folder, not the main bot directory."""
    roots = sensors.search_roots()
    assert roots[0] == (home / sensors.DEFAULT_LIBRARY_FOLDER).resolve()


def test_configure_overrides_the_default_folder(tmp_path):
    custom = tmp_path / "elsewhere"
    sensors.configure(custom)
    assert sensors.library_folder() == custom
    assert sensors.search_roots()[0] == custom


def test_legacy_locations_are_still_searched(home):
    """An existing install with DLLs in the main folder keeps working."""
    roots = sensors.search_roots()
    assert (home / "lib").resolve() in roots
    assert home.resolve() in roots


def test_a_dll_in_the_dedicated_folder_is_found(home):
    folder = home / sensors.DEFAULT_LIBRARY_FOLDER
    folder.mkdir()
    dll = folder / "LibreHardwareMonitorLib.dll"
    dll.write_bytes(b"stub")
    assert sensors.find_library("LibreHardwareMonitorLib.dll") == dll


def test_the_dedicated_folder_wins_over_a_legacy_copy(home):
    folder = home / sensors.DEFAULT_LIBRARY_FOLDER
    folder.mkdir()
    preferred = folder / "LibreHardwareMonitorLib.dll"
    preferred.write_bytes(b"new")
    (home / "LibreHardwareMonitorLib.dll").write_bytes(b"old")
    assert sensors.find_library("LibreHardwareMonitorLib.dll") == preferred


def test_search_roots_are_deduplicated(home):
    roots = sensors.search_roots()
    assert len(roots) == len(set(roots))


def test_find_library_returns_none_when_absent(home):
    assert sensors.find_library("LibreHardwareMonitorLib.dll") is None


def test_find_library_locates_a_dll_in_the_home_folder(home):
    dll = home / "LibreHardwareMonitorLib.dll"
    dll.write_bytes(b"stub")
    assert sensors.find_library("LibreHardwareMonitorLib.dll") == dll


def test_find_library_searches_subfolders(home):
    lib = home / "lib"
    lib.mkdir()
    dll = lib / "LibreHardwareMonitorLib.dll"
    dll.write_bytes(b"stub")
    assert sensors.find_library("LibreHardwareMonitorLib.dll") == dll


def test_libre_is_preferred_over_open_hardware_monitor():
    """LHM is the maintained fork; OHM has had no release since 2020."""
    names = [filename for _, filename, _ in sensors.LIBRARY_FILES]
    assert names.index("LibreHardwareMonitorLib.dll") < names.index(
        "OpenHardwareMonitorLib.dll"
    )


def test_is_blocked_is_false_for_an_ordinary_file(home):
    dll = home / "x.dll"
    dll.write_bytes(b"stub")
    assert sensors.is_blocked(dll) is False


# --- Automatic unblocking --------------------------------------------------------
# Writing to "<file>:Zone.Identifier" creates the real alternate data stream on
# NTFS and an ordinary sibling file elsewhere; is_blocked and unblock treat both
# the same way, so these run on any platform.

def _block(path):
    with open(f"{path}:Zone.Identifier", "w", encoding="utf-8") as handle:
        handle.write("[ZoneTransfer]\nZoneId=3\n")


def test_unblock_removes_the_mark(home):
    dll = home / "x.dll"
    dll.write_bytes(b"stub")
    _block(dll)
    assert sensors.is_blocked(dll) is True
    assert sensors.unblock(dll) is True
    assert sensors.is_blocked(dll) is False


def test_unblocking_an_unblocked_file_is_harmless(home):
    """unblock() answers "is the mark gone", which it is."""
    dll = home / "x.dll"
    dll.write_bytes(b"stub")
    assert sensors.unblock(dll) is True
    assert dll.read_bytes() == b"stub"


def test_is_blocked_does_not_trust_a_missing_stream(home):
    """Real failure: the loader refused a DLL whose mark had already gone."""
    dll = home / "x.dll"
    dll.write_bytes(b"stub")
    _block(dll)
    sensors.unblock(dll)
    assert sensors.is_blocked(dll) is False


def test_a_failed_unblock_is_reported_not_swallowed(home, monkeypatch, caplog):
    dll = home / "x.dll"
    dll.write_bytes(b"stub")
    _block(dll)

    def refuse(stream):
        raise PermissionError(5, "Access is denied")

    monkeypatch.setattr(sensors, "_delete_stream", refuse)
    with caplog.at_level("ERROR", logger="rigmon.services.sensors"):
        assert sensors.unblock(dll) is False
    assert "Access is denied" in caplog.text
    assert sensors.is_blocked(dll) is True


def test_unblock_folder_clears_dependencies_and_resource_subfolders(home):
    """One blocked sibling fails the load as surely as the main DLL."""
    folder = home / sensors.DEFAULT_LIBRARY_FOLDER
    (folder / "de").mkdir(parents=True)
    files = [
        folder / "LibreHardwareMonitorLib.dll",
        folder / "HidSharp.dll",
        folder / "de" / "Microsoft.Win32.TaskScheduler.resources.dll",
    ]
    for dll in files:
        dll.write_bytes(b"stub")
        _block(dll)

    cleared = sensors.unblock_folder(folder, recursive=True)
    assert sorted(cleared) == sorted(files)
    assert not any(sensors.is_blocked(dll) for dll in files)


def test_unblock_folder_touches_only_dlls(home):
    folder = home / sensors.DEFAULT_LIBRARY_FOLDER
    folder.mkdir()
    exe = folder / "LibreHardwareMonitor.exe"
    exe.write_bytes(b"stub")
    _block(exe)
    sensors.unblock_folder(folder, recursive=True)
    assert sensors.is_blocked(exe) is True


def test_a_legacy_folder_is_not_searched_recursively(home):
    """The bot root may be a legacy location; never sweep its subfolders."""
    nested = home / "somewhere" / "else.dll"
    nested.parent.mkdir()
    nested.write_bytes(b"stub")
    _block(nested)
    sensors.unblock_folder(home, recursive=False)
    assert sensors.is_blocked(nested) is True


def test_configure_can_turn_auto_unblock_off(tmp_path):
    sensors.configure(tmp_path, auto_unblock=False)
    assert sensors._auto_unblock is False
    sensors.configure(tmp_path)
    assert sensors._auto_unblock is True


# --- Concurrent access -------------------------------------------------------------
# Real risk: /live, the alarm job, /health and /rig sample from separate worker
# threads, and /sensors calls reset(), which closes the handle. Unlocked, a
# reset could close the handle in the middle of another thread's read.

def test_reset_waits_for_a_read_in_progress():
    import threading
    import time

    events: list[str] = []

    class SlowHardware:
        HardwareType = "Cpu"
        Name = "cpu"
        Sensors: list = []
        SubHardware: list = []

        def Update(self):
            events.append("read-start")
            time.sleep(0.2)
            events.append("read-end")

    class FakeComputer:
        Hardware = [SlowHardware()]

        def Close(self):
            events.append("close")

    sensors._handle = FakeComputer()
    sensors._library = "fake"

    reader = threading.Thread(target=sensors.sample_all)
    reader.start()
    while not events:
        time.sleep(0.01)
    sensors.reset()
    reader.join(timeout=5)

    assert events == ["read-start", "read-end", "close"]


def test_two_reads_never_overlap():
    import threading
    import time

    active = {"now": 0, "max": 0}
    guard = threading.Lock()

    class CountingHardware:
        HardwareType = "Cpu"
        Name = "cpu"
        Sensors: list = []
        SubHardware: list = []

        def Update(self):
            with guard:
                active["now"] += 1
                active["max"] = max(active["max"], active["now"])
            time.sleep(0.05)
            with guard:
                active["now"] -= 1

    class FakeComputer:
        Hardware = [CountingHardware()]

        def Close(self):
            pass

    sensors._handle = FakeComputer()
    sensors._library = "fake"

    threads = [threading.Thread(target=sensors.sample_all) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
    assert active["max"] == 1


def test_diagnostics_report_a_missing_library(home):
    sensors.get_cpu_temperature()
    notes = " ".join(sensors.diagnostics())
    assert notes, "the loader must record why it failed"


def test_reset_clears_the_unavailable_latch(home):
    """Adding the DLLs must take effect without restarting the bot."""
    sensors.get_cpu_temperature()
    assert sensors._unavailable is True
    sensors.reset()
    assert sensors._unavailable is False


def test_reset_clears_the_chosen_sensor(home):
    sensors._chosen_sensor = "CPU Package"
    sensors.reset()
    assert sensors.chosen_sensor() is None


def test_get_cpu_temperature_returns_none_without_a_library(home):
    assert sensors.get_cpu_temperature() is None


def test_list_sensors_returns_empty_without_a_library(home):
    assert sensors.list_sensors() == []


def test_close_is_safe_when_nothing_was_opened():
    sensors.close()  # must not raise
