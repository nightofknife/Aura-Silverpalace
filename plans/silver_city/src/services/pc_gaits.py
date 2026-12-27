"""Measured PC gait transitions and the state of one continuous forward axis.

Units are centimetres, seconds and degrees. See docs/research/pc-fixed-walker.md.
All state belongs to a single follower, not to a plan or a traffic snapshot.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import inf

STOP, WALK, RUN, SPRINT = range(4)
NAMES = ("stop", "walk", "run", "sprint")
SPEED = (0., 150., 450., 701.003)
SHIFT_LATCH_MS = 1170
PERIOD = .05
TURN_DPS = 100.


@dataclass(frozen=True)
class Change:
    distance: float
    seconds: float
    # Room to reserve, including one nominal decision at the source speed.
    room: float


# Straight PC 1.0.0.36, continuous forward axis. These are integrated
# displacements through speed settling, not ideal constant accelerations.
_NONE = Change(0., 0., 0.)
_CHANGES = {
    (STOP, WALK): Change(100, .85, 105),
    (STOP, RUN): Change(288, .75, 300),
    (STOP, SPRINT): Change(174, .45, 215),
    (WALK, RUN): Change(65, .244, 90),
    (WALK, SPRINT): Change(130, .35, 160),
    (RUN, SPRINT): Change(106, .20, 210),
    (RUN, WALK): Change(54, .15, 90),
    (SPRINT, RUN): Change(125, .20, 160),
    (SPRINT, WALK): Change(146, .30, 190),
}
_SHORT = {RUN: Change(55, .10, 170), WALK: Change(76, .20, 120)}
_PIVOT = {WALK: Change(153, 1.45, 156), RUN: Change(107, .50, 135), SPRINT: Change(201, .65, 215)}


def change(source, target, *, short=False, pivot=False):
    if source == target:
        return _NONE
    if source == STOP and pivot:
        return _PIVOT[target]
    if source == SPRINT and short:
        return _SHORT[target]
    return _CHANGES[source, target]


def traversal_time(distance, source, cruise, exit_gait, *, pivot=False, period=PERIOD):
    """Compare alternatives over the same length and exit speed.

    A short straight cannot spend its acceleration distance a second time
    braking for the next bend. An open preview end has no exit constraint.
    """
    up = change(source, cruise, pivot=pivot)
    down = change(cruise, exit_gait) if exit_gait is not None else _NONE
    margin = max(0., period - PERIOD) * (SPEED[source] + SPEED[cruise])
    if distance < up.room + down.room + margin:
        return inf
    return up.seconds + max(0., distance - up.distance - down.distance) / SPEED[cruise] + down.seconds


class ForwardGaits:
    """Translate requested gait into individual Shift edges without dropping forward."""

    def __init__(self):
        self.since = None
        self.pending = None
        self.last = None
        self.taps = 0

    def observe(self, motion):
        # Update from the applied action. Gait confirmation may lag the Shift
        # press by hundreds of milliseconds, especially on a pivot start.
        if not motion.shift:
            self.since = None
        elif self.since is None:
            self.since = motion.ms - motion.held_ms
        return 0. if self.since is None else max(0., motion.ms - self.since)

    def dispatch(self, requested, motion, held_ms, allow_sprint=True):
        return self.dispatch_held(requested, motion.gait, motion.forward, motion.shift,
                                  motion.ms, held_ms, allow_sprint)

    def dispatch_held(self, requested, gait, forward, shift, ms, held_ms, allow_sprint=True):
        """Use the same confirmed Shift transition for an actor or a direct axis request."""
        if requested == STOP or not allow_sprint or not forward:
            self.pending = None
        if self.pending is not None:
            # Keep the lower of the two requests if the route tightens during
            # the transition. Never repeat a tap while waiting for feedback.
            target = min(requested, self.pending)
            if self.last == RUN and gait == "sprint" and not shift:
                output = SPRINT
                self.taps += 1
                self.pending = target
            else:
                output = target
                self.pending = None
        elif (requested in (WALK, RUN) and gait == "sprint" and allow_sprint and
              forward and shift and held_ms >= SHIFT_LATCH_MS):
            self.pending = requested
            output = RUN
        else:
            output = requested
        if output == SPRINT and not shift:
            self.since = ms
        self.last = output
        return output
