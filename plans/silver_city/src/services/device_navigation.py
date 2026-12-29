"""Geometry and live identity checks for directed PC special-move segments."""
from __future__ import annotations

from dataclasses import replace
from math import ceil, dist

from .ground_path import GroundPath, Leg
from .interaction_landing import ASCENT_MARKER_TOLERANCE_CM, _xyz, predict_fixed_landing, predict_landing
from .route_height import sample_heights

RAPIDS = ("SMRapidAscent", "SMRapidDescent")
MODES = {"SMRapidAscent": "rapid_ascents", "SMRapidDescent": "rapid_descents",
         "SMHook": "fixed_hooks", "SMFP": "spline_hooks"}
REVISIONS = {"SMRapidAscent": "rapid_ascent_revision", "SMRapidDescent": "rapid_descent_revision",
             "SMHook": "fixed_hook_revision",
             "SMFP": "spline_hook_revision"}


def feet(state):
    return (state.get("pose") or {}).get("feet_xyz_cm")


def controlled(state, *, require_stop=True):
    """Use moving frames for acquisition. Initial and post-flight checks require rest."""
    ev = (state.get("interaction") or {}).get("evidence") or {}
    return (controlled_motion(state, require_stop=require_stop)
            and ev.get("normal") is True and ev.get("busy") is False)


def controlled_motion(state, *, require_stop=False):
    """A fresh controllable motion frame alone may request braking, never an interaction."""
    c, s = state.get("control") or {}, state.get("support") or {}
    sample = state.get("sample") or {}
    return (state.get("quality") == "ready" and _xyz(feet(state))
            and (not require_stop or state.get("stationary") is True)
            and (state.get("world") or {}).get("map_id") == "SP_OW_Main"
            and sample.get("source") == "live" and sample.get("center_source") == "player"
            and not sample.get("duplicate") and not sample.get("error") and not sample.get("reset")
            and sample.get("game_time_s") is not None and sample.get("generation") is not None
            and type(sample.get("read_ms")) in (int, float) and 0 <= sample["read_ms"] <= 150
            and s.get("grounded") is True and s.get("falling") is False and c.get("context") == "world"
            and c.get("can_move") is True and c.get("can_look") is True and c.get("local_pawn") is True
            and c.get("player_controlled") is True and c.get("paused") is False and c.get("cursor_visible") is False)


def in_zone(pos, zone):
    return (dist(pos[:2], zone["feet_cm"][:2]) <= zone["radius_xy_cm"]
            and abs(pos[2] - zone["feet_cm"][2]) <= zone["tolerance_z_cm"])


def first_leg(route, planner, *, profiles=None):
    """Split at a trigger. The off-mesh action can never become a walk chord."""
    segments = route["segments"]
    first = segments[0]
    action = segments[1] if len(segments) > 1 else None
    end = first["end"]
    if action:
        revision = REVISIONS.get(action["kind"])
        if (not revision or len(segments) < 3 or segments[2]["kind"] != "walk"
                or not planner.info.get(revision) or action.get(revision) != planner.info[revision]
                or route.get(revision) != planner.info[revision] or action.get("trigger") != end
                or end.get("arrival") != "trigger" or end["surface"] != action["from_surface"]
                or action["end"]["surface"] != action["to_surface"] or not _xyz(action.get("aim_xyz_cm"))
                or end.get("aim_xyz_cm") != action["aim_xyz_cm"] or action.get("recheck_before_use") is not True):
            raise ValueError("Incomplete or stale movement device segment")
    # A second Detour projection of a stance can round just Z by a few
    # hundredths of a millimetre, leaving two identical XY coordinates.
    if (first["length_cm"] <= .5 and first.get("corridor") == [end["surface"]]
            and first.get("corners_cm") and all(dist(p, end["feet_cm"]) <= .5 for p in first["corners_cm"])):
        first = dict(first, corners_cm=[end["feet_cm"]])
    walk = dict(route, segments=[first], target=first["end"])
    fields = dict(map_version=planner.info["map_version"], mesh_revision=planner.info["mesh_revision"],
                  planner=None)
    path = (GroundPath.from_trigger_walk(walk, **fields) if action
            else GroundPath.from_navigation(walk, allow_grade=True, **fields))
    if first["length_cm"] > .5:
        path = replace(path, heights_cm=sample_heights(planner, walk, path.points_cm, profiles=profiles))
    if action and action["kind"] == "SMRapidAscent" and path.heights_cm:
        path = _stand_back(path, action)
    return path, action


