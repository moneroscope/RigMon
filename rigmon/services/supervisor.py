"""Deciding when to restart a crashed miner.

Pure, like the alarm state machines: it takes which processes are running and
returns what to do, so the debounce, the restart budget and the "stopped on
purpose" rule are testable without Windows. The job that acts on the decisions
lives in ``bot/handlers/supervisor.py``.

Rules, in order:

1. A process stopped through ``/proc`` (or by the critical-temperature
   shutdown) is *held* and never restarted until it is started again through
   ``/proc``.
2. A process must be missing on ``missing_checks`` consecutive checks.
3. At most ``max_restarts`` restarts per ``window_secs``. Past that it gives up,
   says so once, and stays quiet until the process is seen running again. A
   binary that crashes on start would otherwise be relaunched forever.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from rigmon.settings import SupervisorSettings

RESTART = "restart"
GAVE_UP = "gave_up"
RECOVERED = "recovered"


@dataclass(frozen=True, slots=True)
class Decision:
    name: str
    kind: str
    # Restarts used inside the current window, including this one.
    count: int = 0


@dataclass
class SupervisorState:
    """Carried between checks and persisted across restarts."""

    held: set[str] = field(default_factory=set)
    misses: dict[str, int] = field(default_factory=dict)
    restarts: dict[str, list[float]] = field(default_factory=dict)
    gave_up: set[str] = field(default_factory=set)

    def hold(self, name: str) -> None:
        """Mark as stopped on purpose."""
        self.held.add(name)
        self.misses.pop(name, None)

    def release(self, name: str) -> None:
        """Started on purpose: supervise again, with a fresh budget."""
        self.held.discard(name)
        self.gave_up.discard(name)
        self.misses.pop(name, None)
        self.restarts.pop(name, None)

    def refund(self, name: str, stamp: float, missing_checks: int) -> None:
        """Undo a restart decision that was not carried out.

        The restart was counted against the budget when it was decided. If it
        then could not run (an update had started meanwhile), keeping the
        count would let auto-restart give up on a process it never actually
        restarted. The miss count is restored so the next eligible check
        restarts it straight away.
        """
        stamps = self.restarts.get(name)
        if stamps and stamps[-1] == stamp:
            stamps.pop()
        if not stamps:
            self.restarts.pop(name, None)
        self.misses[name] = max(0, missing_checks - 1)

    def to_dict(self) -> dict:
        return {
            "held": sorted(self.held),
            "misses": dict(self.misses),
            "restarts": {name: list(stamps) for name, stamps in self.restarts.items()},
            "gave_up": sorted(self.gave_up),
        }

    @classmethod
    def from_dict(cls, payload: object) -> SupervisorState:
        """Rebuild from persisted JSON, dropping anything malformed."""
        if not isinstance(payload, dict):
            return cls()

        def names(key: str) -> set[str]:
            raw = payload.get(key)
            if not isinstance(raw, list):
                return set()
            return {str(item) for item in raw if isinstance(item, str)}

        misses_raw = payload.get("misses")
        misses = (
            {
                str(name): int(count)
                for name, count in misses_raw.items()
                if isinstance(count, int) and not isinstance(count, bool)
            }
            if isinstance(misses_raw, dict)
            else {}
        )
        restarts_raw = payload.get("restarts")
        restarts: dict[str, list[float]] = {}
        if isinstance(restarts_raw, dict):
            for name, stamps in restarts_raw.items():
                if isinstance(stamps, list):
                    restarts[str(name)] = [
                        float(stamp)
                        for stamp in stamps
                        if isinstance(stamp, (int, float)) and not isinstance(stamp, bool)
                    ]
        return cls(
            held=names("held"),
            misses=misses,
            restarts=restarts,
            gave_up=names("gave_up"),
        )


def evaluate(
    state: SupervisorState,
    running: dict[str, bool],
    now: float,
    config: SupervisorSettings,
) -> list[Decision]:
    """Advance the supervisor and return what to do this check.

    ``running`` holds only processes the caller could check; anything absent
    from it is skipped rather than treated as stopped.
    """
    decisions: list[Decision] = []

    for name in config.processes:
        if name not in running:
            continue

        if running[name]:
            state.misses.pop(name, None)
            if name in state.gave_up:
                state.gave_up.discard(name)
                state.restarts.pop(name, None)
                decisions.append(Decision(name, RECOVERED))
            continue

        if name in state.held or name in state.gave_up:
            continue

        misses = state.misses.get(name, 0) + 1
        if misses < config.missing_checks:
            state.misses[name] = misses
            continue
        state.misses.pop(name, None)

        recent = [
            stamp for stamp in state.restarts.get(name, []) if now - stamp < config.window_secs
        ]
        if len(recent) >= config.max_restarts:
            state.restarts[name] = recent
            state.gave_up.add(name)
            decisions.append(Decision(name, GAVE_UP, len(recent)))
            continue

        recent.append(now)
        state.restarts[name] = recent
        decisions.append(Decision(name, RESTART, len(recent)))

    return decisions
