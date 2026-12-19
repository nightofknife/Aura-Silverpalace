"""Controls for one decision, or a finite script with no stops between steps."""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from math import hypot

from ....aura_base.src.platform.contracts import TargetRuntimeError
from .drive_look import valid_look

# End an interaction-aware drive with immediate release, without waiting for
# coast or switching gait. Only the device executor may subsequently send F.
HANDOFF = object()


def invalid(message):
    raise TargetRuntimeError("drive_invalid", message)


def direction_keys(right, forward):
    """The eight full-strength keyboard directions. Preserve all other vectors."""
    if abs(hypot(right, forward) - 1) > 1e-6:
        return ()
    if right and forward and abs(abs(right) - abs(forward)) > 1e-6:
        return ()
    return tuple(key for value, key in ((forward, "w"), (-forward, "s"), (right, "d"), (-right, "a"))
                 if value > 0)


@dataclass(frozen=True)
class Drive:
    """Camera-relative motion. Look uses signed hundredths of each axis's maximum rate."""
    forward: float = 0
    right: float = 0
    gait: str = "keep"
    sprint: bool = False
    look_yaw: float = 0
    look_pitch: float = 0
    jump_id: int | None = None
    revision: int = 0
    seq: int | None = None
    expires_ms: float | None = None  # relative to the start of active control

    def __post_init__(self):
        for v in (self.forward, self.right):
            if type(v) not in (int, float) or not -1 <= v <= 1:
                invalid("Expected finite direction axes in [-1, 1].")
        if not valid_look(self.look_yaw) or not valid_look(self.look_pitch):
            invalid("Expected look axes in [-1, 1] in steps of 0.01.")
        if type(self.sprint) is not bool or self.gait not in ("keep", "walk", "run"):
            invalid("Unknown gait or sprint request.")
        if self.sprint and (self.gait == "walk" or not (self.forward or self.right)):
            invalid("Held Shift requires movement in running gait.")
        if type(self.revision) is not int or not 0 <= self.revision < 2**53:
            invalid("Invalid route revision.")
        for value in (self.jump_id, self.seq):
            if value is not None and (type(value) is not int or not 0 <= value < 2**53):
                invalid("Expected a nonnegative integer operation or sequence ID.")
        if self.expires_ms is not None and (
                type(self.expires_ms) not in (int, float) or not 0 < self.expires_ms < 2**53):
            invalid("Expected a deadline in active milliseconds.")

    @property
    def axes(self):
        magnitude = max(1., hypot(self.right, self.forward))
        return self.right/magnitude, self.forward/magnitude


def validate_run(duration_ms, hz, restore_gait, record):
    if type(duration_ms) is not int or not 100 <= duration_ms < 2**53:
        invalid("Expected a finite integer duration of at least 100 ms.")
    if type(hz) is not int or not 10 <= hz <= 60:
        invalid("Expected integer control frequency from 10 to 60 Hz.")
    if type(restore_gait) is not bool or type(record) is not bool:
        invalid("Expected boolean restoration and recording flags.")


class DriveScript:
    """Validate the *entire* sequence before any input. Never replay missed slots."""

    def __init__(self, steps):
        if not isinstance(steps, list) or not 1 <= len(steps) <= 256:
            invalid("Expected 1–256 timed controls.")
        self.ends = []
        self.commands = []
        self.duration_ms = 0
        for step in steps:
            if not isinstance(step, dict):
                invalid("Expected a control object.")
            values = dict(step)
            length = values.pop("duration_ms", None)
            if type(length) is not int or length < 100 or self.duration_ms + length > 60000:
                invalid("Steps must last at least 100 ms and total at most 60 seconds.")
            if "seq" in values or "expires_ms" in values:
                invalid("Timed steps already have an order and duration.")
            try:
                command = Drive(**values)
            except TypeError as exc:
                invalid(str(exc))
            if self.commands and command.revision < self.commands[-1].revision:
                invalid("Route revision cannot decrease.")
            self.duration_ms += length
            self.ends.append(self.duration_ms)
            self.commands.append(command)

    def __call__(self, state, elapsed_ms):
        index = bisect_right(self.ends, elapsed_ms)
        return self.commands[index] if index < len(self.commands) else None
