"""Health aggregation tests."""

from __future__ import annotations

import html
import re

from rigmon import constants
from rigmon.bot import formatting
from rigmon.domain.models import NodeInfo, RigSummary
from rigmon.services import health
from rigmon.services.health import Status
from rigmon.settings import AlertSettings


def test_status_ordering_puts_critical_last():
    """max() over statuses must give the worst one."""
    assert max([Status.OK, Status.WARNING, Status.CRITICAL]) is Status.CRITICAL
    assert max([Status.OK, Status.UNKNOWN]) is Status.UNKNOWN


def test_overall_is_the_worst_check():
    report = health.HealthReport()
    report.add("a", Status.OK, "")
    report.add("b", Status.WARNING, "")
    report.add("c", Status.OK, "")
    assert report.overall is Status.WARNING


def test_empty_report_is_unknown():
    assert health.HealthReport().overall is Status.UNKNOWN


def test_all_ok_summary_is_reassuring():
    report = health.HealthReport()
    report.add("a", Status.OK, "")
    assert report.summary == "All systems normal"


def test_summary_counts_problems_and_unknowns():
    report = health.HealthReport()
    report.add("a", Status.CRITICAL, "")
    report.add("b", Status.WARNING, "")
    report.add("c", Status.UNKNOWN, "")
    assert "2 problems" in report.summary
    assert "1 unknown" in report.summary


def test_every_status_has_a_distinct_symbol():
    symbols = {status.symbol for status in Status}
    assert len(symbols) == len(Status)


# --- Individual checks ------------------------------------------------------

def test_unreachable_proxy_is_critical():
    assert health.check_proxy(None).status is Status.CRITICAL


def test_proxy_with_no_miners_is_a_warning():
    summary = RigSummary(miners_now=0)
    assert health.check_proxy(summary).status is Status.WARNING


def test_proxy_with_miners_is_ok():
    summary = RigSummary(miners_now=3, hashrate_1h=12.5)
    check = health.check_proxy(summary)
    assert check.status is Status.OK
    assert "3 miners" in check.detail


def test_unreachable_node_is_critical():
    assert health.check_node(None).status is Status.CRITICAL


def test_desynced_node_is_critical():
    """A stale chain means p2pool builds worthless shares."""
    check = health.check_node(NodeInfo(synchronized=False, height=100))
    assert check.status is Status.CRITICAL
    assert check.problem == "monerod is not synced (height 100)"


def test_synced_node_is_ok():
    check = health.check_node(NodeInfo(synchronized=True, height=3_200_000, status="OK"))
    assert check.status is Status.OK
    assert check.detail == "synced"


def test_node_with_unreported_sync_state_is_unknown():
    assert health.check_node(NodeInfo(synchronized=None)).status is Status.UNKNOWN


def test_all_processes_running_is_ok():
    statuses = {"xmrig": True, "p2pool": True}
    assert health.check_processes(statuses, {"xmrig", "p2pool"}).status is Status.OK


def test_some_processes_stopped_is_a_warning():
    statuses = {"xmrig": True, "p2pool": False}
    check = health.check_processes(statuses, {"xmrig", "p2pool"})
    assert check.status is Status.WARNING
    assert check.detail == "1 of 2 running"
    assert check.problem == "p2pool is stopped"


def test_everything_stopped_is_critical():
    statuses = {"xmrig": False, "p2pool": False}
    assert health.check_processes(statuses, {"xmrig", "p2pool"}).status is Status.CRITICAL


def test_unconfigured_processes_are_ignored():
    statuses = {"xmrig": True, "monerod": False}
    assert health.check_processes(statuses, {"xmrig"}).status is Status.OK


def test_no_configured_processes_is_unknown():
    assert health.check_processes({"xmrig": False}, set()).status is Status.UNKNOWN


def test_temperature_bands():
    config = AlertSettings(temp_warn_c=80.0, temp_critical_c=95.0)
    assert health.check_temperature(60.0, config).status is Status.OK
    assert health.check_temperature(85.0, config).status is Status.WARNING
    assert health.check_temperature(97.0, config).status is Status.CRITICAL
    assert health.check_temperature(None, config).status is Status.UNKNOWN