def _stand_back(path, action, *, radius_cm=120.):
    """Clip the existing approach at the device's perimeter, even on a short last chord."""
    center = action["aim_xyz_cm"][:2]
    # The 120 cm stand leaves room for the two PC capsules (42 + 50 cm)
    # and a short final glide. The live shape and selection remain required
    # for their own checks. Smaller search disks still bound the stance.
    radius = min(radius_cm, action["trigger_radius_cm"]-2.)
    if radius <= 0. or dist(path.points_cm[-1][:2], center) >= radius:
        return path
    for i in range(len(path.points_cm)-2, -1, -1):
        a, b = path.points_cm[i:i+2]
        separation = dist(a[:2], center)
        # A planned side approach can already end at this exact radius.
        if abs(separation-radius) <= .5 and at_trigger(a, action):
            return replace(path, points_cm=path.points_cm[:i+1], heights_cm=path.heights_cm[:i])
        if separation <= radius:
            continue
        leg = Leg.between(a, b, path.heights_cm[i])
        x, y = b[0]-center[0], b[1]-center[1]
        dx, dy = leg.axis
        inset = x*dx + y*dy + max(0., radius**2-(x*dy-y*dx)**2)**.5
        span = leg.length-inset
        end = (b[0]-inset*dx, b[1]-inset*dy, leg.height_at(inset))
        if not at_trigger(end, action):
            return path
        if span <= .5:
            return replace(path, points_cm=path.points_cm[:i+1], heights_cm=path.heights_cm[:i])
        # Preserve the sampling density of a chord refined for rough ground.
        n = max(1, ceil(span*(len(leg.heights_cm)-1)/leg.length))
        heights = (a[2], *(leg.height_at(leg.length-span*k/n) for k in range(1, n)), end[2])
        return replace(path, points_cm=(*path.points_cm[:i+1], end), heights_cm=(*path.heights_cm[:i], heights))
    # Already inside the stance. Aim from here, never request a stride into
    # the trigger centre. Real interaction evidence is still mandatory.
    if at_trigger(path.points_cm[0], action):
        return replace(path, points_cm=path.points_cm[:1], heights_cm=())
    return path


def descent_coordinates(pos, action):
    """Local coordinates in the trigger box. Positive forward leads off the upper floor."""
    x, y, z = action["trigger_center_cm"]
    fx, fy = action["forward_xy"]
    dx, dy = pos[0]-x, pos[1]-y
    return dx*fx+dy*fy, dy*fx-dx*fy, pos[2]-z


def at_trigger(pos, action):
    if action["kind"] == "SMRapidDescent":
        along, side, dz = descent_coordinates(pos, action)
        ex, ey, ez = action["trigger_extent_cm"]
        return (-ex <= along <= 0 and abs(side) <= ey and abs(dz + ez) <= 45
                and abs(pos[2]-action["trigger"]["feet_cm"][2]) <= 45)
    if action["kind"] == "SMRapidAscent":
        return (dist(pos[:2], action["aim_xyz_cm"][:2]) < action["trigger_radius_cm"]
                and abs(pos[2]-action["trigger"]["feet_cm"][2]) <= 45)
    return in_zone(pos, action["trigger"])


def approach_reached(pos, action, path):
    """A trigger is a search area. Without a prompt, reach the planned near-side stance."""
    if not at_trigger(pos, action):
        return False
    if action["kind"] != "SMRapidAscent" or path is None:
        return True
    return dist(pos[:2], path.points_cm[-1][:2]) <= path.radius_cm


