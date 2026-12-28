"""Match a selected rapid-move instance to static navigation data, without authorizing it."""
from math import dist, isfinite

ASCENT_MARKER_TOLERANCE_CM = 4.0


def _xyz(p):
    return (isinstance(p, (list, tuple)) and len(p) == 3
            and all(type(v) in (float, int) and isfinite(v) for v in p))


def predict_fixed_landing(state, index, *, planner=None):
    """Resolve a fresh fixed-hook prompt. Only type 3 has a measured landing offset."""
    obs = state.get("interaction") or {}
    sample = state.get("sample") or {}
    # A single fresh prompt can precede the stationary window. Only check_landing
    # needs a full history to verify settling.
    if (state.get("quality") not in ("ready", "partial") or sample.get("source") != "live"
            or sample.get("duplicate") or sample.get("game_time_s") is None
            or type(sample.get("read_ms")) not in (float, int) or not 0 <= sample["read_ms"] <= 150
            or sample.get("reset") or sample.get("error") or obs.get("kind") != "hook"
            or obs.get("usable") is not True or (obs.get("evidence") or {}).get("busy") is not False):
        return None
    match = index.match(state)
    fixed = (match or {}).get("fixed")
    if not fixed or fixed["status"] != "projected":
        return None
    result = dict(**{k: match[k] for k in ("device", "setup_id", "map_id", "map_version", "mesh_revision")},
                  point_id=obs["point_id"], **fixed)
    origin = (state.get("pose") or {}).get("feet_xyz_cm")
    target, base = fixed["configured_target_cm"], fixed["expected_feet_cm"]
    if fixed["hook_type"] == 2 and planner is not None:
        if not _xyz(origin):
            return None
        scope = {k: match[k] for k in ("map_id", "map_version", "mesh_revision")}
        stop = planner.fixed_landing(match["device"], origin, hook_type=2, **scope)
        link = f'SMHook|{match["device"]}|type2'
        if (stop.get("status") != "ok" or any(stop.get(k) != v for k, v in scope.items())
                or stop.get("device") != match["device"] or stop.get("link_id") != link
                or stop.get("hook_type") != 2 or stop.get("offset_cm") != 0
                or not stop.get("fixed_hook_revision") or stop["fixed_hook_revision"] != planner.info.get("fixed_hook_revision")
                or stop.get("expected_surface") != fixed["expected_surface"]
                or any(not _xyz(stop.get(k)) or dist(stop[k], xyz) > .01 for k, xyz in (
                    ("configured_target_cm", target), ("expected_feet_cm", base), ("landing_cm", base),
                    ("origin_cm", origin), ("aim_xyz_cm", fixed["aim_xyz_cm"])))):
            return None
        result.update(origin_cm=list(origin), offset_cm=0., surface_basis="base_projection",
                      landing_cm=stop["landing_cm"], link_id=link, fixed_hook_revision=stop["fixed_hook_revision"])
        return result
    if fixed["hook_type"] != 3:
        return result
    if not _xyz(origin) or (length := dist(origin[:2], target[:2])) < .01:
        return None
    # The measured overshoot starts at the configured XY, along the vector
    # from the activation stance. Do not extend the camera or aim vector.
    offset = 38.0
    shifted = [target[i] + offset * (target[i]-origin[i])/length for i in (0, 1)] + [base[2]]
    result.update(origin_cm=list(origin), offset_cm=offset, base_feet_cm=base,
                  base_surface=fixed["expected_surface"], expected_feet_cm=shifted,
                  surface_basis="base_projection")
    if planner is not None:
        scope = {k: match[k] for k in ("map_id", "map_version", "mesh_revision")}
        stop = planner.fixed_landing(match["device"], origin, **scope)
        if (stop.get("status") != "ok" or any(stop.get(k) != v for k, v in scope.items())
                or stop.get("device") != match["device"] or stop.get("hook_type") != 3
                or not _xyz(stop.get("expected_feet_cm")) or dist(shifted, stop["expected_feet_cm"]) > .01):
            return None
        result.update(expected_surface=stop["expected_surface"], landing_cm=stop["landing_cm"],
                      link_id=stop["link_id"], fixed_hook_revision=stop["fixed_hook_revision"],
                      surface_basis="compensated_projection")
    return result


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
    if kind == "SMRapidAscent" and (not all(type(v) in (float, int) and isfinite(v) for v in point)
                                   or dist(start[:2], point) > ASCENT_MARKER_TOLERANCE_CM):
        return None
    if kind == "SMRapidDescent":
        aim = link.get("aim_xyz_cm")
        marker = [*point, evidence.get("z")]
        if (evidence.get("descent") is not True or evidence.get("down_event") is not True
                or not _xyz(aim) or not _xyz(marker) or dist(aim, marker) > 2):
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
