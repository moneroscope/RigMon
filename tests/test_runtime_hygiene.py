"""Three things the rig's console showed that the log should handle better.

* "Run time of job 'live' ... was missed by 0:00:02.5": APScheduler skipped a
  run because it started more than one second late.
* Those lines had no timestamp and never reached bot_log.log, because
  library loggers had no handler.
* A full WinError 10053 traceback after a Telegram outage: a Windows asyncio
  quirk when tidying up a connection the other side already dropped.
"""

from __future__ import annotations

import ast
import logging
from pathlib import Path

import pytest

from rigmon.bot import jobs
from rigmon.infra import aio
from rigmon.infra import logging as log_setup

SOURCE = Path(__file__).resolve().parent.parent / "rigmon"


# --- 1. Late jobs still run --------------------------------------------------------

def test_jobs_get_a_grace_period_and_coalesce():
    kwargs = jobs.job_kwargs()
    assert kwargs["misfire_grace_time"] >= 30
    assert kwargs["coalesce"] is True


def test_each_call_gets_its_own_copy():
    first = jobs.job_kwargs()
    first["misfire_grace_time"] = 1
    assert jobs.job_kwargs()["misfire_grace_time"] == jobs.MISFIRE_GRACE_SECS


def test_every_scheduling_call_passes_the_job_settings():
    """A job scheduled without them would skip runs again when the PC stalls."""
    missing = []
    for path in SOURCE.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"run_repeating", "run_once", "run_daily", "run_monthly"}
            ):
                if not any(keyword.arg == "job_kwargs" for keyword in node.keywords):
                    missing.append(f"{path.relative_to(SOURCE)}:{node.lineno}")
    assert not missing, f"scheduled without job_kwargs: {missing}"


# --- 2. Library messages reach bot_log.log ------------------------------------------

@pytest.fixture
def isolated_logging():
    """Run setup(), then put both loggers back exactly as they were."""
    root = logging.getLogger()
    bot = logging.getLogger("rigmon")
    saved = (
        list(root.handlers),
        root.level,
        list(bot.handlers),
        bot.level,
        bot.propagate,
    )
    yield
    for handler in root.handlers + bot.handlers:
        if getattr(handler, "_rigmon", False):
            handler.close()
    root.handlers[:] = saved[0]
    root.setLevel(saved[1])
    bot.handlers[:] = saved[2]
    bot.setLevel(saved[3])
    bot.propagate = saved[4]


def _flush():
    for handler in logging.getLogger().handlers:
        handler.flush()


def test_library_warnings_are_written_with_a_timestamp(tmp_path, isolated_logging):
    log_file = tmp_path / "bot_log.log"
    log_setup.setup(console=False, to_file=True, log_file=log_file)

    logging.getLogger("apscheduler.executors.default").warning(
        'Run time of job "live" was missed by 0:00:02.5'
    )
    _flush()
    text = log_file.read_text(encoding="utf-8")
    assert "was missed by" in text
    assert "apscheduler.executors.default" in text
    # Timestamped like every other line: "YYYY-MM-DD HH:MM:SS WARNING ..."
    assert text.split(" WARNING")[0].count("-") == 2


def test_library_info_chatter_stays_out(tmp_path, isolated_logging):
    log_file = tmp_path / "bot_log.log"
    log_setup.setup(console=False, to_file=True, log_file=log_file)
    logging.getLogger("apscheduler.scheduler").info("Added job ...")
    _flush()
    assert "Added job" not in log_file.read_text(encoding="utf-8")


def test_bot_messages_are_not_written_twice(tmp_path, isolated_logging):
    log_file = tmp_path / "bot_log.log"
    log_setup.setup(console=False, to_file=True, log_file=log_file)
    logging.getLogger("rigmon.test").warning("exactly once")
    _flush()
    assert log_file.read_text(encoding="utf-8").count("exactly once") == 1


def test_setup_twice_does_not_duplicate_handlers(tmp_path, isolated_logging):
    log_file = tmp_path / "bot_log.log"
    log_setup.setup(console=False, to_file=True, log_file=log_file)
    log_setup.setup(console=False, to_file=True, log_file=log_file)
    ours = [h for h in logging.getLogger().handlers if getattr(h, "_rigmon", False)]
    assert len(ours) == 1


# --- 3. WinError 10053 is one line, not a traceback ---------------------------------

class _Loop:
    def __init__(self):
        self.defaulted: list[dict] = []

    def default_exception_handler(self, context):
        self.defaulted.append(context)


def _context(exception):
    return {
        "message": "Exception in callback _ProactorBasePipeTransport._call_connection_lost()",
        "exception": exception,
    }


@pytest.mark.parametrize(
    "error",
    [
        ConnectionAbortedError(10053, "An established connection was aborted"),
        ConnectionResetError(10054, "reset by peer"),
        BrokenPipeError(32, "broken pipe"),
    ],
)
def test_benign_disconnects_are_one_info_line(error, caplog):
    previous_calls: list[dict] = []
    handler = aio.make_exception_handler(lambda loop, ctx: previous_calls.append(ctx))
    with caplog.at_level(logging.INFO, logger="rigmon.infra.aio"):
        handler(_Loop(), _context(error))
    assert previous_calls == []
    records = [r for r in caplog.records if r.name == "rigmon.infra.aio"]
    assert len(records) == 1
    assert records[0].levelno == logging.INFO
    assert records[0].exc_info is None


def test_real_errors_still_reach_the_previous_handler():
    previous_calls: list[dict] = []
    handler = aio.make_exception_handler(lambda loop, ctx: previous_calls.append(ctx))
    context = _context(ValueError("a real bug"))
    handler(_Loop(), context)
    assert previous_calls == [context]


def test_without_a_previous_handler_asyncio_default_is_used():
    loop = _Loop()
    context = _context(RuntimeError("boom"))
    aio.make_exception_handler(None)(loop, context)
    assert loop.defaulted == [context]


@pytest.mark.asyncio
async def test_install_on_the_running_loop():
    import asyncio

    loop = asyncio.get_running_loop()
    before = loop.get_exception_handler()
    try:
        aio.install_exception_filter()
        assert loop.get_exception_handler() is not before
    finally:
        loop.set_exception_handler(before)
