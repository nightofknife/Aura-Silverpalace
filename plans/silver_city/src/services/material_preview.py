"""Check a proposed pickup trip with the PC walker before spending a teleport."""
from __future__ import annotations

from dataclasses import replace
from math import dist
from typing import TYPE_CHECKING

from ....aura_base.src.platform.contracts import TargetRuntimeError
from .device_navigation import MODES, first_leg
from .interaction_landing import _xyz

if TYPE_CHECKING:
    from .material_routes import Trip


def plan_options(links, observed):
    """Match DeviceTravel's ordered device scope and rolling ground walk."""
    ordered = list(links)
    devices = list(dict.fromkeys(link.partition("|")[0] for link in ordered))
    if len(set(ordered)) != len(ordered) or any(kind not in MODES for kind in devices):
        raise ValueError("Expected distinct directed navigation links")
    options = dict(grounded=True, route_style="fastest", capabilities=devices,
                   max_transfers=len(ordered), via_devices=ordered or None)
    if devices:
        mode = "observed" if all(link in observed for link in ordered) else "estimated"
        options.update({MODES[kind]: mode for kind in devices})
    else:
        options["rolling_walk"] = True
    return options


def _available(route):
    status, reason = route.get("status"), route.get("reason")
    if status == "ok":
        return True
    if status in {"unreachable", "outside_coverage", "surface_ambiguous", "temporarily_blocked",
                  "conditions_unmet", "link_unverified"}:
        return False
    if status == "coverage_unknown" and reason in {
        None, "incomplete_corridor", "invalid_stable_corridor", "step_contact", "no_ground_profile",
        "no_directed_path", "no_feasible_prediction",
    }:
        return False
    raise TargetRuntimeError("material_preflight", "采集路线预测失败，未传送。",
                             {"status": status, "reason": reason})


def _validate(route, goal, links):
    parts = route["segments"]
    if (len(parts) != 2 * len(links) + 1 or any(p["kind"] != "walk" for p in parts[::2])
            or any(p["link_id"] != link or p["kind"] != link.partition("|")[0]
                   for p, link in zip(parts[1::2], links))):
        raise TargetRuntimeError("material_preflight", "预测路线的装置顺序已改变，未传送。")
    target = route["target"]
    if (route.get("route_style") != "fastest" or (route.get("motion") or {}).get("predicted_arrival") is not True
            or target.get("arrival") != "settled" or target.get("require_grounded") is not True
            or target.get("region") != goal.region or parts[-1]["end"] != target
            or not _xyz(target.get("requested_cm")) or tuple(target["requested_cm"]) != tuple(goal.feet)
            or not _xyz(target.get("feet_cm")) or dist(target["feet_cm"], goal.feet) > .5):
        raise TargetRuntimeError("material_preflight", "未确认行走预测到达选定的采集站位，未传送。")


def preflight(nav, trip: Trip, origin, observed, check, *, failed_walks=None, heading=None,
              rejected=None, on_prediction=None) -> Trip | None:
    """Plan while idle. Navigation will plan again from the measured landing."""
    options = plan_options(trip.links, observed)
    if heading is not None:
        if set(heading) - {"camera_yaw", "camera_pitch", "character_yaw", "gait"}:
            raise ValueError("Unexpected navigation heading field")
        options.update(heading)
    # Only share an identical, directed post-device walk within this search.
    # The first leg always depends on the chosen pin. A terminal leg also
    # depends on the precise pickup stance, even on the same floor.
    failed = set() if failed_walks is None else failed_walks
    following = dict(zip(trip.links, (*trip.links[1:], None)))
    for index, feet in enumerate((trip.goal.feet, *trip.alternatives)):
        check()
        keys = {(a, b): (a, b, None if b else tuple(feet)) for a, b in following.items()}
        if any(key in failed for key in keys.values()):
            continue
        # Only memoize a deterministic prediction from a fixed pin in this
        # harvest. A changed stance, transfer, direction or observed mode
        # gets a new prediction. Never cache an actual drive or a live pose.
        key = None
        if rejected is not None and heading is None and trip.pin is not None:
            key = (trip.pin, tuple(origin), tuple(feet), tuple(trip.links), all(k in observed for k in trip.links))
            if key in rejected:
                failed.update(rejected[key])
                continue
        if on_prediction is not None:
            on_prediction()
        route = nav.plan(origin, feet, **options)
        check()
        if not _available(route):
            if route.get("endpoint") == "start":
                return None
            if route.get("status") == "coverage_unknown" and route.get("reason") == "no_feasible_prediction":
                failures = set()
                for leg in route.get("failed_walks", ()):
                    pair = leg["after_link"], leg["before_link"]
                    if pair in keys:
                        failures.add(keys[pair])
                failed.update(failures)
                if key is not None:
                    rejected[key] = frozenset(failures)
            continue
        goal = replace(trip.goal, feet=feet)
        _validate(route, goal, trip.links)
        first_leg(route, nav)
        check()
        # Once a device is involved, no alternative may replay that transfer.
        return replace(trip, goal=goal, alternatives=() if trip.links else trip.alternatives[index:])
    return None
