"""Continuous collection of adjacent ground pickups with one released stop."""
from __future__ import annotations

from dataclasses import dataclass
from math import dist

from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import material_timing as timing
from .combat.public_attack import require_combat_actions
from .device_navigation import feet, first_leg
from .device_travel import DeviceTravel
from .interaction_landing import _xyz
from .material_grab import high_target
from .material_pass_path import (
    ProfiledPass, build_pass_path, join_profiled_walks, pass_validator, start_curve_clear,
)
from .navigation_interrupt import verify_handoff
from .public_navigation import PublicGroundSession
from .public_walk import public_drive

# Same close-contact threshold as the post-stop inventory check. Never a receipt.
CONTACT_CM = 110.
MAX_POINTS = 6
MAX_TAIL_CM = 4000.
# The live foot position and the mesh-projected start may differ slightly.
START_PROJECTION_TOLERANCE_CM = 6.


@dataclass(frozen=True)
class Pickup:
    point: object
    feet: tuple


def _close(point, pos, height):
    return (not high_target(point,pos[2],height)
            and dist((*pos[:2],pos[2]+height/2),point.xyz) <= CONTACT_CM)


def _forward(a,b,c):
    u,v = dist(a[:2],b[:2]),dist(b[:2],c[:2])
    if u < 40:
        return True
    # Do not turn around or cut a sharp corner at the material.
    return sum((b[k]-a[k])*(c[k]-b[k]) for k in (0,1)) >= .2*u*v


def select_pass(run, point, start, trip):
    """Choose only currently available, requested contacts on the same floor."""
    goal = trip.goal
    if (getattr(goal,"remote",True) is not False or not getattr(goal,"site",None)
            or trip.links or trip.pin is not None or run.retrying_stance
            or point.id in run.pass_attempted or dist(start,goal.feet)>MAX_TAIL_CM):
        return ()
    navigator = run.navigator
    height = navigator.height
    if not _close(point,goal.feet,height):
        return ()
    current = run.latest or run.first
    budget = {item:(max(0,amount-(current.bag[item]-run.first.bag[item])) if amount else MAX_POINTS)
              for item,amount in run.targets.items()}
    if not budget.get(point.item):
        return ()
    budget[point.item]-=1
    options = {}
    for p in run.points:
        if (p.id == point.id or not budget.get(p.item) or current.states.get(p.id)!="A"
                or p.id in run.pass_attempted or p.id in navigator.previous
                or dist(p.xyz,point.xyz)>MAX_TAIL_CM+2*CONTACT_CM):
            continue
        site = navigator.site_for(p)
        if site and site.item==p.item and site.xyz==tuple(p.xyz):
            options[p.id] = [Pickup(p,s.feet) for s in site.stands
                             if not s.remote and s.region==goal.region and _close(p,s.feet,height)]
    stops = [Pickup(point,goal.feet)]
    left = MAX_TAIL_CM
    while len(stops)<MAX_POINTS:
        previous = stops[-2].feet if len(stops)>1 else start
        here = stops[-1].feet
        choices = []
        for variants in options.values():
            for pick in variants:
                gap = dist(here[:2],pick.feet[:2])
                if (budget[pick.point.item] and 60<=gap<=min(2500,left)
                        and abs(here[2]-pick.feet[2])<=45 and _forward(previous,here,pick.feet)):
                    choices.append((gap,pick))
        if not choices:
            break
        gap,pick = min(choices,key=lambda pair:pair[0])
        stops.append(pick)
        budget[pick.point.item]-=1
        del options[pick.point.id]
        left -= gap
    return tuple(stops) if len(stops)>1 else ()


