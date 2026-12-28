"""Track one loaded overworld actor on the V9 mesh. No pin travel or target switching."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from math import atan2, cos, dist, sin
from threading import Event
from time import monotonic, sleep

from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import background_movement, bridge_io, hunt_alert, hunt_status
from .device_navigation import feet
from .device_travel import DeviceTravel
from .public_navigation import PublicGroundSession
from .public_walk import public_drive


@dataclass(frozen=True)
class Target:
    cluster: int
    actor: int
    monster: int


def acquire(frame, cluster, monster=None):
    """Bind once. An actor ID only has meaning inside the current scene."""
    row = next(r for r in frame["clusters"] if r["cluster"] == cluster)
    if row["state"] != "现场有怪":
        return None
    choices = [a for a in frame["actors"] if a["id"] in row["matched"]
               and (monster is None or a["monster"] == monster)]
    if not choices:
        return None
    a = min(choices, key=lambda a: (dist(frame["player_cm"], a["xyz_cm"]), a["id"]))
    return Target(cluster, a["id"], a["monster"])


def locate(frame, target):
    row = next(r for r in frame["clusters"] if r["cluster"] == target.cluster)
    if row["state"] == "冷却中":
        return "cooldown", None
    if row["state"] != "现场有怪" or target.actor not in row["matched"]:
        return "lost", None
    for a in frame["actors"]:
        if (a["id"] == target.actor and a["monster"] == target.monster
                and a["candidates"] == [target.cluster]):
            return "visible", tuple(a["xyz_cm"])
    return "lost", None


def close(player, actor):
    return abs(player[2] - actor[2]) <= 120 and dist(player[:2], actor[:2]) <= 225


def decision(frame, target, anchor):
    status, pos = locate(frame, target)
    if pos is None:
        return status
    player = frame["player_cm"]
    facing = hunt_alert.facing(frame, target)
    in_position = hunt_alert.ready(facing, player) if facing else close(player, pos)
    if in_position:
        return "hold"
    # Use cumulative displacement since planning, not the previous observation.
    # A distant patrol can keep walking without interrupting a common approach.
    gap = dist(player, pos)
    limit = 140 if gap < 1000 else 350 if gap < 3000 else 900
    # A walking patrol can travel 140 cm during V9 planning and warmup.
    # Finish a useful approach instead of repeatedly stopping before the
    # first stride. The next scan still checks identity, height and combat.
    drift = dist(pos[:2], anchor[:2])
    if (abs(pos[2] - anchor[2]) <= 120 and drift < 400
            and gap > drift + 175 and gap < 3000):
        return "follow"
    if abs(pos[2] - anchor[2]) > 160 or drift >= limit:
        return "replan"
    return "follow"


def approach(nav, origin, actor, check, *, flank=False):
    """Project several same-floor stances. An actor's centre isn't a walk target."""
    floor = actor[2] - 96
    angle = atan2(origin[1] - actor[1], origin[0] - actor[0])
    seen = set()
    offsets = (1.55, 1.2, 1.8, -1.55, -1.2) if flank else (0, .55, -.55, 1.2, -1.2, 1.9, -1.9, 3.14159)
    for radius in ((195, 165) if flank else (140, 195, 95)):
        for offset in offsets:
            check()
            x = actor[0] + radius * cos(angle + offset)
            y = actor[1] + radius * sin(angle + offset)
            hit = nav.locate((x, y, floor))
            if hit["status"] != "ok":
                continue
            pos = tuple(hit["feet_cm"])
            if (pos in seen or abs(pos[2] - floor) > 85 or dist(pos[:2], (x, y)) > 35
                    or not 85 <= dist(pos[:2], actor[:2]) <= 210):
                continue
            seen.add(pos)
            route = nav.preview(origin, pos, capabilities=[], route_style="short")
            if (route["status"] == "ok" and not route.get("links")
                    and (not flank or route.get("estimated_seconds", 99) <= 7)):
                return pos
            if len(seen) >= 6:
                return None
    return None


class _Stopped(Exception):
    """Only raised after a confirmed stationary, released walk."""


class _Leg(DeviceTravel):
    flank = False
    facing_goal = None
    trend = None

    def observe_target(self, frame):
        action = decision(frame, self.target_actor, self.anchor)
        if action not in ("lost", "cooldown") and self.trend and self.trend.update(frame, monotonic()):
            return "hold"
        if self.facing_goal is not None and action in ("hold", "follow"):
            actor = hunt_alert.facing(frame, self.target_actor)
            if actor is None:
                return "lost"
            if (action == "follow" and dist(frame["player_cm"], actor["xyz_cm"]) < 700
                    and dist(actor["xyz_cm"], self.anchor) < 75
                    and not hunt_alert.valid_goal(actor, self.facing_goal)):
                return "replan"
        if self.flank and action == "hold":
            _, pos = locate(frame, self.target_actor)
            return "follow" if dist(pos, self.anchor) < 100 else "replan"
        return action

    def drive(self, policy, **options):
        # Only read on the worker. Input, planner and traffic stay on their
        # existing owners. At most one request can be outstanding.
        pending = None
        last = started = None
        reason = None
        period = .2
        settled = Event()

        def brake_samples():
            # Keep the same reader during the controller's stationary check.
            # No more policy callbacks occur after it returns None.
            while not settled.wait(.035):
                frame = self.scan()
                if frame is None:
                    return True
                if self.trend:
                    self.trend.update(frame, monotonic())
            return False

        def follow(state, ms):
            nonlocal pending, last, started, reason, period
            self.check(state)
            now = monotonic()
            if pending is not None and pending.done():
                frame = pending.result()
                pending = None
                last = started
                if now - started > .45:
                    reason = "stale"
                elif frame is None:
                    reason = "combat_signal"
                else:
                    reason = self.observe_target(frame)
                    if dist(frame["player_cm"], self.anchor) <= 1400:
                        period = .04
                if reason != "follow":
                    if reason == "hold" and self.facing_goal is not None:
                        pending = pool.submit(brake_samples)
                    return None
                reason = None
            if last is not None and now - last > .65:
                reason = "stale"
                return None
            if pending is None and (started is None or now - started >= period):
                if last is None:
                    last = now
                started = now
                pending = pool.submit(self.scan)
            return policy(state, ms)

        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="hunt-read") as pool:
            try:
                result = super().drive(follow, **options)
            finally:
                settled.set()
            if pending is not None:
                final = pending.result()
                if final is True or final is None:
                    reason = "combat_signal"
        if reason:
            raise _Stopped(reason)
        return result


def neighborhood(atlas, cluster):
    """Keep every possible competing match, including identical nearby patrols."""
    ref = atlas[cluster]
    return {k: v for k, v in atlas.items()
            if v["world"] == ref["world"]
            and dist(v["xyz_cm"], ref["xyz_cm"]) <= 2 * hunt_status.MATCH_RADIUS_CM}


def _reader(pid, atlas, generation):
    data = hunt_status.query(atlas)

    def scan():
        reply = bridge_io.exchange(pid, data, operation="hunt_track", kind="hunt",
                                   mutating=False, timeout_ms=450)
        if (reply.get("ok") is not True or reply.get("pid", pid) != pid
                or generation is not None and reply.get("generation", generation) != generation):
            raise TargetRuntimeError("hunt_read", "怪物状态读取失败。")
        if reply.get("result") == "combat":
            return None
        try:
            return hunt_status.decode(reply.get("result"), atlas)
        except (ValueError, TypeError, IndexError) as exc:
            raise TargetRuntimeError("hunt_read", "大世界怪物快照无效，已停止追踪。") from exc

    return scan


def _watch_encounter(host, check, deadline):
    """A patrol can trigger combat after the last stationary walk has ended."""
    until = min(deadline, monotonic() + 6)
    while monotonic() < until:
        check()
        _, (scene,) = host.read("scene.get")
        if scene["map"] != "SP_OW_Main" or scene["paused"] is not False:
            raise TargetRuntimeError("hunt_world", "等待进战期间场景已改变或暂停。")
        if scene["in_combat"] is True:
            return True
        sleep(min(.1, max(0., until - monotonic())))
    return False


def _pursue(owner, nav, scan, cluster, monster, deadline, on_event):
    host, guard = owner.host, owner.guard
    epoch = host.epoch
    target = None
    legs = 0
    wait_until = None
    arrived = False
    stopped_for_patrol = False
    flanks = 0
    trend = hunt_alert.AlertTrend(cluster, on_event)

    def check():
        guard.check_manual_keys()
        if host.epoch != epoch or monotonic() >= deadline:
            raise TargetRuntimeError("hunt_expired", "追踪超时或场景已改变。")

    def finish(reason):
        return dict(reason=reason, cluster=cluster, legs=legs,
                    actor=target.actor if target else None, monster=target.monster if target else None)

    while True:
        check()
        frame = scan()
        if frame is None:
            return finish("combat")
        if target is None:
            target = acquire(frame, cluster, monster)
            if target is None:
                row = next(r for r in frame["clusters"] if r["cluster"] == cluster)
                return finish("cooldown" if row["cd"] else "unconfirmed")
        status, anchor = locate(frame, target)
        if anchor is None:
            return finish(status)
        player = frame["player_cm"]
        charging = trend.update(frame, monotonic())
        if charging:
            # Let the reacting group finish turning or chasing. The host
            # must still confirm combat before an attack can be issued.
            sleep(.035)
            continue
        # Only widen the hold radius after a completed walk. Do not end a
        # moving pursuit early or wait on the other side of a floor.
        nearby = abs(player[2] - anchor[2]) <= 120 and dist(player[:2], anchor[:2]) <= 350
        # A patrol can enter combat after our last confirmed braking stop,
        # even if it was moving away and we didn't reach the planned point.
        late_patrol = (stopped_for_patrol and abs(player[2] - anchor[2]) <= 120
                       and dist(player[:2], anchor[:2]) <= 1200)
        if legs >= 6 and ((arrived and nearby) or late_patrol):
            if on_event:
                on_event(dict(stage="hunt_wait", cluster=cluster, actor=target.actor, reason="replan_limit"))
            return finish("combat" if _watch_encounter(host, check, deadline) else "replan_limit")
        flank = False
        actor = hunt_alert.facing(frame, target)
        should_wait = (hunt_alert.ready(actor, player) if actor
                       else close(player, anchor) or (arrived and nearby))
        if should_wait:
            now = monotonic()
            if wait_until is None:
                wait_until = now + 8
            reposition = trend.should_reposition(now)
            if now < wait_until and not reposition:
                sleep(.035 if actor is not None else .1)
                continue
            if flanks >= 3:
                return finish("no_encounter")
            if on_event and reposition:
                on_event(dict(stage="hunt_reposition", cluster=cluster, actor=target.actor,
                              reason="alert_declined"))
            # Stationary patrols may not notice an approach from behind.
            # Try a short grounded arc, without ever switching actors.
            flanks += 1
            flank = True
        wait_until = None
        trend.clear_decline()
        if legs >= 6:
            return finish("replan_limit")
        legs += 1
        arrived = False
        stopped_for_patrol = False
        trip = _Leg(owner, nav, check=check, check_keys=check, local_avoidance=True,
                    max_transfers=0, record=False, on_event=on_event,
                    timeout_ms=max(1, int((deadline - monotonic()) * 1000)))
        trip.target_actor, trip.anchor, trip.scan = target, anchor, scan
        trip.trend = trend
        trip.flank = flank
        try:
            state = trip.stand()
            if state["sample"]["generation"] != epoch:
                raise TargetRuntimeError("hunt_scene", "追踪场景已改变。")
            if actor:
                goal = hunt_alert.plan(nav, feet(state), actor, check, retry=flanks if flank else 0,
                                       others=frame["actors"])
                trip.facing_goal = goal
            else:
                goal = approach(nav, feet(state), anchor, check, flank=flank)
            if goal is None:
                return finish("unreachable")
            fresh = scan()
            if fresh is None:
                return finish("combat")
            action = trip.observe_target(fresh) if flank or actor else decision(fresh, target, anchor)
            if action in ("lost", "cooldown"):
                return finish(action)
            if action != "follow":
                continue
            if on_event:
                on_event(dict(stage="hunt_goal", cluster=cluster, actor=target.actor,
                              anchor_cm=anchor, goal_cm=goal, leg=legs, flank=flank,
                              yaw_deg=actor["yaw_deg"] if actor else None,
                              alert_value=actor.get("alert_value") if actor else None))
            trip.run(goal)
            arrived = True
        except _Stopped as stop:
            reason = stop.args[0]
            stopped_for_patrol = reason in ("hold", "replan")
            if on_event:
                on_event(dict(stage="hunt_stop", reason=reason, cluster=cluster, actor=target.actor))
            if reason == "combat_signal":
                return finish("combat")
            if reason in ("lost", "cooldown", "stale"):
                return finish(reason)
        except TargetRuntimeError as exc:
            if exc.code != "navigation_combat" or (exc.detail or {}).get("input_released") is False:
                raise
            return finish("combat")


def _confirm_combat(host, check, on_event=None):
    """The world transition flag can precede the host's actual combat state."""
    start = monotonic()
    epoch = host.epoch
    while True:
        check()
        _, (scene, bindings) = host.read("scene.get", "input.bindings")
        control = bindings["control"]
        if (host.epoch != epoch or scene["map"] != "SP_OW_Main" or scene["paused"] is not False
                or control["active"] is not False or control["held_actions"] != []
                or control.get("owned") is not False):
            raise TargetRuntimeError("hunt_handoff", "场景已变化或导航输入未释放。")
        elapsed = monotonic() - start
        if elapsed >= 4 or type(scene.get("in_combat")) is not bool:
            raise TargetRuntimeError("hunt_handoff", "未能在过渡期内确认战斗状态。")
        if scene["in_combat"]:
            if on_event:
                on_event(dict(stage="hunt_combat_confirmed", wait_ms=round(elapsed * 1000, 1)))
            return
        sleep(.04)