def test_disk_thresholds():
    assert health.check_disk(100.0, 20.0).status is Status.OK
    assert health.check_disk(15.0, 20.0).status is Status.WARNING
    assert health.check_disk(5.0, 20.0).status is Status.CRITICAL
    assert health.check_disk(None, 20.0).status is Status.UNKNOWN


def test_closed_api_is_ok():
    assert health.check_api_exposure(True, "http://rig.example").status is Status.OK


def test_open_api_over_plain_http_is_flagged():
    """This is the combination that leaks the bearer token."""
    check = health.check_api_exposure(False, "http://rig.example")
    assert check.status is Status.WARNING
    assert "cleartext" in check.problem


def test_open_api_over_https_is_ok():
    assert health.check_api_exposure(False, "https://rig.example").status is Status.OK


# --- VRM ---------------------------------------------------------------------

def test_vrm_bands():
    config = AlertSettings(vrm_warn_c=90.0, vrm_critical_c=105.0)
    assert health.check_vrm(62.0, config).status is Status.OK
    assert health.check_vrm(92.0, config).status is Status.WARNING
    assert health.check_vrm(110.0, config).status is Status.CRITICAL


def test_a_board_with_no_vrm_sensor_is_unknown_not_a_problem():
    """Absence must not drag the overall verdict down."""
    check = health.check_vrm(None, AlertSettings())
    assert check.status is Status.UNKNOWN
    assert "no sensor" in check.detail


def test_vrm_thresholds_are_higher_than_cpu():
    """VRM MOSFETs run hotter by design; reusing CPU bands would false-alarm."""
    config = AlertSettings()
    assert config.vrm_warn_c > config.temp_warn_c
    assert health.check_vrm(85.0, config).status is Status.OK
    assert health.check_temperature(85.0, config).status is Status.WARNING


# --- Sections and informational checks --------------------------------------

def test_checks_are_grouped_into_sections():
    report = health.HealthReport()
    report.checks.append(health.check_proxy(RigSummary(miners_now=2)))
    report.checks.append(health.check_node(NodeInfo(synchronized=True, height=1)))
    report.checks.append(health.check_disk(100.0, 20.0))
    report.checks.append(health.check_api_exposure(True, "https://x"))

    sections = dict(report.by_section())
    assert "Mining" in sections
    assert "Node" in sections
    assert "Computer" in sections
    assert "Security" in sections


def test_sections_follow_a_fixed_order():
    report = health.HealthReport()
    report.add("a", Status.OK, "", health.SECTION_SECURITY)
    report.add("b", Status.OK, "", health.SECTION_MINING)
    report.add("c", Status.OK, "", health.SECTION_SYSTEM)
    assert [name for name, _ in report.by_section()] == ["Mining", "Computer", "Security"]


def test_empty_sections_are_omitted():
    report = health.HealthReport()
    report.add("a", Status.OK, "", health.SECTION_MINING)
    assert [name for name, _ in report.by_section()] == ["Mining"]


def test_unknown_sections_still_appear():
    report = health.HealthReport()
    report.add("a", Status.OK, "", "Something New")
    assert dict(report.by_section())["Other"][0].name == "a"


def test_vrm_is_informational():
    """A warm power stage should not make the whole rig read as unhealthy."""
    assert health.check_vrm(95.0, AlertSettings()).informational is True
    assert health.check_vrm(None, AlertSettings()).informational is True


def test_a_hot_vrm_does_not_change_the_overall_verdict():
    report = health.HealthReport()
    report.checks.append(health.check_proxy(RigSummary(miners_now=2)))
    report.checks.append(health.check_vrm(110.0, AlertSettings()))
    assert report.overall is Status.OK
    assert "All systems normal" in report.summary


def test_a_missing_vrm_sensor_is_not_counted_as_unknown():
    report = health.HealthReport()
    report.checks.append(health.check_proxy(RigSummary(miners_now=2)))
    report.checks.append(health.check_vrm(None, AlertSettings()))
    assert report.overall is Status.OK


