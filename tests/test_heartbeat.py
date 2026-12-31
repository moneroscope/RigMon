"""External heartbeat: start, success and fail pings to healthchecks.io."""

from __future__ import annotations

import logging

import pytest

from rigmon.bot.handlers import heartbeat as job
from rigmon.domain.models import WorkerStats
from rigmon.services import health, heartbeat
from rigmon.services.heartbeat import FAIL, START, SUCCESS, HeartbeatState
from tests.fakes import FakeContext, make_settings

URL = "https://hc-ping.com/fake-check-id-for-tests-7654"


def decide(state, **overrides):
    values = dict(
        reachable=True,
        up=3,
        down=0,
        hashrate_khs=15.0,
        in_maintenance=False,
        report_mining=True,
    )
    values.update(overrides)
    return heartbeat.evaluate(state, **values)


# --- Decisions ------------------------------------------------------------------

def test_all_good_is_a_success_with_the_status():
    decision = decide(HeartbeatState())
    assert decision.signal == SUCCESS
    assert decision.message == "3 rigs mining · 0 down · 15.00 kH/s"


def test_one_bad_check_is_not_yet_a_failure():
    """One dropped request must not page you."""
    state = HeartbeatState()
    decision = decide(state, reachable=False)
    assert decision.signal == SUCCESS
    assert "check 1 of 2" in decision.message


def test_two_bad_checks_in_a_row_report_a_failure():
    state = HeartbeatState()
    decide(state, reachable=False)
    decision = decide(state, reachable=False)
    assert decision.signal == FAIL
    assert decision.message == "xmrig-proxy is not answering"


def test_nothing_mining_is_a_failure_too():
    state = HeartbeatState()
    decide(state, up=0)
    assert decide(state, up=0) == heartbeat.Decision(FAIL, "nothing is mining")


def test_recovery_resets_the_count():
    state = HeartbeatState()
    decide(state, reachable=False)
    decide(state)
    assert decide(state, reachable=False).signal == SUCCESS


def test_maintenance_never_reports_a_failure():
    """An update restarting the proxy is expected, not a fault."""
    state = HeartbeatState()
    for _ in range(5):
        decision = decide(state, reachable=False, in_maintenance=True)
        assert decision.signal == SUCCESS
        assert "maintenance" in decision.message


def test_heartbeat_only_mode_ignores_mining():
    state = HeartbeatState()
    for _ in range(5):
        assert decide(state, reachable=False, report_mining=False).signal == SUCCESS


# --- URLs -------------------------------------------------------------------------

def test_signal_urls_follow_healthchecks_conventions():
    assert heartbeat.signal_url(URL, SUCCESS) == URL
    assert heartbeat.signal_url(URL, FAIL) == URL + "/fail"
    assert heartbeat.signal_url(URL + "/", START) == URL + "/start"


def test_the_url_is_masked_for_logs():
    masked = heartbeat.mask(URL)
    assert masked == "https://hc-ping.com/…7654"
    assert "fake-check" not in masked


# --- The job ------------------------------------------------------------------------

@pytest.fixture
def context(tmp_path, monkeypatch):
    sent: list[tuple[str, str]] = []

    async def post_text(url, text, timeout=10.0):
        sent.append((url, text))
        return None

    monkeypatch.setattr(job.http, "post_text", post_text)
    ctx = FakeContext(make_settings(tmp_path, heartbeat_url=URL))
    ctx.sent_pings = sent
    return ctx


def _workers(monkeypatch, workers):
    async def fetch(state):
        return workers

    monkeypatch.setattr(job.proxy_api, "fetch_workers", fetch)


@pytest.mark.asyncio
async def test_start_sends_the_start_signal(context):
    await job.start(context)
    url, text = context.sent_pings[-1]
    assert url == URL + "/start"
    assert "started" in text


@pytest.mark.asyncio
async def test_tick_sends_success_with_status(context, monkeypatch):
    _workers(monkeypatch, [WorkerStats(name="a", connections=1, hashrate_10m=5.0)])
    await job.tick(context)
    url, text = context.sent_pings[-1]
    assert url == URL
    assert text.startswith("1 rig mining")


@pytest.mark.asyncio
async def test_tick_sends_fail_after_two_bad_checks(context, monkeypatch):
    _workers(monkeypatch, None)
    await job.tick(context)
    await job.tick(context)
    assert [url for url, _ in context.sent_pings] == [URL, URL + "/fail"]


@pytest.mark.asyncio
async def test_failed_pings_are_recorded_and_the_url_never_logged(
    tmp_path, monkeypatch, caplog
):
    async def refuse(url, text, timeout=10.0):
        return "ConnectError"

    monkeypatch.setattr(job.http, "post_text", refuse)
    _workers(monkeypatch, [WorkerStats(name="a", connections=1)])
    context = FakeContext(make_settings(tmp_path, heartbeat_url=URL))

    with caplog.at_level(logging.INFO, logger="rigmon.bot.handlers.heartbeat"):
        for _ in range(3):
            await job.tick(context)

    state = job.state_of(context.bot_data)
    assert state.failures_in_a_row == 3
    assert state.last_error == "ConnectError"
    assert "fake-check" not in caplog.text
    # Logged once, not on every failure.
    assert caplog.text.count("ping to") == 1


@pytest.mark.asyncio
async def test_recovery_is_logged(context, monkeypatch, caplog):
    _workers(monkeypatch, [WorkerStats(name="a", connections=1)])
    job.state_of(context.bot_data).failures_in_a_row = 4
    with caplog.at_level(logging.INFO, logger="rigmon.bot.handlers.heartbeat"):
        await job.tick(context)
    assert "answering again after 4" in caplog.text
    assert job.state_of(context.bot_data).last_ok_at is not None


# --- Scheduling ------------------------------------------------------------------------

class _Queue:
    def __init__(self):
        self.once: list[str] = []
        self.repeating: list[tuple[str, int]] = []

    def run_once(self, callback, when, name=None, job_kwargs=None, data=None):
        self.once.append(name)

    def run_repeating(self, callback, interval, first=None, name=None, job_kwargs=None):
        self.repeating.append((name, interval))


class _App:
    def __init__(self, settings):
        self.bot_data = {"rig_state": type("S", (), {"settings": settings})()}
        self.job_queue = _Queue()


def test_schedule_sends_start_then_pings_every_interval(tmp_path):
    app = _App(make_settings(tmp_path, heartbeat_url=URL, heartbeat_interval_secs=120))
    job.schedule(app)
    assert app.job_queue.once == [job.START_JOB_NAME]
    assert app.job_queue.repeating == [(job.JOB_NAME, 120)]


def test_no_url_means_no_heartbeat(tmp_path):
    app = _App(make_settings(tmp_path))
    job.schedule(app)
    assert app.job_queue.once == []
    assert app.job_queue.repeating == []


# --- /health ------------------------------------------------------------------------------

def test_health_line():
    off = health.check_heartbeat(
        configured=False, last_ok_age_secs=None, last_error="", failures_in_a_row=0
    )
    assert off.informational is True

    ok = health.check_heartbeat(
        configured=True, last_ok_age_secs=90, last_error="", failures_in_a_row=0
    )
    assert ok.status is health.Status.OK
    assert "1 min ago" in ok.detail

    failing = health.check_heartbeat(
        configured=True, last_ok_age_secs=900, last_error="HTTP 404", failures_in_a_row=3
    )
    assert failing.status is health.Status.WARNING
    assert "HTTP 404" in failing.problem
