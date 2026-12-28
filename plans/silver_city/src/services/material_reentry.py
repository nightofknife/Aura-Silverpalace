"""One bounded, public-host step after a confirmed walk-up pickup at a mesh edge."""
from math import atan2, cos, dist, hypot, radians, sin
from time import monotonic, sleep

from ....aura_base.src.platform.contracts import TargetRuntimeError
from .interaction_landing import _xyz
from .material_preview import plan_options


def _level(column, region, z):
    # Several adjacent polygons can describe the same floor.
    floors = column.get("candidates") or []
    return (column.get("status") == "ok" and bool(floors)
            and all(p.get("region") == region and _xyz(p.get("feet_cm"))
                    and abs(p["feet_cm"][2] - z) <= 5 for p in floors))


def _heading(nav, origin, toward, check):
    """Use projections for a disposable prediction only. Neither is a measured stance."""
    if (not _xyz(origin) or not _xyz(toward) or not 200 <= dist(origin[:2], toward[:2]) <= 5000
            or not -40 <= toward[2] - origin[2] <= 230 or nav.info.get("map_id") != "SP_OW_Main"
            or nav.locate(origin).get("status") != "outside_coverage"):
        return None
    agent = nav.info.get("agent") or {}
    if type(agent.get("radius_m")) not in (float, int):
        return None
    radius = round(agent["radius_m"] * 100, 3)
    if not 0 < radius <= 42:
        return None
    near = nav.locate(origin, snap_xy_cm=radius, snap_z_cm=150)
    anchor, region = near.get("feet_cm"), near.get("region")
    if (near.get("status") != "ok" or region is None or near.get("surface") is None or not _xyz(anchor)
            or abs(anchor[2] - origin[2]) > 5
            or not 0 < dist(origin, anchor) <= radius
            or not _level(nav.surfaces(origin, snap_xy_cm=radius, snap_z_cm=150), region, origin[2])):
        return None
    # A pickup can be above the floor. Check the approach at the feet's level.
    end = nav.locate([*toward[:2], origin[2]], snap_xy_cm=175, snap_z_cm=40)
    goal = end.get("feet_cm")
    if (end.get("status") != "ok" or end.get("region") != region or not _xyz(goal)
            or dist(goal[:2], toward[:2]) > 175 or abs(goal[2] - origin[2]) > 40
            or not _level(nav.surfaces(goal, snap_z_cm=150), region, goal[2])):
        return None
    check()
    route = nav.plan(anchor, goal, **plan_options((), ()))
    check()
    legs, target = route.get("segments") or [], route.get("target") or {}
    revision = route.get("route_revision")
    if (route.get("status") != "ok" or route.get("mesh_revision") != nav.info["mesh_revision"]
            or type(revision) is not int or revision <= 0 or route.get("route_style") != "fastest"
            or (route.get("motion") or {}).get("predicted_arrival") is not True
            or len(legs) != 1 or legs[0].get("kind") != "walk" or legs[0].get("end") != target
            or target.get("arrival") != "settled" or target.get("require_grounded") is not True
            or any(hit.get("region") != region or not _xyz(hit.get("feet_cm"))
                   or dist(hit["feet_cm"], pos) > .5
                   for hit, pos in ((route.get("start") or {}, anchor), (target, goal)))):
        return None
    corners = legs[0].get("corners_cm") or []
    if not corners or not all(map(_xyz, corners)) or dist(corners[0], anchor) > .5:
        return None
    corner = next((p for p in corners if dist(p[:2], anchor[:2]) > 3), None)
    if not corner or dist(corner[:2], origin[:2]) < 60 or abs(corner[2] - origin[2]) > 5:
        return None
    heading = atan2(corner[1] - origin[1], corner[0] - origin[0])
    dx, dy = cos(heading), sin(heading)
    x, y, z = origin
    gap = dist(origin[:2], anchor[:2])
    if gap <= 0 or dist((x + dx*gap, y + dy*gap), anchor[:2]) > min(6, gap*.5):
        return None
    # Only the initial, already grounded capsule can overlap the uncovered rim.
    # Find a unique on-ray entry, then sweep through the braking margin.
    points = [anchor]
    for step in range(5, 181, 5):
        point = [x + dx*step, y + dy*step, z]
        if len(points) == 1:
            if step > radius:
                return None
            col = nav.surfaces(point, snap_z_cm=150)
            if col.get("status") == "outside_coverage":
                continue
            if (not _level(col, region, z) or len(col["candidates"]) != 1
                    or col["candidates"][0].get("surface") != near["surface"]):
                return None
            # A column just outside a border can still snap by a fraction
            # of a cm. Require a point strictly on the ray before sweeping.
            if dist(col["candidates"][0]["feet_cm"][:2], point[:2]) > .02:
                continue
        points.append(point)
    trace = nav.ground_trace(revision, points)
    heights = trace.get("heights_cm") or []
    if (trace.get("status") != "ok" or trace.get("route_revision") != revision
            or trace.get("mesh_revision") != nav.info["mesh_revision"]
            or trace.get("start_region") != region or trace.get("end_region") != region
            or len(heights) != len(points)
            or not all(type(h) in (float, int) and abs(h - z) <= 5 for h in heights)):
        return None
    return heading, radius