def selection(state, action, index=None):
    """Require the planned object, never just a visible F prompt or a nearby hook."""
    if not controlled(state, require_stop=False):
        return None
    kind = action["kind"]
    if kind in ("SMHook", "SMFP"):
        # A hook can already be selectable on approach to the planned stance.
        trigger = action["trigger"]
        if abs(feet(state)[2] - trigger["feet_cm"][2]) > trigger["tolerance_z_cm"]:
            return None
    elif not at_trigger(feet(state), action):
        return None
    obs = state.get("interaction") or {}
    ev = obs.get("evidence") or {}
    point = obs.get("point_id")
    if (obs.get("selection") != "selected" or obs.get("usable") is not True or not point
            or ev.get("hidden") is not False or ev.get("blocked") is not False
            or ev.get("instance") is not None or ev.get("count") != 1 or ev.get("unique") != point
            or ev.get("state") != 2 or ev.get("listed") is not True or ev.get("has") is not True):
        return None
    if kind in RAPIDS:
        down = kind == "SMRapidDescent"
        marker = [ev.get(k) for k in "xyz"]
        if (obs.get("kind") != ("rapid_descent" if down else "rapid_ascent") or obs.get("source") != "special_event"
                or obs.get("id_type") != "interaction_instance" or not obs.get("runtime_id")
                or obs["runtime_id"] != obs.get("selected_id") or ev.get("runtime") != obs["runtime_id"]
                or obs.get("setup_id") != action["setup_id"] or ev.get("setup") != action["setup_id"]
                or ev.get("template") != action["template_id"] or ev.get("down_event") is not down
                or ev.get("descent") is not down or ev.get("ascent") is not (not down)
                or ev.get("up_event") is not (not down)
                or ev.get("created") is not True or ev.get("matches") != 1
                or not _xyz(marker)
                or dist(marker[:2], action["aim_xyz_cm"][:2]) > (1 if down else ASCENT_MARKER_TOLERANCE_CM)
                or (down and abs(marker[2]-action["aim_xyz_cm"][2]) > 2)):
            return None
    else:
        if (index is None or obs.get("kind") != {"SMHook": "hook", "SMFP": "spline_hook"}.get(kind)
                or obs.get("source") != "valid_prompt" or obs.get("selected_id") != point):
            return None
        match = index.match(state)
        if not match or match["device"] != action["device"]:
            return None
        if kind == "SMHook":
            fixed = match.get("fixed") or {}
            hook_type = fixed.get("hook_type")
            if (hook_type not in (2, 3) or action.get("hook_type") != hook_type
                    or action.get("link_id") != f'SMHook|{match["device"]}|type{hook_type}'
                    or match.get("setup_id") != action.get("setup_id")):
                return None
            if hook_type == 2 and (
                    fixed.get("status") != "projected" or action.get("offset_cm") != 0
                    or fixed.get("expected_surface") != action.get("to_surface")
                    or any(not _xyz(action.get(k)) or not _xyz(fixed.get(k))
                           or dist(action[k], fixed[k]) > .01
                           for k in ("aim_xyz_cm", "configured_target_cm", "expected_feet_cm"))):
                return None
        elif kind == "SMFP":
            track = match.get("track") or {}
            side = {"A_to_B": "from_a_cm", "B_to_A": "from_b_cm"}.get(action.get("direction"))
            along = track.get(side)
            # The prompt moves along the cable with the camera. The actual
            # endpoint (distance zero) is valid too. Never use a mid-line hit.
            if (along is None or not _xyz(track.get("attach_cm"))
                    or not 0 <= along <= min(250, .2*track["length_cm"])+2):
                return None
        else:
            return None
    return (state["sample"]["generation"], state["sample"]["epoch"], action["link_id"],
            obs["selected_id"], point)


def forecast(state, action, planner, index=None):
    """Resolve the planned exit again before submission, outside the control loop."""
    if selection(state, action, index) is None:
        return None
    info = planner.info
    if action["kind"] in RAPIDS:
        prediction = predict_landing(state, planner.connections(action["from_surface"]))
    else:
        if any(index.meta[k] != info[k] for k in ("map_id", "map_version", "mesh_revision")):
            return None
        if action["kind"] == "SMHook":
            prediction = predict_fixed_landing(state, index, planner=planner)
            if (not prediction or prediction.get("fixed_hook_revision") != action.get("fixed_hook_revision")
                    or prediction.get("hook_type") != action.get("hook_type")):
                return None
        else:
            prediction = dict(link_id=action["link_id"], expected_surface=action["to_surface"],
                              expected_feet_cm=action["end"]["feet_cm"], prediction_only=True,
                              **{k:info[k] for k in ("map_id", "map_version", "mesh_revision")})
    if (not prediction or prediction.get("link_id") != action["link_id"]
            or prediction["expected_surface"] != action["to_surface"]
            or any(prediction[k] != info[k] for k in ("map_id", "map_version", "mesh_revision"))
            or not in_zone(prediction["expected_feet_cm"], action["end"])):
        return None
    # First verify the planned exit against the current catalogue. A real
    # lateral entry can legitimately shift the stop along that same face.
    if action["kind"] == "SMRapidDescent":
        prediction = descent_forecast(feet(state), action, prediction, planner)
        if not prediction:
            return None
    return dict(prediction, device=action["device"], setup_id=action["setup_id"], origin_cm=feet(state),
                aim_xyz_cm=action["aim_xyz_cm"], point_id=state["interaction"]["point_id"])


def descent_forecast(origin, action, prediction, planner):
    """Test the recorded forward carry and lateral entry on this device only."""
    observation = action.get("observation") or {}
    if observation.get("forward_offset_cm") is None:
        return prediction
    lateral = descent_coordinates(origin, action)[1]
    fx, fy = action["forward_xy"]
    shift = observation["forward_offset_cm"]
    target = prediction["configured_target_cm"]
    point = [target[0]+fx*shift-fy*lateral, target[1]+fy*shift+fx*lateral,
             prediction["expected_feet_cm"][2]]
    hit = planner.locate(point, snap_xy_cm=.1, snap_z_cm=20)
    if (hit.get("status") != "ok" or hit["surface"] != prediction["expected_surface"]
            or hit["mesh_revision"] != prediction["mesh_revision"]
            or not _xyz(hit.get("feet_cm")) or dist(hit["feet_cm"][:2], point[:2]) > .1
            or abs(hit["feet_cm"][2]-point[2]) > action["end"]["tolerance_z_cm"]):
        return None
    return dict(prediction, expected_feet_cm=hit["feet_cm"], forward_offset_cm=shift,
                lateral_cm=lateral, estimate="same_device_entry_offset",
                projection_offset_cm=round(dist(target, hit["feet_cm"]), 3))
