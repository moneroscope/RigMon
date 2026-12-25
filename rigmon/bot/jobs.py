"""Scheduling settings shared by every recurring and one-off job.

APScheduler, which runs python-telegram-bot's JobQueue, allows a job to start
at most one second late by default. Any later and it **skips that run** and
prints "Run time of job ... was missed by 0:00:02.5". On the rig that happened
every day at the same time, when something else on the PC stalled it for a
couple of seconds, so /live and the watcher silently lost a run.

``misfire_grace_time`` lets a late job still run if it is up to this many
seconds behind. ``coalesce`` collapses several missed runs (after the PC
slept, say) into one, instead of firing them back to back.
"""

from __future__ import annotations

MISFIRE_GRACE_SECS = 30

JOB_KWARGS: dict = {"misfire_grace_time": MISFIRE_GRACE_SECS, "coalesce": True}


def job_kwargs() -> dict:
    """A fresh copy for each scheduling call, so no job shares a mutable dict."""
    return dict(JOB_KWARGS)
