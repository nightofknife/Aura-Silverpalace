"""Vehicle views over one frame of blocking components. XYZ is world centimetres."""

from __future__ import annotations

from math import cos, hypot, isfinite, radians, sin

from .environment_query import ROAD_COMPONENT, TRAM_PREFIXES
from .environment_scene import SceneError


def _groups(components):
    # A road traffic manager owns multiple independent vehicles. Conversely,
    # the sampled tram's floor, chassis and door rig can have different owners.
    trams = {}
    for c in components:
        if c["component_class"] == ROAD_COMPONENT:
            yield "road", [c]
        elif c.get("asset", "").startswith(TRAM_PREFIXES):
            pose = (*c["origin_cm"], *c["rotation_pyr_deg"])
            trams.setdefault(pose, []).append(c)
    for parts in trams.values():
        parts.sort(key=lambda c: ("_Main_" not in c["asset"], "_Floor_" not in c["asset"]))
        yield "tram", parts


def _basis(c, prev, dt):
    """Use a native velocity only when consistent with observed displacement."""
    m = c["motion"]
    if prev is None or m["state"] not in ("moving", "rotating", "stationary"):
        return None
    span = dt + prev.interval
    delta = [a - b for a, b in zip(c["origin_cm"], prev.start)]
    turn = ((c["rotation_pyr_deg"][1] - prev.start_yaw + 180) % 360 - 180) / span
    v = [k / span for k in delta]
    source = "position"
    native = c["native_velocity_cm_s"]
    if m["state"] != "moving":
        v = [0.0, 0.0, 0.0]
        if m["state"] == "stationary":
            turn = 0.0
    elif native is not None:
        measured = m["velocity_cm_s"]
        ratio = hypot(*native) / max(1.0, m["speed_cm_s"])
        if 0.4 <= ratio <= 2 and sum(a * b for a, b in zip(measured, native)) > 0:
            v, source = native, "component"
    return {
        "velocity_cm_s": [round(k, 3) for k in v],
        "yaw_rate_deg_s": round(turn, 3),
        "velocity_source": source,
        "window_s": round(span, 6),
    }


def vehicles(components, history, key_for, dt):
    """Group only observed, identifiable vehicle shapes. Never merge nearby road cars."""
    result = []
    for kind, parts in _groups(components):
        c = parts[0]
        m = c["motion"]
        coverage = "component_bounds" if any(p["shape"]["kind"] == "bounds" for p in parts) else "collision"
        if kind == "tram":
            names = {p["asset"] for p in parts}
            complete = {
                "SM_Railtrain_RailwayBus01_Main_A01",
                "SM_Railtrain_RailwayBus01_Floor_A01",
                "SK_Railtrain_RailwayBus01_Door_A01",
            }
            if not complete.issubset(names):
                coverage = "tram_parts_only"
        result.append(
            {
                "kind": kind,
                "track_id": m["track_id"],
                "component_ids": [p["component_id"] for p in parts],
                "geometry": coverage,
                "origin_cm": c["origin_cm"],
                "yaw_deg": c["rotation_pyr_deg"][1],
                "state": m["state"],
                "closing_xy_cm_s": m.get("closing_xy_cm_s"),
                "trend": _basis(c, history.get(key_for(c)), dt),
            }
        )
    return result


def predict_vehicle(vehicle, seconds):
    """Project the observed pivot at constant horizontal turn rate for up to half a second."""
    if (
        isinstance(seconds, bool)
        or not isinstance(seconds, (float, int))
        or not isfinite(seconds)
        or not 0 < seconds <= 0.5
    ):
        raise ValueError("Expected a horizon in (0, 0.5] seconds.")
    trend = vehicle["trend"]
    if trend is None:
        raise SceneError("no_vehicle_trend")
    x, y, z = vehicle["origin_cm"]
    vx, vy, vz = trend["velocity_cm_s"]
    turn = trend["yaw_rate_deg_s"] * seconds
    a = radians(turn) / 2
    scale = seconds * (sin(a) / a if abs(a) > 1e-8 else 1.0)
    return {
        "origin_cm": [
            round(x + scale * (vx * cos(a) - vy * sin(a)), 3),
            round(y + scale * (vx * sin(a) + vy * cos(a)), 3),
            round(z + seconds * vz, 3),
        ],
        "yaw_deg": round((vehicle["yaw_deg"] + turn + 180) % 360 - 180, 3),
        "horizon_s": seconds,
    }
