"""Quota-driven hunts. Use the existing tracker, combat owner and encounter receipts."""
from collections import Counter
from math import atan2, cos, dist, sin
from time import monotonic, sleep

from .. import hunt_series, hunt_status, hunt_tracking
from ..synthesize_materials import PRODUCTS, ingredient
from .reader import check
from .resources import _navigation_files, _session, _world


def craftable(item, stock):
    """Extra units that can be made without consuming any of the target itself."""
    if item not in PRODUCTS:
        return 0
    lower = ingredient(item)
    return (stock.get(lower, 0) + craftable(lower, stock)) // 3


def family(item):
    return 33 + item % 10000


def candidates(atlas, item):
    return {k for k, v in atlas.items() if v["world"] == 100 and v["refresh"] == 3002
            and v["reward"] == family(item) and v["roster"]}


def _drop_gate(item):
    # Reward groups 34–38 list basic and second-tier drops from world 1.
    return (1, 1, 3, 6)[item // 10000 - 1402]


def _rows(frame):
    return {row["cluster"]: row for row in frame["clusters"]}


def _scan(run, atlas):
    reader = run.reader
    _world(reader)
    # Keep neighbouring groups in the snapshot. Otherwise proximity can
    # incorrectly turn an ambiguous actor into a unique candidate.
    body = hunt_status.query(atlas).decode().split(" ", 2)[2]
    raw = reader.request(f"if tostring(_SP.NetWork:GetPlayerUID())~='{reader.uid}' "
                         "then return 'X/account' end " + body)
    return hunt_status.decode(raw, atlas)


def _scout_goal(nav, start, anchor):
    """Stop outside the encounter area to stream the group, then reacquire it."""
    angle = atan2(start[1] - anchor[1], start[0] - anchor[0])
    distance = dist(start[:2], anchor[:2])
    for radius in (3200, 1900, 1150):
        if distance < radius + 350:
            continue
        for offset in (0., .45, -.45, .95, -.95):
            x = anchor[0] + radius * cos(angle + offset)
            y = anchor[1] + radius * sin(angle + offset)
            surfaces = nav.surfaces((x, y, anchor[2]), snap_z_cm=450)
            if not surfaces.get("candidates"):
                continue
            floor = min(surfaces["candidates"], key=lambda p: abs(p["feet_cm"][2] - anchor[2]))
            hit = nav.locate(floor["feet_cm"])
            if hit["status"] != "ok":
                continue
            goal = hit["feet_cm"]
            if abs(goal[2] - anchor[2]) > 450 or dist(goal[:2], (x, y)) > 100:
                continue
            route = nav.preview(start, goal, grounded=True, capabilities=[], route_style="short")
            if (route["status"] == "ok" and route.get("preview") is True and not route.get("links")
                    and 0 <= route.get("estimated_seconds", 999) <= 75):
                return goal
    return None


def _scout_route(nav, start, anchor, pins):
    """Only teleport when the group is nearby or a ground approach was previewed."""
    nearby = sorted(pins.items(), key=lambda row: dist(row[1], anchor))[:4]
    origins = [(None, start), *nearby]
    for pin, pos in sorted(origins, key=lambda row: dist(row[1], anchor) + (7000 if row[0] else 0)):
        if pin and dist(pos, anchor) < 3500 and abs(pos[2] - anchor[2]) < 460:
            return pin, None
        goal = _scout_goal(nav, pos, anchor)
        if goal is not None:
            return pin, goal
    return None


def _select_scout(atlas, frame, available, pins):
    # Prefer unrestricted spawns. The masks are not evidence of live actors.
    rows, player = _rows(frame), frame["player_cm"]
    options = []
    for k in sorted(available):
        v, row = atlas[k], rows[k]
        if row["cd"] or row["state"] not in ("未加载", "已加载未确认"):
            continue
        ref = v["xyz_cm"]
        distance = min([dist(player, ref)] + [dist(pos, ref) + 7000 for pos in pins.values()])
        restricted = v["time"] not in (0, 31) or v["weather"] not in (0, 15)
        options.append((restricted, distance, k))
    return min(options)[2] if options else None


class Hunt:
    def __init__(self, run, atlas, session, nav, host_pid):
        self.run, self.atlas = run, atlas
        self.session, self.nav, self.host_pid = session, nav, host_pid
        self.tried, self.scouted = set(), set()
        self.pins = None

    def scan(self):
        return _scan(self.run, self.atlas)

    def scout(self, frame, pool):
        from ..material_movement import _require_stop

        if self.pins is None:
            data = self.session.fast_travel_points(self.nav)
            check(data["ready"] and data["map_id"] == "SP_OW_Main"
                  and data["generation"] == self.run.reader.generation, "狩猎传送点状态未确认")
            self.pins = {p["id"]: p["feet_cm"] for p in data["points"]
                         if p["unlocked"] is True and p["surface"] is not None and p["feet_cm"]}
        k = _select_scout(self.atlas, frame, pool - self.scouted, self.pins)
        if k is None:
            return None
        self.scouted.add(k)
        start = list(frame["player_cm"])
        start[2] -= 96
        route = _scout_route(self.nav, start, self.atlas[k]["xyz_cm"], self.pins)
        if route is None:
            self.run.details["scouts"].append(dict(cluster=k, pin=None, reason="no_ground_route"))
            return frame
        pin, goal = route
        self.run.details["scouts"].append(dict(cluster=k, pin=pin, goal=goal))
        if pin is not None:
            _require_stop(self.session.fast_travel(self.nav, pin))
            sleep(1.5)
            frame = self.scan()
            rows = _rows(frame)
            if rows[k]["cd"] or any(rows[n]["state"] == "现场有怪" for n in pool):
                return frame
            # The actual landing may differ from the atlas pin.
            start = list(frame["player_cm"])
            start[2] -= 96
            goal = _scout_goal(self.nav, start, self.atlas[k]["xyz_cm"])
        if goal is not None:
            # Do not credit incidental encounters or start an unbudgeted second fight.
            result = self.session.navigate(self.nav, goal, public_host_pid=self.host_pid,
                                           fast_travel=False, devices=(), max_transfers=0,
                                           local_avoidance=True, auto_combat=False, record=False,
                                           timeout_ms=100000)
            _require_stop(result)
            sleep(.8)
        return self.scan()

    def encounter(self, item, frame, visible):
        keys = [14000000 + tier * 10000 + item % 10000 for tier in range(2, 6)]
        before_cd = {r["cluster"] for r in frame["clusters"] if r["cd"]}
        fought = False

        def snapshot():
            data = frame
            if fought:
                deadline = monotonic() + 5
                # The battle receipt, cooldown flag and inventory can arrive separately.
                sleep(1.3)
                while True:
                    data = self.scan()
                    if any(r["cd"] and r["cluster"] not in before_cd for r in data["clusters"]):
                        break
                    check(monotonic() < deadline, "未确认狩猎战后冷却，停止继续战斗")
                    sleep(.3)
            self.run.refresh()
            return dict(data, bag=[self.run.current.stock[k] for k in keys])

        def engage(k):
            nonlocal fought
            self.tried.add(k)
            enemies = {}

            def observe(record):
                if record["kind"] == "decision":
                    for enemy in record["frame"]["enemies"]:
                        enemies[enemy["uid"]] = enemy["instance"]

            report = hunt_tracking.track_cluster(self.session, self.nav, k, host_pid=self.host_pid,
                                                 timeout_s=150, fight=True, combat_log=observe)
            fought = report.get("combat") is not None
            return report, list(enemies.values())

        result = hunt_series.run_series(self.atlas, visible, 1, scan=snapshot, engage=engage)
        check(result["reason"] in ("complete", "no_visible_target"),
              f"狩猎结算未核实，已停止。{result['reason']}")
        if result["receipts"]:
            receipt, = result["receipts"]
            self.tried.add(receipt["actual"])
            self.run.details["receipts"].append(dict(receipt, items=keys))

    def collect(self, limit, accept_ingredients):
        run = self.run
        receipts = run.details["receipts"]
        gated = False
        for item, need in run.targets.items():
            if not accept_ingredients and run.before.world < _drop_gate(item):
                gated = True
                continue
            groups = candidates(self.atlas, item)
            while True:
                gains = run.refresh()
                if gains.get(item, 0) >= need:
                    break
                if accept_ingredients and gains.get(item, 0) + craftable(item, run.current.stock) >= need:
                    return "ingredients_ready"
                if len(receipts) >= limit:
                    return "hunt_limit"
                frame = self.scan()
                pool = groups - self.tried
                rows = _rows(frame)
                visible = {k for k in pool if rows[k]["state"] == "现场有怪" and not rows[k]["cd"]}
                if visible:
                    self.encounter(item, frame, visible)
                elif len(self.scouted) >= 2 * limit + 2 or self.scout(frame, pool) is None:
                    break
        if not run.remaining(run.refresh())[0]:
            return "completed"
        return "world_level" if gated else "no_visible_target"


def hunt(run, limit, accept_ingredients=False):
    from ..combat.live import _host_pid
    from ..fixed_walker import FixedWalker
    from ..navigation_planner import FastestPlanner

    atlas = hunt_status.catalog()
    rows = _rows(_scan(run, atlas))
    missing = _navigation_files(False)
    summary = {k: dict(Counter(rows[i]["state"] for i in candidates(atlas, k))) for k in run.targets}
    gates = {k: _drop_gate(k) for k in run.targets if run.before.world < _drop_gate(k)}
    run.details.update(candidates=summary, receipts=[], scouts=[], missing_files=missing, max_hunts=limit,
                       direct_drop_requires_world=gates)
    if missing or run.preview or not limit:
        return run.finish("navigation_missing" if missing else "preview" if run.preview else "hunt_limit")
    if not accept_ingredients and len(gates) == len(run.targets):
        return run.finish("world_level")
    if all(all(status == "冷却中" for status in tally) for tally in summary.values()):
        return run.finish("exhausted")
    host_pid = _host_pid()
    with _session(run.config, run.reader) as session, FastestPlanner(actor=FixedWalker()) as nav:
        reason = Hunt(run, atlas, session, nav, host_pid).collect(limit, accept_ingredients)
    return run.finish(reason)