def _profiled(nav, origin, group, region, check, heading):
    """Plan the walk legs up front, with the same rolling walk as single pickups."""
    walks = []
    remaining = MAX_TAIL_CM
    entry = None
    start = origin
    for index, pick in enumerate(group):
        check()
        route = nav.plan(start, pick.feet, grounded=True, capabilities=[], route_style="fastest",
                         rolling_walk=True, max_transfers=0, **(heading if not index else {}))
        check()
        segments = route.get("segments") or ()
        if (route.get("status") != "ok" or route.get("route_style") != "fastest"
                or len(segments) != 1 or segments[0].get("kind") != "walk"
                or (route.get("motion") or {}).get("predicted_arrival") is not True):
            timing.mark("pass_profile_rejected", target_id=pick.point.id, reason=route.get("reason") or "route")
            return None
        if any(route.get(k) != nav.info.get(k) for k in ("map_id","map_version","mesh_revision")):
            raise TargetRuntimeError("navigation_state_lost","连续采集期间步行地图已变化。")
        revision = route.get("route_revision")
        if type(revision) is not int or not 0 < revision < 2**53 or (walks and revision <= walks[-1].revision):
            raise TargetRuntimeError("navigation_state_lost","连续采集步行路线版本异常。")
        source = route.get("start") or {}
        target = route.get("target") or {}
        if not index:
            entry = source.get("region")
        if (type(entry) is not int or (index and source.get("region") != region)
                or target.get("region") != region or segments[0].get("end") != target
                or not _xyz(source.get("requested_cm")) or tuple(source["requested_cm"]) != tuple(start)
                or not _xyz(target.get("requested_cm")) or tuple(target["requested_cm"]) != tuple(pick.feet)):
            timing.mark("pass_profile_rejected",target_id=pick.point.id,reason="endpoints")
            return None
        try:
            walk, _ = first_leg(route,nav)
        except ValueError as exc:
            raise TargetRuntimeError("navigation_state_lost","连续采集未取得当前路线的有效地面高度。") from exc
        if (not walk.heights_cm or dist(start,walk.points_cm[0]) > (.5 if index else START_PROJECTION_TOLERANCE_CM)
                or dist(pick.feet,walk.points_cm[-1]) > 1.):
            timing.mark("pass_profile_rejected",target_id=pick.point.id,reason="projection")
            return None
        length = sum(dist(a[:2],b[:2]) for a,b in zip(walk.points_cm,walk.points_cm[1:]))
        if index:
            remaining -= length
            if remaining < 0:
                timing.mark("pass_profile_rejected",target_id=pick.point.id,reason="tail_length")
                return None
        timing.mark("pass_profile_leg",target_id=pick.point.id,length_cm=round(length,1),
                    corners=len(walk.points_cm),samples=sum(len(h)-1 for h in walk.heights_cm)+1)
        walks.append(walk)
        start = walk.points_cm[-1]
    path = join_profiled_walks(nav, walks, region, entry, check)
    if not path or not start_curve_clear(nav,path,region,origin):
        timing.mark("pass_profile_rejected",reason="curve" if path else "ground")
        return None
    return route,path,group


def _prepare(nav, origin, group, region, check, *, heading=None):
    """Keep cheap clear chords, then try native height-profiled walks before stopping."""
    check()
    route = nav.plan(origin, group[0].feet, grounded=True, capabilities=[], route_style="short")
    if route.get("status")!="ok" or len(route.get("segments",()))!=1:
        return None
    segment = route["segments"][0]
    corners = segment.get("corners_cm") or ()
    if segment.get("kind")!="walk" or not corners or not all(map(_xyz,corners)):
        return None
    offset = dist(origin,corners[0])
    accepted = offset <= START_PROJECTION_TOLERANCE_CM
    timing.mark("pass_projection",offset_cm=offset,tolerance_cm=START_PROJECTION_TOLERANCE_CM,
                accepted=accepted)
    if not accepted or dist(group[0].feet,corners[-1])>1:
        return None
    incoming = [tuple(c) for i,c in enumerate(corners) if not i or dist(c,corners[i-1])>.5]
    if len(incoming)>1 and not _forward(incoming[-2],incoming[-1],group[1].feet):
        timing.mark("pass_direct_rejected",points=len(group),reason="turn")
        return None
    candidates = group
    # A failed early edge remains blocked when only later contacts are removed.
    blocked = []
    while len(candidates)>1:
        check()
        points = [*incoming,*(p.feet for p in candidates[1:])]
        path = build_pass_path(nav,route["route_revision"],points,region,on_blocked=blocked.append)
        if path and len(path.points_cm)>=len(candidates) and start_curve_clear(nav,path,region,origin):
            return route,path,candidates
        edge = blocked.pop() if blocked else None
        timing.mark("pass_direct_rejected",points=len(candidates),reason="curve" if path else "ground",
                    edge=edge)
        keep = len(candidates)-1 if edge is None else max(0,edge-len(incoming)+2)
        candidates = candidates[:keep]
    if getattr(nav,"route_style",None) == "fastest":
        timing.mark("pass_profile_start",ids=[p.point.id for p in group])
        return _profiled(nav,origin,group,region,check,heading or {})
    return None


def _retry_start(trip, movement, host, path, region, before, after):
    """The first camera lease expired. Require a fresh, idle handoff at the original start."""
    verify_handoff(before,after)
    pos = feet(after)
    if dist(feet(before),pos)>2 or dist(pos,path.points_cm[0])>START_PROJECTION_TOLERANCE_CM:
        return False
    cleared = ((after.get("interaction") or {}).get("evidence") or {}).get("input_idle")
    if cleared is not True:
        raise TargetRuntimeError("material_stop","连续采集起步后未确认输入空闲。")
    trip.check_keys()
    movement._scene(host.epoch)
    status = host.request("session.status",{},timeout=1.)
    if (status.get("control_active") is not False or status.get("control_owned") is not False
            or status.get("control_faulted") is not False or status.get("held_actions") != []):
        raise TargetRuntimeError("material_stop","连续采集起步后未确认控制已释放。")
    clear = start_curve_clear(trip.nav,path,region,pos)
    trip.check_keys()
    return clear