def _idle(host):
    status = host.request("session.status", {})
    return (status.get("control_active") is False and status.get("control_owned") is False
            and status.get("control_faulted") is False and status.get("held_actions") == [])


def _clear(host, origin, radius):
    info = host.info
    caps = info.get("continuous_move") or {}
    if (info.get("control_ready") is not True or info.get("write_ready") is not True
            or not {"control.start", "control.stop"} <= set(info.get("write_methods") or ())
            or not isinstance(caps, dict) or type(caps.get("version")) is not int or caps["version"] != 1
            or caps.get("mode") != "continuous_move" or caps.get("unchanged") != "renew_only"
            or caps.get("supported") is not True or caps.get("owns_sprint") is not False
            or caps.get("min_lease_ms") != 20 or caps.get("max_lease_ms") != 150 or not _idle(host)):
        return None
    items = [dict(method=name, args={}) for name in ("scene.get", "player.get", "camera.get", "input.bindings")]
    items.append(dict(method="collision.nearby", args=dict(radius_cm=250, max_dz_cm=200, limit=64)))
    sample, (world, player, camera, bindings, box) = host.request("data.batch", {"items": items})
    if sample.get("game_pid") != host.game_pid or sample.get("scene_epoch") != host.epoch:
        raise TargetRuntimeError("material_session", "短步前角色读数来自不同的游戏或场景。")
    game, owner = bindings.get("game_state") or {}, bindings.get("control") or {}
    age = sample.get("sample_age_ms")
    if (sample.get("map") != "SP_OW_Main" or world.get("map") != sample["map"]
            or type(age) not in (float, int) or not 0 <= age <= 100
            or world.get("in_combat") is not False or world.get("world_state") != 1 or world.get("paused") is not False
            or any(player.get(k) is not True for k in ("local_pawn", "player_controlled", "grounded"))
            or any(player.get(k) is not False for k in ("falling", "cursor_visible",
                                                         "move_input_ignored", "look_input_ignored"))
            or not _xyz(player.get("feet_cm")) or dist(player["feet_cm"], origin) > 2
            or not _xyz(player.get("velocity_cm_s")) or hypot(*player["velocity_cm_s"]) > 2
            or player.get("capsule_radius_cm") != radius or not _xyz(camera.get("rotation_deg"))
            or game.get("available") is not True or game.get("can_act") is not True
            or any(game.get(k) is not False for k in ("move_input_ignored", "in_execute_skill",
                                                       "ultimate_sequence", "running_skill_active"))
            or owner.get("can_acquire") is not True or owner.get("active") is not False
            or owner.get("owned") is not False or owner.get("held_actions") != []
            or box.get("scope") != "collision_box" or box.get("complete") is not True
            or box.get("scan_limited") is not False or box.get("rows") != []
            or any(type(box.get(k)) is not int or box[k] != 0 for k in ("failed", "omitted", "matched"))):
        return None
    return radians(camera["rotation_deg"][1])


def _step(host, angle, check):
    check()
    end = monotonic() + .08
    lease = host.request("control.start", dict(move_mode="continuous_move", right=.4*sin(angle),
                         forward=.4*cos(angle), pitch=0., yaw=0., lease_ms=150))
    cid = lease.get("control_id")
    if not isinstance(cid, str) or not cid:
        raise TargetRuntimeError("input_result_unknown", "未确认短步控制权，已停止且不重试。")
    try:
        if (lease.get("active") is not True or lease.get("move_mode") != "continuous_move"
                or lease.get("look_mode") != "axis" or type(lease.get("seq")) is not int or lease["seq"] != 1):
            raise TargetRuntimeError("input_result_unknown", "未确认短步输入，已停止且不重试。")
        while (remaining := end - monotonic()) > 0:
            check()
            sleep(min(.01, remaining))
    finally:
        stopped = host.request("control.stop", {"control_id": cid})
        if stopped.get("released") is not True or stopped.get("active") is not False or not _idle(host):
            raise TargetRuntimeError("input_result_unknown", "未确认短步释放，已停止且不重试。")


def recover(nav, movement, origin, toward, stand, check):
    """Try once before normal planning. After any input only fresh feet may be used."""
    check()
    epoch = movement.epoch
    if type(epoch) is not int or epoch <= 0:
        return origin
    prediction = _heading(nav, origin, toward, check)
    check()
    if prediction is None:
        return origin
    heading, radius = prediction
    with movement.ground_samples() as (sampler, generation):
        host = sampler.reader.host
        if (generation != epoch or host.epoch != epoch or movement.epoch != epoch
                or host.pid != movement.pid or host.game_pid != movement.guard.pid):
            raise TargetRuntimeError("material_session", "短步前游戏、宿主或场景已改变。")
        yaw = _clear(host, origin, radius)
        check()
        if yaw is None:
            return origin
        _step(host, heading - yaw, check)
    check()
    actual = stand()
    check()
    if not _xyz(actual) or movement.epoch != epoch:
        raise TargetRuntimeError("material_session", "短步后无法确认同一场景的实际脚底。")
    return actual
