"""Match a selected rapid-move instance to static navigation data, without authorizing it."""
from math import dist, isfinite


def _xyz(p):
    return (isinstance(p, (list, tuple)) and len(p) == 3
            and all(type(v) in (float, int) and isfinite(v) for v in p))


def predict_landing(state, connections):
    """Use nav.connections(current_surface) outside the drive loop. No nearest-POI fallback."""
    obs = state.get("interaction") or {}
    kind = {"rapid_ascent": "SMRapidAscent", "rapid_descent": "SMRapidDescent"}.get(obs.get("kind"))
    if (not kind or obs.get("selection") != "selected" or obs.get("usable") is not True
            or obs.get("source") != "special_event" or not obs.get("setup_id")):
        return None
    if (connections.get("status") != "ok" or not connections.get("mesh_revision")
            or connections.get("map_id") != (state.get("world") or {}).get("map_id")):
        return None
    evidence = obs["evidence"]
    matches = []
    for link in connections.get("links", ()):
        start, end = link.get("source_trigger") or {}, link.get("source_landing") or {}
        # The configured device number is an identity. Position is only a cross-check.
        if (link.get("kind") != kind or start.get("instance_id") != obs["setup_id"]
                or end.get("instance_id") != obs["setup_id"]
                or not evidence.get("template") or start.get("interacting_object_id") != evidence["template"]
                or end.get("interacting_object_id") != evidence["template"]):
            continue
        matches.append(link)
    if len(matches) != 1:
        return None
    link = matches[0]
    target = link["source_landing"].get("xyz_cm")
    floor = link.get("landing_cm")
    start = link["source_trigger"].get("xyz_cm")
    if not all(map(_xyz, (start, target, floor))) or not link.get("to_surface") or not link.get("link_id"):
        return None
    if (floor[2] - start[2]) * (1 if kind == "SMRapidAscent" else -1) <= 0:
        return None
    point = [evidence.get(k) for k in ("x", "y")]
    # For ascent, the observed marker is above the entrance. Its Z is not the floor.
    if kind == "SMRapidAscent" and (None in point or dist(start[:2], point) > 1.0):
        return None
    return dict(link_id=link["link_id"], setup_id=obs["setup_id"], mesh_revision=connections["mesh_revision"],
                map_version=connections.get("map_version"), map_id=connections["map_id"],
                configured_target_cm=list(target), expected_feet_cm=list(floor),
                expected_surface=link["to_surface"], projection_offset_cm=round(dist(target, floor), 3),
                prediction_only=True)


def check_landing(prediction, state, location, *, radius_cm=35.0, tolerance_z_cm=20.0):
    """Check an observed exit after activation, separately from predicting its position."""
    feet = (state.get("pose") or {}).get("feet_xyz_cm")
    evidence = (state.get("interaction") or {}).get("evidence") or {}
    if (not prediction or not _xyz(feet) or state.get("quality") != "ready"
            or (state.get("support") or {}).get("grounded") is not True
            or state.get("stationary") is not True or evidence.get("busy") is not False
            or (state.get("control") or {}).get("can_move") is not True
            or (state.get("world") or {}).get("map_id") != prediction["map_id"]):
        return None
    if (location.get("status") != "ok" or location.get("mesh_revision") != prediction["mesh_revision"]
            or location.get("map_id") != prediction["map_id"] or not _xyz(location.get("requested_cm"))
            or dist(location["requested_cm"], feet) > 0.01):
        return None
    target = prediction["expected_feet_cm"]
    xy = dist(feet[:2], target[:2])
    dz = feet[2] - target[2]
    surface_ok = location.get("surface") == prediction["expected_surface"]
    return dict(surface_ok=surface_ok, error_xy_cm=round(xy, 4), delta_z_cm=round(dz, 4),
                position_ok=surface_ok and xy <= radius_cm and abs(dz) <= tolerance_z_cm)
