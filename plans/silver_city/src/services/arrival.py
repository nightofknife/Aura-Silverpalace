"""Final-ground arrival policy, kept separate from planner and corridor tolerances."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from math import dist, isfinite
from typing import Callable

from .device_navigation import at_trigger, controlled_motion, feet
from .interaction_landing import _xyz


def _number(value):
    return type(value) in (int, float) and isfinite(value)


@dataclass(frozen=True)
class Arrival:
    """A callback is a pure, quick test of one motion sample, never an input action.

    Exact retains the route's normal small tolerance. Radius is measured from
    the requested feet or an explicit interaction center. A true moving sample
    requests braking only. A fresh ground observation must pass again at rest.
    """
    mode: str = "exact"
    radius_cm: float | None = None
    tolerance_z_cm: float | None = None
    center_cm: tuple[float, float, float] | None = None
    predicate: Callable[[dict], bool] | None = None
    fallback_to_point: bool = False

    @classmethod
    def exact(cls):
        return cls()

    @classmethod
    def radius(cls, radius_cm, *, tolerance_z_cm=40., center_cm=None, predicate=None,
               fallback_to_point=False):
        return cls("radius", radius_cm, tolerance_z_cm, center_cm, predicate, fallback_to_point)

    @classmethod
    def condition(cls, predicate, *, fallback_to_point=False):
        return cls("condition", predicate=predicate, fallback_to_point=fallback_to_point)

    @classmethod
    def rapid(cls, action):
        """Use the lift's own entry shape as a reason to inspect its prompt."""
        def inside(state):
            return at_trigger(feet(state), action)

        if action["kind"] == "SMRapidAscent":
            # The marker's visual height differs from the walkable floor.
            center = (*action["aim_xyz_cm"][:2], action["trigger"]["feet_cm"][2])
            return cls.radius(action["trigger_radius_cm"], tolerance_z_cm=45, center_cm=center,
                              predicate=inside, fallback_to_point=True)
        if action["kind"] == "SMRapidDescent":
            # Only the approach side of the oriented box is a safe entry.
            return cls.condition(inside, fallback_to_point=True)
        raise ValueError("Expected a rapid ascent or descent.")

    def __post_init__(self):
        if self.mode not in ("exact", "radius", "condition") or type(self.fallback_to_point) is not bool:
            raise ValueError("Invalid arrival mode or fallback.")
        if self.mode == "radius":
            if (not _number(self.radius_cm) or self.radius_cm <= 0
                    or not _number(self.tolerance_z_cm) or self.tolerance_z_cm < 0):
                raise ValueError("Expected a positive horizontal radius and a nonnegative height tolerance.")
            if self.center_cm is not None:
                if not _xyz(self.center_cm):
                    raise ValueError("Expected a finite XYZ interaction center in cm.")
                object.__setattr__(self, "center_cm", tuple(self.center_cm))
        elif any(v is not None for v in (self.radius_cm, self.tolerance_z_cm, self.center_cm)):
            raise ValueError("Only a radius arrival accepts geometric options.")
        if self.mode == "exact" and (self.predicate is not None or self.fallback_to_point):
            raise ValueError("Exact arrival uses the planned ground endpoint.")
        if (self.mode == "condition" or self.predicate is not None) and not callable(self.predicate):
            raise ValueError("Arrival condition must be callable.")

    def matches(self, state, goal):
        """Works on motion-only frames as well as settled interaction frames."""
        if self.mode == "exact":
            return False
        feet = (state.get("pose") or {}).get("feet_xyz_cm")
        if not controlled_motion(state) or state["world"].get("in_combat") is not False:
            return False
        if self.mode == "radius":
            center = self.center_cm or goal
            if (dist(feet[:2], center[:2]) > self.radius_cm
                    or abs(feet[2]-center[2]) > self.tolerance_z_cm):
                return False
        if self.predicate is None:
            return True
        ok = self.predicate(deepcopy(state))
        if type(ok) is not bool:
            raise ValueError("An arrival predicate must return a bool.")
        return ok
