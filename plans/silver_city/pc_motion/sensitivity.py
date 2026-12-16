"""Offline release-time sensitivity at a proposed final control interval."""

from __future__ import annotations

from dataclasses import dataclass
from math import dist, isfinite

from ..motion import GAITS


@dataclass(frozen=True)
class Release:
    frames: int
    interval_s: float
    phase: str
    position: tuple[float, float, float]
    settled: tuple[float, float, float]

    @property
    def coast_cm(self):
        return dist(self.position[:2], self.settled[:2])


def release_window(env, command, dt):
    """Try releasing one physics frame early, on time and one frame late.

    Call before applying the last command. Its camera increment is held
    constant. Returns valid alternatives only and restores the caller's state,
    including stride, heading and queued gait transitions, on every exit.
    No observed position after the branch point is needed.
    """
    if not isfinite(dt) or not 1e-6 <= dt <= 0.25:
        raise ValueError("Expected a decision interval in seconds up to 250 ms")
    initial = env.snapshot()
    outcomes = []
    try:
        for offset in (-1, 0, 1):
            interval = dt + offset / env.hz
            if not 1e-6 <= interval <= 0.25:
                continue
            env.restore(initial)
            last = env.advance(command, interval)
            settled = env.wait(3.5, gait=GAITS[int(last.gait)])
            outcomes.append(
                Release(
                    offset,
                    interval,
                    last.clip or last.phase,
                    last.position,
                    settled.position,
                )
            )
    finally:
        env.restore(initial)
    return tuple(outcomes)
