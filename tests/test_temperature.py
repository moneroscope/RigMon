"""Temperature reading tests: CPU and VRM, one sample, LibreHardwareMonitor only.

HWiNFO support was removed. The WinRing0 conflict that motivated it does not
exist any more: LibreHardwareMonitor reads through PawnIO, XMRig's MSR mod uses
WinRing0, and they are separate drivers.
"""

from __future__ import annotations

import pytest

from rigmon.services import sensors, temperature
from rigmon.services.sensors import SensorSample, select_vrm
from rigmon.services.temperature import Reading, Temperatures


class FakeSettings:
    def __init__(self, cpu=(), vrm=()):
        self.cpu_sensor_names = cpu
        self.vrm_sensor_names = vrm


def cpu(name, value):
    return SensorSample("CPU", name, value, "Cpu")


def board(name, value):
    return SensorSample("Mainboard", name, value, "Motherboard")


def install(monkeypatch, samples):
    monkeypatch.setattr(sensors, "sample_all", lambda: samples)


# --- Reading both in one pass ----------------------------------------------

def test_reads_cpu_and_vrm_together(monkeypatch):
    install(monkeypatch, [cpu("Core (Tctl/Tdie)", 67.0), board("VRM MOS", 62.0)])
    temps = temperature.read_all(FakeSettings())
    assert temps.cpu_celsius == 67.0
    assert temps.vrm_celsius == 62.0


def test_one_hardware_sample_serves_both(monkeypatch):
    """Polling twice would double the driver round trips per command."""
    calls = []

    def counted():
        calls.append(1)
        return [cpu("CPU Package", 60.0), board("VRM MOS", 70.0)]

    monkeypatch.setattr(sensors, "sample_all", counted)
    temperature.read_all(FakeSettings())
    assert len(calls) == 1


def test_missing_vrm_is_not_an_error(monkeypatch):
    """Plenty of boards expose no VRM sensor at all."""
    install(monkeypatch, [cpu("Core (Tctl/Tdie)", 67.0)])
    temps = temperature.read_all(FakeSettings())
    assert temps.cpu_celsius == 67.0
    assert temps.vrm is None
    assert temps.vrm_celsius is None


def test_no_sensors_at_all(monkeypatch):
    install(monkeypatch, [])
    temps = temperature.read_all(FakeSettings())
    assert temps.cpu is None and temps.vrm is None


def test_read_returns_just_the_cpu(monkeypatch):
    install(monkeypatch, [cpu("CPU Package", 61.0), board("VRM MOS", 70.0)])
    assert temperature.read(FakeSettings()).celsius == 61.0


def test_readings_are_rounded(monkeypatch):
    install(monkeypatch, [cpu("CPU Package", 61.234), board("VRM", 70.987)])
    temps = temperature.read_all(FakeSettings())
    assert temps.cpu_celsius == 61.2
    assert temps.vrm_celsius == 71.0


def test_reading_renders_readably():
    assert "67.0C" in str(Reading(67.0, "Core (Tctl/Tdie)"))


def test_empty_temperatures_defaults():
    empty = Temperatures()
    assert empty.cpu_celsius is None and empty.vrm_celsius is None


# --- VRM selection ----------------------------------------------------------

@pytest.mark.parametrize(
    "name,value",
    [
        ("VRM MOS", 62.0),
        ("VRM", 58.0),
        ("MOS", 71.0),
        ("MOSFET", 66.0),
        ("Power Stage", 64.0),
        ("VRM MOS Temperature", 63.0),
    ],
)
def test_vendor_naming_variants_are_recognised(name, value):
    """Every board vendor names this differently."""
    assert select_vrm([board(name, value)]) == (value, name)


def test_vrm_mos_outranks_plain_vrm():
    selected = select_vrm([board("VRM", 55.0), board("VRM MOS", 62.0)])
    assert selected == (62.0, "VRM MOS")


def test_main_vrm_outranks_the_soc_vrm():
    """VRM MOS is the CPU power stage; VSOC MOS feeds the SOC."""
    selected = select_vrm([board("VRM MOS", 62.0), board("VSOC MOS", 70.0)])
    assert selected == (62.0, "VRM MOS")


def test_hottest_wins_among_equally_ranked_sensors():
    selected = select_vrm([board("VRM MOS #1", 62.0), board("VRM MOS #2", 70.0)])
    assert selected[0] == 70.0


def test_a_cpu_sensor_is_never_chosen_as_vrm():
    assert select_vrm([cpu("Core (Tctl/Tdie)", 67.0)]) is None


def test_unrelated_board_sensors_are_not_vrm():
    assert select_vrm([board("System", 35.0), board("Chipset", 48.0)]) is None


def test_vrm_override_wins():
    selected = select_vrm(
        [board("VRM MOS", 62.0), board("Custom Probe", 58.0)],
        overrides=("Custom Probe",),
    )
    assert selected == (58.0, "Custom Probe")


def test_implausible_vrm_reading_is_ignored():
    assert select_vrm([board("VRM MOS", 500.0)]) is None


def test_excluded_names_are_never_vrm():
    assert select_vrm([board("VRM Distance to TjMax", 40.0)]) is None


def test_cpu_and_vrm_do_not_pick_the_same_sensor():
    samples = [cpu("Core (Tctl/Tdie)", 67.0), board("VRM MOS", 62.0)]
    assert sensors.select_temperature(samples)[1] != select_vrm(samples)[1]


def test_hwinfo_modules_are_gone():
    """Removed on request; only LibreHardwareMonitor remains."""
    import importlib

    for name in ("rigmon.services.hwinfo", "rigmon.services.hwinfo_shm"):
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(name)


# --- Motherboard enumeration ------------------------------------------------

def test_motherboard_monitoring_is_enabled():
    """VRM sensors live on the board's SuperIO chip, not the CPU.

    With only the CPU flag set, the library never enumerates that branch and
    'VRM MOS' appears not to exist.
    """
    for _, _, flags in sensors.LIBRARY_FILES:
        joined = " ".join(flags).lower()
        assert "cpu" in joined
        assert "motherboard" in joined or "mainboard" in joined


def test_superio_sensor_tree():
    """A typical desktop tree: board sensors hang off the SuperIO chip."""
    samples = [
        SensorSample("Example Board / ITE SuperIO", "System", 48.0, "Motherboard"),
        SensorSample("Example Board / ITE SuperIO", "VSoC MOS", 72.0, "Motherboard"),
        SensorSample("Example Board / ITE SuperIO", "CPU", 65.0, "Motherboard"),
        SensorSample("Example Board / ITE SuperIO", "VRM MOS", 91.0, "Motherboard"),
        SensorSample("Example Board / ITE SuperIO", "Chipset", 51.0, "Motherboard"),
        SensorSample("AMD Ryzen 9", "Core (Tctl/Tdie)", 67.0, "Cpu"),
    ]
    assert select_vrm(samples) == (91.0, "VRM MOS")
    assert sensors.select_temperature(samples) == (67.0, "Core (Tctl/Tdie)")


def test_board_cpu_probe_loses_to_the_real_die_sensor():
    """The SuperIO 'CPU' reading is socket-adjacent and lags the die."""
    samples = [
        SensorSample("ITE SuperIO", "CPU", 65.0, "Motherboard"),
        SensorSample("AMD Ryzen 9", "Core (Tctl/Tdie)", 67.0, "Cpu"),
    ]
    assert sensors.select_temperature(samples)[1] == "Core (Tctl/Tdie)"