def walk_pass(movement, nav, group, region, on_event):
    """Never send a key at an intermediate point. Scan the bag only after release."""
    movement.guard.check_manual_keys()
    with public_drive(movement.session,movement.guard.stop,movement.pid,20) as owner:
        if owner.host.game_pid != movement.guard.pid or owner.host.pid != movement.pid:
            raise TargetRuntimeError("material_session","连续采集期间游戏或宿主已改变。")
        movement._scene(owner.host.epoch)
        require_combat_actions(owner.host,True)
        session = PublicGroundSession(movement.session,owner)
        trip = DeviceTravel(session,nav,check=owner.check,check_keys=owner.check_manual_keys,
                            fast_travel=False,local_avoidance=True,auto_combat=True,
                            max_transfers=0,record=False,timeout_ms=120000,on_event=on_event)
        start = trip.stand()
        trip.emit("start",state=start)
        heading = trip._heading(start) if trip.timed is True else None
        prepared = _prepare(nav,feet(start),group,region,trip.check_keys,heading=heading)
        if not prepared:
            timing.mark("pass_unavailable")
            return ()
        route,path,group = prepared
        ids = [p.point.id for p in group]
        timing.mark("travel_start")
        recorder = timing.current()
        if recorder:
            recorder.target(path.points_cm[-1],None)
        timing.mark("pass_plan",ids=ids,points=[p.feet for p in group],
                    method="profiled" if isinstance(path,ProfiledPass) else "direct")
        # Give the desktop a copy of the complete displayed polyline. Keep
        # the original active route untouched for interruption checks.
        segment = dict(route["segments"][0],corners_cm=path.points_cm)
        trip.emit("plan",route=dict(route,start={"feet_cm":path.points_cm[0]},segments=[segment]))
        fresh = trip.stand()
        if dist(feet(start),feet(fresh))>10 or fresh["world"].get("in_combat") is not False:
            raise TargetRuntimeError("navigation_origin_changed","连续采集规划期间角色位置或状态改变。")
        seen = set()
        stayed_at_start = True
        def observe(state):
            nonlocal stayed_at_start
            if stayed_at_start and (not _xyz(feet(state)) or dist(feet(state),feet(fresh))>2
                                    or (state.get("support") or {}).get("grounded") is not True):
                stayed_at_start = False
            center = state["pose"].get("character_xyz_cm")
            if not _xyz(center) or (state.get("support") or {}).get("grounded") is not True:
                return
            for pick in group:
                key=pick.point.id
                if key not in seen and dist(center,pick.point.xyz)<=CONTACT_CM:
                    seen.add(key)
                    timing.mark("pass_near",target_id=key,feet=feet(state),still=state.get("stationary"),
                                speed_cm_s=(state.get("velocity") or {}).get("xy_cm_s"),
                                distance_xy_cm=round(dist(center[:2],pick.point.xyz[:2]),2))
        for attempt in range(2):
            try:
                trip.walk(path,local_validator=pass_validator(nav,path,region),on_motion=observe)
            except TargetRuntimeError as exc:
                # Never replay a chain from an uncertain pose or after manual takeover.
                if (exc.detail or {}).get("input_released") is not True:
                    raise
                if exc.code in ("navigation_combat","drive_expired","navigation_traffic_displaced"):
                    after = trip.recover_walk(exc,route=route,previous=fresh)
                    if (attempt == 0 and exc.code == "drive_expired" and not seen and stayed_at_start
                            and exc.detail.get("stride_attempted") is False
                            and _retry_start(trip,movement,owner.host,path,region,fresh,after)):
                        timing.mark("pass_start_retry",code=exc.code)
                        fresh = after
                        continue
                elif exc.code in ("navigation_traffic_blocked","navigation_no_stride","movement_stalled"):
                    trip.stand(settle_push=True)
                else:
                    raise
                timing.mark("pass_interrupted",code=exc.code)
                break
            report = trip.walks[-1]
            if (report.get("released") is not True or report.get("stationary") is not True
                    or report.get("background") is not True or report.get("system_input") is not False
                    or report.get("handoff")):
                raise TargetRuntimeError("material_stop","连续采集没有确认停稳松键。")
            trip.stand()
            break
        trip.check_keys()
        movement._scene(owner.host.epoch)
        timing.mark("pass_released",ids=ids,near=sorted(seen))
        return group
