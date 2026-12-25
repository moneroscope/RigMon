"""Sensor selection tests across a matrix of real hardware.

The point of the rewrite is that nothing is tuned to one vendor. These cases
are drawn from what LibreHardwareMonitor and OpenHardwareMonitor actually
report on each platform, and no production code names a product.
"""

from __future__ import annotations

import pytest

from rigmon.services.sensors import (
    SensorSample,
    explain_selection,
    is_excluded,
    score_sensor,
    select_temperature,
)


def cpu(name: str, value: float | None) -> SensorSample:
    return SensorSample("CPU", name, value, "Cpu")


def board(name: str, value: float | None) -> SensorSample:
    return SensorSample("Mainboard", name, value, "Motherboard")


# --- Real hardware profiles -------------------------------------------------

def test_amd_zen3_prefers_the_package_aggregate():
    """A two-CCD Ryzen under LHM: dual CCD plus a package sensor."""
    selected = select_temperature(
        [
            cpu("Core (Tctl/Tdie)", 67.0),
            cpu("CCD1 (Tdie)", 64.0),
            cpu("CCD2 (Tdie)", 69.0),
            cpu("Core #1", 63.0),
        ]
    )
    assert selected == (67.0, "Core (Tctl/Tdie)")


def test_amd_multi_die_without_a_package_sensor_takes_the_hottest_die():
    selected = select_temperature([cpu("CCD1 (Tdie)", 58.0), cpu("CCD2 (Tdie)", 71.0)])
    assert selected == (71.0, "CCD2 (Tdie)")


def test_threadripper_prefers_tdie_over_offset_tctl():
    """Tctl carries a fixed offset on these parts; Tdie is the real value."""
    selected = select_temperature([cpu("Core (Tctl)", 85.0), cpu("Core (Tdie)", 58.0)])
    assert selected == (58.0, "Core (Tdie)")


def test_intel_prefers_package_over_cores():
    selected = select_temperature(
        [
            cpu("CPU Package", 72.0),
            cpu("CPU Core #1", 68.0),
            cpu("CPU Core #2", 70.0),
        ]
    )
    assert selected == (72.0, "CPU Package")


def test_intel_hybrid_prefers_package_over_per_core_type_maxima():
    """12th gen onwards report P-Core and E-Core groups separately."""
    selected = select_temperature(
        [cpu("P-Core Max", 70.0), cpu("E-Core Max", 65.0), cpu("CPU Package", 71.0)]
    )
    assert selected == (71.0, "CPU Package")


def test_amd_zen1_under_open_hardware_monitor():
    selected = select_temperature([cpu("CPU Package", 61.0), cpu("CPU Cores", 59.0)])
    assert selected == (61.0, "CPU Package")


def test_unknown_hardware_still_yields_a_reading():
    """An unfamiliar naming scheme must land somewhere, not nowhere."""
    selected = select_temperature(
        [cpu("SoC Thermal Zone 0", 55.0), cpu("SoC Thermal Zone 1", 61.0)]
    )
    assert selected == (61.0, "SoC Thermal Zone 1")


def test_falls_back_to_a_board_sensor_when_the_cpu_exposes_nothing():
    selected = select_temperature([board("CPU", 48.0), board("System", 35.0)])
    assert selected == (48.0, "CPU")


def test_a_cpu_sensor_beats_a_board_sensor_of_the_same_kind():
    """Board probes are socket-adjacent and lag the die."""
    selected = select_temperature([board("CPU Package", 44.0), cpu("CPU Package", 67.0)])
    assert selected == (67.0, "CPU Package")


# --- Exclusions -------------------------------------------------------------

def test_distance_to_tjmax_is_never_selected():
    """Intel reports headroom in degrees; it reads like a plausible temperature."""
    assert is_excluded("Distance to TjMax") is True
    assert select_temperature([cpu("Distance to TjMax", 40.0)]) is None


@pytest.mark.parametrize(
    "name",
    ["Distance to TjMax", "Core Distance to TjMax", "TjMax", "Temp Offset", "Delta T"],
)
def test_non_temperature_sensors_are_excluded(name):
    assert is_excluded(name) is True


def test_a_real_sensor_wins_over_an_excluded_one_even_when_hotter():
    selected = select_temperature(
        [cpu("Distance to TjMax", 95.0), cpu("CPU Package", 61.0)]
    )
    assert selected == (61.0, "CPU Package")


def test_implausible_readings_are_ignored():
    selected = select_temperature([cpu("CPU Package", 250.0), cpu("CPU Core #1", 58.0)])
    assert selected == (58.0, "CPU Core #1")


def test_returns_none_when_nothing_is_readable():
    assert select_temperature([]) is None
    assert select_temperature([cpu("CPU Package", None)]) is None


# --- Scoring ladder ---------------------------------------------------------

def test_scoring_ladder_ordering():
    """Each tier must outrank the one below it."""
    ordered = [
        "CPU Package",
        "Core (Tdie)",
        "Core (Tctl)",
        "Core Max",
        "CPU Cores",
        "Core Average",
        "CCD1",
        "CPU Core #1",
    ]
    scores = [score_sensor(cpu(name, 50.0))[0] for name in ordered]
    assert scores == sorted(scores, reverse=True), dict(zip(ordered, scores, strict=True))


def test_maximum_outranks_average():
    """An alarm should track the hottest part, not the mean."""
    assert (
        score_sensor(cpu("Core Max", 50.0))[0]
        > score_sensor(cpu("Core Average", 50.0))[0]
    )


def test_scoring_gives_a_human_reason():
    _, reason = score_sensor(cpu("CPU Package", 60.0))
    assert "package" in reason.lower()


def test_explain_selection_sorts_best_first():
    rows = explain_selection(
        [
            cpu("CPU Core #1", 60.0),
            cpu("CPU Package", 65.0),
            cpu("Distance to TjMax", 30.0),
        ]
    )
    assert rows[0][0] == "CPU Package"
    assert rows[-1][1] == 0


# --- Overrides --------------------------------------------------------------

def test_config_override_wins_outright():
    selected = select_temperature(
        [cpu("CPU Package", 61.0), cpu("CPU Core #4", 59.0)],
        overrides=("CPU Core #4",),
    )
    assert selected == (59.0, "CPU Core #4")


def test_override_order_is_respected():
    samples = [cpu("First", 50.0), cpu("Second", 60.0)]
    assert select_temperature(samples, overrides=("Second", "First"))[1] == "Second"


def test_a_missing_override_falls_through_to_automatic_selection():
    """The old hardcoded names do not exist on every CPU."""
    selected = select_temperature(
        [cpu("Core (Tctl/Tdie)", 64.0)], overrides=("CPU Core #2", "CPU CCD Max")
    )
    assert selected == (64.0, "Core (Tctl/Tdie)")


def test_an_override_cannot_select_an_implausible_reading():
    selected = select_temperature(
        [cpu("Broken", 900.0), cpu("CPU Package", 60.0)], overrides=("Broken",)
    )
    assert selected == (60.0, "CPU Package")
