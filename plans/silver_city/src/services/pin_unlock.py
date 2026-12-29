"""Unlock ordinary pins by visiting them. Only fresh game observations count."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from math import dist
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep

import win32event

from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import background_camera, background_movement, bridge_io, pin_unlock_query as query, stair_landing
from .device_navigation import controlled, feet
from .drive_input import WindowDrive
from .fast_travel import atlas
from .forward_axis import ForwardAxis
from .interaction_landing import _xyz
from .motion_sampler import check_navigation_combat
from .navigation_planner import FastestPlanner
from .pin_unlock_route import at_stage, nearby, options

FIELD = Path("dist/silver_city/unlock-field")


def _fail(code, message, **detail):
    raise TargetRuntimeError("pin_" + code, message, detail)


def verify_catalog(text):
    """Never silently skip a new ordinary point or navigate to a stale icon."""
    expected = {p.id: p for p in atlas()}
    try:
        for row in text.split("|"):
            ident, block, x, y, z = row.split(",")
            pin = expected.pop(int(ident))
            pos = tuple(map(float, (x, y, z)))
            if int(block) != pin.block_id or not _xyz(pos) or dist(pos, pin.marker_cm) > 2:
                raise ValueError
        if expected:
            raise ValueError
    except (ValueError, KeyError):
        _fail("catalog", "主世界普通图钉目录或坐标与当前地图不符。")


def inventory(snapshot, blocked):
    groups = dict(unlocked=[], locked=[], unknown=[], unreachable=[])
    for pin in snapshot["points"]:
        ident = pin["id"]
        if pin["unlocked"] is True:
            groups["unlocked"].append(ident)
        elif pin["unlocked"] is False:
            groups["locked"].append(ident)
            if ident in blocked:
                groups["unreachable"].append(dict(point_id=ident, **blocked[ident]))
        else:
            groups["unknown"].append(ident)
    return groups


@contextmanager
def _watch_takeover(guard, directory):
    """Latch Esc and window interruptions even during a blocking planner call."""
    done = Event()
    stop_file = Path(directory) / "STOP"

    def watch():
        try:
            while not done.wait(.04):
                guard.check()
                if stop_file.exists():
                    break
            else:
                return
        except Exception:
            # Never send a release to a newly bound target. The existing
            # drive owns cleanup and listens to the same window stop handle.
            pass
        win32event.SetEvent(guard.stop)

    thread = Thread(target=watch, name="SilverPinStop")
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()


class Journal:
    def __init__(self, path):
        self.root = Path(path)
        self.root.mkdir(parents=True, exist_ok=True)

    def save(self, name, data):
        path = self.root / name
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1, allow_nan=False), encoding="utf8")
        tmp.replace(path)

    def append(self, name, **data):
        row = dict(time=datetime.now(timezone.utc).isoformat(), **data)
        with (self.root / name).open("a", encoding="utf8") as log:
            print(json.dumps(row, ensure_ascii=False, allow_nan=False), file=log)


class PinRun:
    def __init__(self, session, nav, guard, journal, *, auto_combat=False):
        self.session, self.nav, self.guard, self.log = session, nav, guard, journal
        self.auto_combat = auto_combat
        self.pid = guard.pid
        self.generation = guard.service["generation"]
        self.pawn = self.target = self.position = self.snapshot = None
        self.blocked = {}
        self.confirmed = []
        self.unlocked = set()

    def check(self):
        # Keep window, Esc and cancellation checks live during observations and planning.
        # The input owner separately checks physical keys before starting a
        # drive, using a device or operating the map.
        self.guard.check()
        if (self.log.root / "STOP").exists():
            _fail("stopped", "检测到停止文件。")

    def read(self, data):
        self.check()
        r = bridge_io.exchange(self.pid, data, operation="pin_check", kind="pin",
                               timeout_ms=1300, mutating=False)
        if (r.get("ok") is not True or not isinstance(r.get("result"), str) or r.get("pid", self.pid) != self.pid
                or r.get("generation", self.generation) != self.generation):
            _fail("read", "图钉或角色状态读取失败。")
        return r["result"]

    def player(self):
        pawn = self.read(query.PLAYER)
        if pawn == "combat":
            raise TargetRuntimeError("navigation_combat", "遇敌，已停止移动。", {"feet_cm": self.position})
        if (not pawn.isascii() or not pawn.isdecimal() or int(pawn) <= 0
                or self.pawn is not None and self.pawn != pawn):
            _fail("player", "无法确认主世界内的原角色仍可操作。")
        self.pawn = pawn
        if background_camera._status(self.pid)["generation"] != self.generation:
            _fail("session", "桥接会话发生变化。")

    def stand(self):
        self.player()
        sampler = self.session.motion_sampler(interaction=True, timeout_ms=500)
        stable = 0
        for state in sampler.stream(hz=16, duration_ms=2500):
            self.check()
            check_navigation_combat(state, "pin")
            sample = state["sample"]
            if sample.get("error") or sample.get("generation") != self.generation:
                _fail("session", "角色观测或会话失效。")
            stable = stable + 1 if controlled(state) and state["world"].get("in_combat") is False else 0
            if stable >= 2:
                self.position = feet(state)
                return state
        _fail("control", "未确认角色在主世界接地停稳。")

    def scan(self):
        state = self.stand()
        verify_catalog(self.read(query.CATALOG))
        snap = self.session.fast_travel_points(self.nav)
        if snap["generation"] != self.generation or not snap["ready"] or snap["map_id"] != "SP_OW_Main":
            _fail("world", "主世界界面不可用或场景已改变。")
        if [p["id"] for p in snap["points"]] != [p.id for p in atlas()]:
            _fail("catalog", "本次查询没有返回完整的主世界图钉目录。")
        if any(p["id"] in self.unlocked and p["unlocked"] is False for p in snap["points"]):
            _fail("changed", "已开启的图钉重新显示为未解锁，已停止。")
        self.unlocked.update(p["id"] for p in snap["points"] if p["unlocked"] is True)
        self.snapshot = snap
        heading = {k: state["pose"].get(k) for k in ("yaw", "pitch", "character_yaw")}
        data = dict(map_id=snap["map_id"], points=snap["points"], ready=True, controlled=True,
                    feet_cm=self.position, heading=heading, mesh_revision=self.nav.info["mesh_revision"])
        self.log.save("latest.json", data)
        if not (self.log.root / "snapshot.json").exists():
            self.log.save("snapshot.json", data)
        return state

    def event(self, event):
        self.check()
        stage = event["stage"]
        if stage in ("start", "teleport_start", "teleport_landed", "plan"):
            self.player()
        if stage == "start":
            state = event["state"]
            if not controlled(state) or dist(feet(state), self.position) > 10:
                _fail("moved", "出发前角色位置已改变。")
            event = dict(stage=stage, feet_cm=feet(state), yaw=state["pose"]["yaw"],
                         pitch=state["pose"]["pitch"], character_yaw=state["pose"]["character_yaw"])
        if stage in ("walking", "local_route") and _xyz(event.get("feet_cm")):
            self.position = event["feet_cm"]
        if stage == "walk_end":
            report = event["report"]
            event = dict(stage=stage, **{k: report.get(k) for k in
                         ("released", "stationary", "recording", "path_xy_cm", "after", "local_traffic")})
        self.log.append("navigation.jsonl", point_id=self.target["point_id"], event=event)

    def select(self, excluded=()):
        self.scan()
        choices, blocked = options(self.nav, self.snapshot, self.position, self.check, excluded)
        self.blocked = blocked
        self.blocked.update(excluded)
        self.target = choices[0] if choices else None
        self.log.save("current.json", dict(target=self.target, feet_cm=self.position, candidates=choices,
                                           **inventory(self.snapshot, self.blocked)))
        return self.target

    def _release_forward(self):
        # A stalled game tick can outlive the drive's last stop request.
        # Releasing the two actions owned by this drive is idempotent. Never
        # rebind or replay any nonzero value, even if the reply was lost.
        for _ in range(3):
            try:
                self.guard.bound()
                if background_camera._status(self.pid)["generation"] != self.generation:
                    return False
                axis = ForwardAxis(self.pid)
                axis.active = axis.sprinting = True
                axis.set(0.)
                return True
            except TargetRuntimeError:
                sleep(.06)
        return False

    def _movement_error(self, exc, goal, start):
        if exc.code == "movement_stop_unknown":
            exc.detail["forward_stop_confirmed"] = self._release_forward()
        self.log.append("movement-issues.jsonl", **dict(self.target, goal_cm=goal), origin_cm=start,
                        last_feet_cm=self.position, actor=self.nav.actor.name, devices=[], **exc.to_dict())

    def _arrival(self, result):
        if (result.get("ok") is not True or result.get("stationary") is not True
                or result.get("background") is not True or result.get("system_input") is not False):
            _fail("route", "未确认后台寻路已停稳。")
        self.position = result["after"]["feet_xyz_cm"]

    def walk(self, goal):
        self.check()
        start = self.position
        self.log.append("events.jsonl", stage="approach", target=self.target, origin_cm=start, goal_cm=goal)
        try:
            # Only the navigation owner observes traffic and adjusts the route.
            result = self.session.navigate(self.nav, goal, fast_travel=True, devices=(), max_transfers=0,
                                           timeout_ms=240000, record=True, on_event=self.event, local_avoidance=True,
                                           **({"auto_combat": self.auto_combat} if self.auto_combat else {}))
            self._arrival(result)
            self.log.append("events.jsonl", stage="arrived", target=self.target, feet_cm=self.position,
                            error_xy_cm=result["error_xy_cm"], error_z_cm=result["error_z_cm"],
                            teleport=result.get("teleport"))
        except TargetRuntimeError as exc:
            self._movement_error(exc, goal, start)
            raise

    def approach(self):
        if nearby(self.position, self.target["marker_cm"], approaching=True):
            return
        stage = self.target.get("stage_cm")
        if not stage or not at_stage(self.position, stage):
            self.walk(stage or self.target["goal_cm"])
        if stage:
            self.stand()
            if not at_stage(self.position, stage):
                _fail("stage", "未确认楼梯下方的接近位置。")
            start = self.position
            self.log.append("events.jsonl", stage="stair_foot", target=self.target, feet_cm=self.position)
            try:
                result = stair_landing.cross_landing(self.session, self.nav, self.target["landing"],
                                                      check=self.check, on_event=self.event)
                self._arrival(result)
            except TargetRuntimeError as exc:
                self._movement_error(exc, self.target["goal_cm"], start)
                raise
            self.log.append("events.jsonl", stage="stair_exit", target=self.target, feet_cm=self.position)

    def verify_visit(self):
        """Proximity can activate a pin while a short notification covers the HUD."""
        ident = self.target["point_id"]
        before = next(p for p in self.snapshot["points"] if p["id"] == ident)
        if before["unlocked"] is not False:
            _fail("changed", "出发时目标并非明确未解锁。")
        deadline = monotonic() + 12
        previous = None
        while monotonic() < deadline:
            self.player()
            snap = self.session.fast_travel_points()
            if snap["generation"] != self.generation or snap["map_id"] != "SP_OW_Main":
                _fail("session", "激活确认时游戏会话变化。")
            pin = next(p for p in snap["points"] if p["id"] == ident)
            local = self.read(query.local_state(pin))
            if local == "mismatch":
                _fail("identity", "图钉实例与互动对象不一致。")
            parts = local.split(",")
            good = (pin["unlocked"] is True and snap["ready"] and len(parts) == 3
                    and parts[:2] == [str(ident), "1"] and parts[2].isascii() and parts[2].isdecimal()
                    and int(parts[2]) > 0)
            if good and local == previous:
                state = self.scan()
                current = next(p for p in self.snapshot["points"] if p["id"] == ident)
                if (current["unlocked"] is not True or not nearby(feet(state), current["marker_cm"])
                        or self.read(query.local_state(current)) != local):
                    _fail("changed", "图钉状态或站位在复核期间变化。")
                receipt = dict(point_id=ident, zone=current["zone"], marker_cm=current["marker_cm"],
                               feet_cm=feet(state), spawn_cm=current["spawn_cm"], instance=int(parts[2]),
                               before=False, unlocked=True, activation="proximity", presses=0)
                self.log.append("events.jsonl", stage="confirmed", **receipt)
                self.confirmed.append(receipt)
                return
            previous = local if good else None
            sleep(.2)
        _fail("unconfirmed", "未确认目标图钉已激活，未尝试其他互动。", point_id=ident,
              unlocked=pin["unlocked"], ready=snap["ready"], local=local)

    def report(self, status, **extra):
        data = dict(status=status, confirmed=self.confirmed, target=self.target, feet_cm=self.position,
                    **inventory(self.snapshot or {"points": []}, self.blocked), **extra)
        self.log.save("progress.json", data)
        return data

    def play(self, observe_only):
        skipped = {}
        try:
            while True:
                self.select(skipped)
                if observe_only:
                    return self.report("observed")
                if not self.target:
                    complete = all(p["unlocked"] is True for p in self.snapshot["points"])
                    return self.report("completed" if complete else "incomplete")
                ident = self.target["point_id"]
                self.report("visiting")
                try:
                    self.approach()
                except TargetRuntimeError as exc:
                    if exc.code not in ("navigation_no_route", "navigation_missed", "navigation_no_stride",
                                        "navigation_goal_layer"):
                        raise
                    state = self.stand()
                    if not nearby(feet(state), self.target["marker_cm"]):
                        skipped[ident] = dict(reason=exc.detail.get("reason") or exc.code)
                        continue
                self.verify_visit()
                skipped.clear()
                self.report("verified")
        except TargetRuntimeError as exc:
            combat = exc.code == "navigation_combat"
            self.log.append("encounters.jsonl" if combat else "events.jsonl", stage="paused", target=self.target,
                            **exc.to_dict())
            progress = self.report("paused", reason=exc.code)
            exc.detail["progress"] = progress
            raise


def unlock_pins(session, *, observe_only=False, directory=FIELD, auto_combat=False):
    """One window owner. Restarting recomputes remaining work from the current game."""
    if type(observe_only) is not bool:
        _fail("input", "只读盘点必须为布尔值。")
    session.ensure_ready()
    with session.target.operation(), background_movement.stop_channel(session.target) as stop:
        guard = WindowDrive(session, stop)
        guard.check_manual_keys()
        try:
            with _watch_takeover(guard, directory), FastestPlanner(rollout_workers=0) as nav:
                nav.bind_actor(None)
                return PinRun(session, nav, guard, Journal(directory),
                              auto_combat=False if observe_only else auto_combat).play(observe_only)
        finally:
            session.release_all()
