"""Read-only world marker session. Only the offline planner runs on a second thread."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from math import dist
from threading import Event, Lock
from time import monotonic, sleep

from packages.aura_core.scheduler.operation_scope import current_operation_scope
from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import map_marker_evidence as evidence
from plans.silver_city.src.services.fast_travel import ATLAS
from plans.silver_city.src.services.fast_travel_input import read_pins
from plans.silver_city.src.services.map_marker_routes import MarkerRoutes, landed, remaining_walk
from plans.silver_city.src.services.motion_reader import MotionReader
from plans.silver_city.src.services.motion_sampler import MotionSampler
from plans.silver_city.src.services.navigation_planner import NavigationPlanner
from . import route_map


def layer():
    """The GUI can browse this public, account-independent layer even before connecting."""
    fields = ("uid", "display_name", "category", "district", "zone", "trackable", "xyz_cm")
    return dict(map_id=route_map.MAP, revision=route_map.revision(), zoneXY=json.loads(ATLAS.read_bytes())["zoneXY"],
                points=[{k: p[k] for k in fields} for p in evidence.catalog().values()])


def validate(args):
    if not isinstance(args, dict) or set(args) - {"defer", "zone"} != {"categories", "district", "priority", "follow"}:
        raise ValueError("地图标注设置不完整。")
    categories, district, priority = args["categories"], args["district"], args["priority"]
    zone = args.get("zone", "")
    points = evidence.catalog()
    if (type(args["follow"]) is not bool or not isinstance(categories, list)
            or any(not isinstance(k, str) for k in categories) or len(set(categories)) != len(categories)
            or set(categories) - {p["category"] for p in points.values()}
            or not isinstance(district, str) or district and district not in {p["district"] for p in points.values()}
            or not isinstance(zone, str) or zone and not any(p["zone"] == zone and
                (not district or p["district"] == district) for p in points.values())
            or not isinstance(priority, str) or priority and priority not in points
            or "defer" in args and (not isinstance(args["defer"], str) or args["defer"] not in points)):
        raise ValueError("请检查所选地图区域和点位。")
    return args


class Control:
    def __init__(self):
        self.lock = Lock()
        self.latest = (0, None)

    def update(self, revision, args):
        if type(revision) is not int or revision <= 0:
            raise ValueError("地图设置版本无效。")
        with self.lock:
            if revision > self.latest[0]:
                self.latest = revision, validate(args)

    def read(self):
        with self.lock:
            return self.latest


class Routes:
    """Serialise expensive mesh work, allowing fresh positions and cancellation during startup."""
    def __init__(self):
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="marker-route")
        self.nav = self.router = self.pins = None
        self.loading = self.pending = None
        self.cancelled = Event()

    def start(self):
        if self.loading is None:
            self.loading = self.pool.submit(NavigationPlanner)
        if not self.loading.done():
            return False
        self.nav = self.loading.result()
        return True

    def _plan(self, position, candidates, priority, pins, allow_pin, cancelled):
        def check():
            if cancelled.is_set():
                raise InterruptedError

        check()
        if self.pins != pins:
            self.router = MarkerRoutes(self.nav, pins)
            self.pins = pins
        goal = priority or self.router.rank(position, candidates)[0]
        check()
        return goal["uid"], self.router.plan(position, goal, check=check, allow_pin=allow_pin, allow_nearby=True)

    def submit(self, *args):
        self.cancelled = Event()
        self.pending = self.pool.submit(self._plan, *args, self.cancelled)

    def clear(self):
        self.cancelled.set()
        if self.pending is not None:
            self.pending.cancel()
            self.pending = None

    def close(self):
        self.clear()
        if self.loading is not None:
            # Release on the planner thread even when the user stops during mesh loading.
            def cleanup():
                if not self.loading.exception():
                    self.loading.result().close()
            self.pool.submit(cleanup)
        self.pool.shutdown(wait=False)


def _near(position, point, route):
    xyz = point["xyz_cm"]
    if dist(position[:2], xyz[:2]) <= 350 and abs(position[2] - xyz[2]) <= 300:
        return True
    return bool(route and route.get("remote") and dist(position, route["goal_cm"]) <= 300)


class Guide:
    def __init__(self, pid, routes):
        self.pid, self.routes = pid, routes
        self.catalog = evidence.catalog()
        self.visited, self.hidden, self.inspected = set(), set(), set()
        self.revision = -1
        self.pins = []
        self.pins_due = self.check_due = 0
        self.last = None
        self.last_time = None
        self.generation = None
        self.route = self.target = None
        self.attempted = set()
        self.deferred = set()
        self.recent = {}
        self.status = {}

    def _reset_route(self, target=None):
        self.routes.clear()
        self.route, self.target = None, target
        self.walk = None
        self.manual = False
        self.deviation = None

    def _refresh_pins(self, now):
        try:
            ready, pins = read_pins(self.pid)
        except TargetRuntimeError:
            ready, pins = False, ()
        self.pins_due = now + (60 if ready else 3)
        current = [p.summary() for p in pins if p.unlocked is True] if ready else []
        if self.pins != current:
            self.pins = current
            self.attempted.clear()
            self._reset_route(self.target)

    def configure(self, revision, args):
        self.revision = revision
        self.follow = args["follow"]
        groups = set(args["categories"])
        zone = args.get("zone")
        self.selected = {uid for uid, p in self.catalog.items() if p["trackable"]
                         and p["category"] in groups and (not args["district"] or p["district"] == args["district"])
                         and (not zone or p["zone"] == zone)}
        self.priority = args["priority"]
        if args.get("defer") == self.target and self.target:
            self.deferred.add(self.target)
        self.deferred.intersection_update(self.selected)
        self.deferred.discard(self.priority)
        self._reset_route(self.priority if self.follow and self.priority in self.remaining else None)
        self.recent.clear()
        self.attempted.clear()
        self.walk_only = False
        self.pins_due = 0

    @property
    def remaining(self):
        return self.selected - self.hidden - self.visited

    def _check(self, position, now):
        # Arrival merely arms the query. Also catch selected items collected out of order.
        pending = self.remaining
        for uid in pending:
            route = self.route if self.target == uid else None
            if _near(position, self.catalog[uid], route):
                self.recent[uid] = now
        self.recent = {k: t for k, t in self.recent.items() if k in pending and now-t <= 5}
        if self.recent and now >= self.check_due:
            readings = evidence.progress(self.pid, list(self.recent))
            self.check_due = now + 1
            for uid in self.recent:
                self.status[uid] = readings.get(uid)
                if readings.get(uid) is True:
                    self.visited.add(uid)
            if self.target in self.visited:
                self._reset_route()
                self.walk_only = False
                self.attempted.clear()

    def _route(self, position, now):
        pending = self.remaining
        if not pending:
            self._reset_route()
            return "finished", "已确认所有所选目标均已完成。"
        if self.target and self.target not in pending:
            self._reset_route()
        if now >= self.pins_due and (self.route or self.attempted):
            self._refresh_pins(now)
        if not self.target and self.recent:
            nearby = [k for k in self.recent if k in pending and k not in self.deferred
                      and _near(position, self.catalog[k], None)]
            if nearby:
                self._reset_route(min(nearby, key=lambda k: (dist(position, self.catalog[k]["xyz_cm"]), k)))
        if self.target and _near(position, self.catalog[self.target], self.route):
            if self.route and self.route.get("pin"):
                self._reset_route(self.target)
            if self.status.get(self.target) is False:
                if self.route and self.route.get("remote"):
                    return "checked", "目标在高处，请瞄准抓取。"
                return "checked", "目标仍在，请完成互动。"
            return "checked", "已到附近，尚未确认目标消失。"
        if self.route:
            pin = self.route.get("pin")
            partial = self.route.get("partial")
            if pin:
                if not landed(position, pin):
                    return "marker_pin", "请手动传送至 " + pin["name"]
                self.walk_only = True
                self._reset_route(self.target)
            elif partial and (dist(position, self.route["goal_cm"]) <= 250 or
                              self.manual and dist(position, self.catalog[self.target]["xyz_cm"]) <= 2150):
                self.manual = True
                return "marker_approach", "已到可引导路段末端，请根据红圈和高度差自行接近目标。"
            elif (walk := remaining_walk(position, self.route["path"])) is not None:
                self.deviation = None
                self.walk = walk
                devices = "、".join(d["name"] for d in self.route.get("devices", ())[walk[0]:])
                text = "路线只到附近，最后一段需自行接近" if partial else "沿线前往目标"
                return "walking", text + ("，途中使用" + devices if devices else "。")
            elif self.deviation is None or now - self.deviation < 1:
                if self.deviation is None:
                    self.deviation = now
                return "walking", "正在核对当前位置…"
            else:
                self._reset_route(self.target)
        if not self.routes.start():
            return "planning", "正在加载主城寻路数据，可继续移动。"
        if self.routes.pending is not None:
            if not self.routes.pending.done():
                return "planning", "正在计算路线…"
            uid, result = self.routes.pending.result()
            self.routes.pending = None
            if uid in pending:
                if result["status"] == "ok":
                    self.route, self.target = result, uid
                    return self._route(position, now)
                self.attempted.add(uid)
                self.target = None
                self.walk_only = False
        available = pending - self.attempted
        if not available:
            return "marker_blocked", "剩余目标暂无可行路线。移动后将重试，也可点击点位重新规划。"
        if available <= self.deferred:
            self.deferred.clear()
        available -= self.deferred
        if now >= self.pins_due:
            self._refresh_pins(now)
        prefer = self.target or self.priority
        self.target = prefer if prefer in available else None
        self.routes.submit(position, [self.catalog[k] for k in sorted(available)],
                           self.catalog.get(self.target), self.pins, not self.walk_only)
        return "planning", "正在计算路线…"

    def observe(self, state, now):
        sample, pose = state["sample"], state.get("pose") or {}
        world, control = state.get("world") or {}, state.get("control") or {}
        generation = sample.get("generation")
        if generation is not None and self.generation is not None and generation != self.generation:
            # No per-character history crosses a host binding change.
            self.inspected.clear()
            self.hidden.clear()
            self.visited.clear()
            self.recent.clear()
            self.status.clear()
            self.deferred.clear()
            self._reset_route()
            self.last = None
            self.pins_due = self.check_due = 0
            self.walk_only = False
            self.attempted.clear()
        if generation is not None:
            self.generation = generation
        position = pose.get("feet_xyz_cm")
        if (world.get("map_id") != route_map.MAP or not position or state["quality"] == "invalid"
                or sample.get("duplicate") or sample.get("error") or generation is None
                or sample.get("center_source") != "player" or control.get("context") != "world"
                or control.get("local_pawn") is not True or control.get("can_move") is not True):
            self.recent.clear()
            pin = (self.route or {}).get("pin")
            message = "请手动传送至 " + pin["name"] if pin else "等待回到可操作的主城。"
            return self.snapshot("marker_pause", message, None, None)
        moved = dist(position[:2], self.last[:2]) if self.last else 0
        speed = (state.get("velocity") or {}).get("xy_cm_s")
        if self.last and dist(position, self.last) > 2500:
            pin = (self.route or {}).get("pin")
            self.walk_only = bool(pin and landed(position, pin))
            self._reset_route(self.target)
            self.recent.clear()
            self.pins_due = 0
            moving = False
        else:
            # Also handle partial frames without velocity. A teleport is not a running sample.
            moving = (speed >= 35 if speed is not None else
                      bool(self.last and 0 < now-self.last_time <= .65 and moved >= 35*(now-self.last_time)))
        if not self.last or dist(position, self.retry_origin) > 1000:
            self.attempted.clear()
            self.retry_origin = position
        self.last = position
        self.last_time = now
        new = self.selected - self.inspected
        if new:
            states = evidence.progress(self.pid, sorted(new))
            self.inspected.update(new)
            self.hidden.update(uid for uid in new if states.get(uid) is True)
            if self.target in self.hidden:
                self._reset_route()
        if not self.follow:
            phase, message = "marker_view", "显示实时位置，开启跟随后开始指路。"
        elif not self.selected:
            phase, message = "marker_view", "请选择可跟随的目标类别。"
        elif (state.get("support") or {}).get("grounded") is not True:
            phase, message = "marker_pause", "等待角色落地后继续指路。"
        else:
            self._check(position, now)
            phase, message = self._route(position, now)
        return self.snapshot(phase, message, position, pose.get("character_yaw"),
                             camera_yaw=pose.get("yaw"), moving=moving)

    def snapshot(self, phase, message, position, yaw, *, camera_yaw=None, moving=False):
        route = self.route or {}
        leg, path = self.walk or (0, route.get("path", []))
        if phase in ("checked", "marker_approach"):
            path = []
        distance = sum(dist(a,b) for line in path for a,b in zip(line,line[1:]))
        visited, hidden = self.selected & self.visited, self.selected & self.hidden
        return dict(phase=phase, message=message, revision=self.revision, target=self.target,
                    player=position, yaw=yaw, camera_yaw=camera_yaw, moving=moving,
                    path=path, pin=route.get("pin"),
                    partial=bool(route.get("partial")),
                    walk_m=round(distance/100) if path and phase in ("walking","marker_pin") else None,
                    devices=[d["name"] for d in route.get("devices", ())[leg:]] if path else [],
                    visited=sorted(visited), hidden=sorted(hidden), total=len(self.selected)-len(hidden),
                    blocked=len(self.remaining & self.attempted))


def run(pid, args, control, emit):
    sampler = MotionSampler(MotionReader(pid, timeout_ms=450))
    scope = current_operation_scope()
    routes = Routes()
    guide = Guide(pid, routes)
    guide.configure(0, args)
    previous = None
    try:
        while True:
            start = monotonic()
            if scope:
                scope.checkpoint()
            revision, update = control.read()
            if revision > guide.revision:
                guide.configure(revision, update)
            event = guide.observe(sampler.sample(), start)
            key = (guide.revision, event["phase"], event["message"], event["target"],
                   len(event["visited"]), len(event["hidden"]), event["blocked"])
            if key == previous:
                event.update(phase="position", message="")
            emit(**event)
            previous = key
            sleep(max(0., .2-(monotonic()-start)))
    finally:
        routes.close()