def track_cluster(session, nav, cluster, *, host_pid, monster=None, timeout_s=90, on_event=None,
                  fight=False, combat_log=None):
    """Approach an already loaded group. Optional combat handles one encounter only."""
    atlas = hunt_status.catalog()
    if (cluster not in atlas or atlas[cluster]["world"] != 100
            or monster is not None and monster not in atlas[cluster]["roster"]
            or type(fight) is not bool or not 1 <= timeout_s <= 300
            or combat_log is not None and not callable(combat_log)):
        raise ValueError("需要主世界怪组及有效追踪参数。")
    with session.target.operation(), background_movement.stop_channel(session.target) as stop:
        with public_drive(session, stop, host_pid, 20) as guard:
            owner = PublicGroundSession(session, guard)
            host = owner.host
            guard.check_manual_keys()
            _, (scene,) = host.read("scene.get")
            if scene["map"] != "SP_OW_Main" or scene["in_combat"] or scene["paused"]:
                raise TargetRuntimeError("hunt_world", "需要处于自由行动的大世界。")
            scan = _reader(host.game_pid, neighborhood(atlas, cluster), host.info.get("bridge_generation"))
            report = _pursue(owner, nav, scan, cluster, monster, monotonic() + timeout_s, on_event)
            if report["reason"] == "combat":
                _confirm_combat(host, guard.check_manual_keys, on_event)
                if fight and report["actor"] is not None:
                    from .combat import run_combat
                    report["combat"] = run_combat(session.target, host=host, expected_epoch=host.epoch,
                                                  check=guard.check_manual_keys, log=combat_log)
                    if report["combat"].get("released") is not True:
                        raise TargetRuntimeError("hunt_release", "战斗输入释放未确认。")
            return report