def test_informational_checks_are_still_shown():
    report = health.HealthReport()
    report.checks.append(health.check_vrm(62.0, AlertSettings()))
    assert len(report.checks) == 1
    assert len(report.counted) == 0


def test_real_problems_still_drive_the_verdict():
    report = health.HealthReport()
    report.checks.append(health.check_proxy(None))
    report.checks.append(health.check_vrm(62.0, AlertSettings()))
    assert report.overall is Status.CRITICAL
    assert "1 problem" in report.summary


# --- The message --------------------------------------------------------------

GREEN, ORANGE, RED = constants.GREEN_CIRCLE, constants.ORANGE_CIRCLE, constants.RED_CIRCLE


def _message(*, node=None, statuses=None, cpu=57.6, beat_error="") -> str:
    alerts = AlertSettings()
    statuses = statuses or dict.fromkeys(("monerod", "p2pool", "xmrig", "xmrig-proxy"), True)
    report = health.HealthReport(
        [
            health.check_proxy(RigSummary(miners_now=4)),
            health.check_node(node or NodeInfo(synchronized=True, height=3_312_345)),
            health.check_processes(statuses, set(statuses)),
            health.check_temperature(cpu, alerts),
            health.check_vrm(71.0, alerts),
            health.check_disk(212.34, 20.0),
            health.check_api_exposure(True, "https://rig.example"),
            health.check_pool_guard(enabled=True, changed=False),
            health.check_heartbeat(
                configured=True, last_ok_age_secs=70, last_error=beat_error,
                failures_in_a_row=3 if beat_error else 0,
            ),
        ]
    )
    messages = formatting.health_messages(report)
    assert len(messages) == 1
    return html.unescape(re.sub(r"<[^>]+>", "", messages[0]))


def test_the_whole_message():
    text = _message()
    assert text[: text.index("Updated ")] == f"""{GREEN} All systems normal

Mining
{GREEN} Proxy      4 miners
{GREEN} Programs   4 of 4 running

Node
{GREEN} monerod    synced

Computer
{GREEN} CPU        57.6 °C
{GREEN} VRM        71.0 °C
{GREEN} Disk       212 GB free
{GREEN} Heartbeat  1 min ago

Security
{GREEN} API        closed
{GREEN} Wallet     unchanged

"""


def test_problems_come_first_worst_first():
    text = _message(
        node=NodeInfo(synchronized=False, height=3_312_345),
        statuses={"p2pool": False, "xmrig": True},
    )
    assert text.startswith(
        f"{RED} 2 problems\n{RED} monerod is not synced (height 3,312,345)\n"
        f"{ORANGE} p2pool is stopped\n\nMining"
    )
    assert f"{ORANGE} Programs   1 of 2 running" in text


def test_a_missing_reading_is_explained_but_not_a_problem():
    text = _message(cpu=None)
    assert text.startswith(f"{constants.BLACK_CIRCLE} 1 unknown\n")
    assert "cannot be read" in text and "problem" not in text


def test_errors_from_outside_are_escaped():
    report = health.HealthReport(
        [
            health.check_heartbeat(
                configured=True, last_ok_age_secs=None, last_error="<html>", failures_in_a_row=1
            )
        ]
    )
    assert "&lt;html&gt;" in formatting.health_messages(report)[0]


def test_several_stopped_programs_read_naturally():
    check = health.check_processes(dict.fromkeys("abc", False), set("abc"))
    assert check.problem == "a, b and c are stopped"


def test_every_problem_has_a_sentence():
    alerts = AlertSettings()
    checks = [
        health.check_proxy(None), health.check_proxy(RigSummary()),
        health.check_node(None), health.check_node(NodeInfo()),
        health.check_node(NodeInfo(synchronized=True, status="BUSY")),
        health.check_processes({}, set()),
        health.check_temperature(None, alerts), health.check_temperature(99.0, alerts),
        health.check_disk(None, 20.0), health.check_disk(5.0, 20.0),
        health.check_pool_guard(enabled=True, changed=True),
        health.check_api_exposure(False, "http://rig.example"),
    ]
    assert all(check.problem and check.status is not Status.OK for check in checks)
