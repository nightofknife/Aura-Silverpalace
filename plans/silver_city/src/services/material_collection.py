"""One main-world harvest pass. Arrival alone is never a pickup receipt."""
from dataclasses import dataclass
import json
import logging
from math import dist, isfinite
from time import sleep

from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import background_movement, bridge_io, pin_unlock_query
from .drive_input import WindowDrive
from .fast_travel import ATLAS
from .fast_travel_query import _line
from .fixed_walker import FixedWalker
from .material_grab import Grab, SNAIL, high_target
from .material_movement import MaterialMovement
from .material_routes import MaterialNavigator, in_reach, positions
from .material_stances import BlockedStance
from .navigation_planner import FastestPlanner

NAMES = {41030001: "金枝槲寄生", 41030002: "可回收白砂", 41030003: "短效电激核心", 41030004: "小罐螺"}
FIELDS = {"mistletoe": 41030001, "sand": 41030002, "core": 41030003, "snail": SNAIL}
RETRY = {"navigation_no_route", "navigation_missed", "navigation_goal_layer", "device_unconfirmed"}
STOP_REQUIRED = {"movement_stalled", "navigation_traffic_blocked", "navigation_no_stride"}
NO_STANCE = {"no_surface", "no_visible_stance", "no_contact_stance"}
LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class Point:
    id: int
    item: int
    xyz: tuple
    template: int
    block: int
    client: int


@dataclass
class Snapshot:
    pawn: int
    position: tuple
    bag: dict
    states: dict


def select_targets(options):
    """Use the same strict option types for the plan, WPF worker and direct callers."""
    targets = {}
    for key, item in FIELDS.items():
        selected = options.get(key, False)
        amount = options.get(key + "_count", 0)
        if type(selected) is not bool or type(amount) is not int or amount < 0:
            raise ValueError(f"{NAMES[item]}需要勾选状态和非负整数数量。")
        if selected:
            targets[item] = amount
    if not targets:
        raise ValueError("请选择至少一种材料。")
    return targets


# PC .41 has two additional live snail placements. The base atlas and the
# exported sight geometry stay unchanged. These contact-only points must
# match template, both blocks, XYZ, refresh and live status before use.
EXTRA_CONTACTS = (
    Point(102044, SNAIL, (142389, 43892, 32400), 1010201, 100001001001, 100001001001),
    Point(1206010, SNAIL, (187607, 20155, 34586), 1010201, 100001004001, 100001004001),
)


def catalog():
    points = []
    for p in json.loads(ATLAS.read_text("utf8"))["points"]:
        if p["layer"] != "pickups" or p["world_id"] != 100 or p["mode"] != "采集材料":
            continue
        reward, = p["rewards"]
        item = reward["item_id"]
        if p["refresh_id"] != 1003 or reward["quantity"] != 1 or NAMES[item] != p["kind"]:
            raise ValueError("材料掉落表已变化")
        points.append(Point(p["id"], item, tuple(p["xyz_cm"]), p["template_id"], p["block_id"], p["client_block_id"]))
    if len({p.id for p in points}) != len(points) or {p.item for p in points} != set(NAMES):
        raise ValueError("材料点位表缺失或重复")
    return points


def selected_points(targets):
    if (not isinstance(targets, dict) or not targets
            or any(type(k) is not int or k not in NAMES or type(n) is not int or n < 0
                   for k, n in targets.items())):
        raise ValueError("请选择至少一种材料，数量须为非负整数。")
    points = [p for p in catalog() if p.item in targets]
    if SNAIL in targets:
        existing = {p.id for p in points}
        points.extend(p for p in EXTRA_CONTACTS if p.id not in existing)
    return points


# Status 3 was observed both before and after the server item disappeared.
_QUERY = """
local mm=sp.ModuleManager
local w=mm:GetSubModule('CollectionObjectSystem').SubSystems.WorldCollectionSystem
local v=gs.GetPlayerCharacter(ctx,0):K2_GetActorLocation()
local result={pawn,v.X,v.Y,v.Z}
local bag=mm.CurrentModule.SubModules.PlayerDetailDataModule
for id=41030001,41030004 do
 local n=bag:GetItemCount(id)
 if type(n)~='number' or n<0 then return 'X/bag' end
 result[#result+1]=n
end
local codes
for key,t in pairs(package.loaded) do
 if type(key)=='string' and key:match('SMC_BW_CollectionObject$') then codes=t.EnmCollectionStatus break end
end
if not codes or codes.ECS_CAN_COLLECT~=1 or codes.ECS_DESTROYED~=3 or codes.ECS_LOCK~=0
 or codes.ECS_COLLECTED~=2 or not next(w.StaticServerItemMap) then return 'X/config' end
local flags={}
for _,row in ipairs({ROWS}) do
 local id=row[1]
 local r=w.WorldCollectObjTable[id]
 local t=r and w.CollectionObjectTable[r.TemplateID]
 local b=w.StaticServerItemMap[id]
 local stat=tonumber(w.CollectionStatisticsStatus[id])
 local s='?'
 if t and r.CollectType==0 and r.TemplateID==row[2] and r.BlockID==row[3] and r.ClientBlockID==row[4]
  and r.PosX==row[5] and r.PosY==row[6] and r.PosZ==row[7] and t.RefreshConfigID==1003 and t.AutoDestroy then
  if b and tonumber(b.cfg_id)==r.TemplateID and tonumber(b.block_id)==r.BlockID
   and (stat==nil or stat==tonumber(b.status)) then
   local status=tonumber(b.status)
   if status==1 then s='A'
   elseif status==0 then s='L'
   elseif status==2 or status==3 then
    local exists,done=w:GetCollectionObjectCompletionState(id)
    if exists and done then s='C' end
   end
  elseif not b and stat==3 then s='D' end
 end
 flags[#flags+1]=s
end
return table.concat(result,',')..'|'..table.concat(flags)
"""


def query(points):
    rows = []
    for p in points:
        values = (p.id, p.template, p.block, p.client, *p.xyz)
        if not all(type(n) is int for n in values):
            raise ValueError("点位数据类型异常")
        rows.append("{" + ",".join(map(str, values)) + "}")
    return _line(pin_unlock_query._PLAYER + _QUERY.replace("ROWS", ",".join(rows)))


def observe(guard, data, points):
    guard.check_manual_keys()
    reply = bridge_io.exchange(guard.pid, data, operation="material_snapshot", kind="materials",
                               timeout_ms=1800, mutating=False)
    return decode_snapshot(reply, points, pid=guard.pid, generation=guard.service["generation"])


def decode_snapshot(reply, points, *, pid, generation):
    """Decode one bound snapshot, including unknown flags. Never infer a pickup."""
    raw = reply.get("result")
    if (reply.get("ok") is not True or reply.get("generation", generation) != generation
            or reply.get("pid", pid) != pid or not isinstance(raw, str) or "|" not in raw):
        raise TargetRuntimeError("material_state", "无法确认主世界角色、背包或采集状态。")
    header, flags = raw.split("|", 1)
    fields = header.split(",")
    if len(fields) != 8 or len(flags) != len(points) or set(flags) - set("ALCD?"):
        raise TargetRuntimeError("material_snapshot", "材料快照不完整。")
    try:
        pawn = int(fields[0])
        center = tuple(map(float, fields[1:4]))
        bag = dict(zip(NAMES, map(int, fields[4:]), strict=True))
        if pawn <= 0 or not all(map(isfinite, center)) or min(bag.values()) < 0:
            raise ValueError
    except ValueError as exc:
        raise TargetRuntimeError("material_snapshot", "角色位置或材料数量异常。") from exc
    return Snapshot(pawn, center, bag, {p.id: flag for p, flag in zip(points, flags)})


def approaches(nav, point, origin):
    """Contact-only projection for offline comparison with the earlier atlas."""
    for hit in positions(nav, point, origin, remote=False):
        yield hit.feet


def _report(points, targets, first, current, reasons, stage, point=None, reason=None):
    rows = {}
    for item, goal in targets.items():
        ids = [p.id for p in points if p.item == item]
        initial, now = first.bag[item], current.bag[item]
        gained = now - initial
        changed = [i for i in ids if first.states[i] == "A" and current.states[i] in "CD"]
        left = {i: reasons.get(i, "not_visited") for i in ids if current.states[i] == "A"}
        unknown = [i for i in ids if current.states[i] == "?"]
        locked = [i for i in ids if current.states[i] == "L"]
        unrouted = [i for i, why in left.items() if why in NO_STANCE or why == "navigation_no_route"]
        ok = gained >= goal if goal else not left and not unknown and not locked and gained >= len(changed)
        rows[NAMES[item]] = dict(target=goal, initial=initial, current=now, gained=gained,
                                 shortage=max(0, goal-gained), available=len(left), changed=changed,
                                 remaining=left, unknown=unknown, locked=locked, unrouted=unrouted,
                                 complete=ok)
    message = dict(complete=all(row["complete"] for row in rows.values()), materials=rows, stage=stage)
    if point is not None:
        message.update(point_id=point.id, item=point.item)
    if reason is not None:
        message["reason"] = reason
    return message


def inspect_materials(session, targets):
    """One passive world snapshot. Do not acquire inputs, start Node or claim anything."""
    points = selected_points(targets)
    data = query(points)
    with session.target.operation():
        session.ensure_ready()
        pid = session.target.binding.pid
        status = bridge_io.exchange(pid, b"STATUS\n", operation="status", kind="materials",
                                    timeout_ms=900, mutating=False)
        if (status.get("ok") is not True or status.get("pid") != pid or status.get("lua_ready") is not True
                or (status.get("payload") or {}).get("id") != "silver_city"
                or type(status.get("generation")) is not int):
            raise TargetRuntimeError("material_session", "未确认当前游戏的采集读取接口。")
        result = bridge_io.exchange(pid, data, operation="material_snapshot", kind="materials",
                                    timeout_ms=1800, mutating=False)
        session.target.ensure_valid()
        if session.target.binding.pid != pid:
            raise TargetRuntimeError("material_session", "检查期间游戏进程发生变化。")
        snap = decode_snapshot(result, points, pid=pid, generation=status["generation"])
        return _report(points, targets, snap, snap, {}, "preview")


def harvest(points, targets, scan, visit, *, on_progress=None, last_confirmed=None):
    first = current = scan()
    attempts, reasons = {}, {}

    def update():
        fresh = scan()
        if fresh.pawn != first.pawn:
            raise TargetRuntimeError("material_player", "角色已变化，停止本次计数。")
        return fresh

    def pending(item):
        return targets[item] == 0 or current.bag[item] - first.bag[item] < targets[item]

    def emit(stage, point=None, reason=None):
        if on_progress is not None:
            on_progress(_report(points, targets, first, current, reasons, stage, point, reason))

    emit("start")
    retry_stance = None
    while True:
        choices = [p for p in points if p.item in targets and pending(p.item)
                   and current.states[p.id] == "A" and attempts.get(p.id, 0) < 2]
        if not choices:
            break
        point = min(choices, key=lambda p: (p.id != retry_stance, attempts.get(p.id, 0), dist(current.position, p.xyz)))
        retry_stance = None
        attempt = attempts.get(point.id, 0)
        attempts[point.id] = attempt + 1
        LOG.info("采集 %s，实例 %d，第 %d 次接近", NAMES[point.item], point.id, attempt+1)
        try:
            emit("planning", point)
            reasons[point.id] = visit(point, current.position, attempt)
            if reasons[point.id] in NO_STANCE:
                attempts[point.id] = 2
            before = current
            current = update()
            for _ in range(5):
                if not pending(point.item) or (
                        current.states[point.id] in "CD" and current.bag[point.item] > before.bag[point.item]):
                    break
                if reasons[point.id] in NO_STANCE or reasons[point.id] == "navigation_no_route":
                    break
                sleep(.2)
                current = update()
            if current.states[point.id] in "CD" and current.bag[point.item] > before.bag[point.item]:
                reasons[point.id] = "picked"
            elif reasons[point.id] == "blocked_stance":
                # Use this local observation while still nearby. The normal
                # live availability, quota and two-attempt limits still apply.
                retry_stance = point.id
            emit("checked", point, reasons[point.id])
        except TargetRuntimeError as exc:
            # A trip can observe a credit immediately before a stop or a
            # rejected grab. Preserve that receipt without probing again
            # after the player has taken control.
            if last_confirmed is not None:
                receipt = last_confirmed()
                if receipt is not None and receipt.pawn == first.pawn:
                    current = receipt
            exc.detail["progress"] = _report(points, targets, first, current, reasons,
                                              "interrupted", point, exc.code)
            exc.detail["material_progress"] = {
                "target_id": point.id, "last_confirmed_gain": {
                    NAMES[k]: current.bag[k]-first.bag[k] for k in targets}}
            raise
        LOG.info("实例 %d 状态 %s，动作 %s，累计新增 %s", point.id, current.states[point.id],
                 reasons[point.id], {NAMES[k]: current.bag[k]-first.bag[k] for k in targets})

    return _report(points, targets, first, current, reasons, "finished")


class _PickupReceived(Exception):
    """Stop a released ground trip before any unnecessary correction or next device."""


class MaterialRun:
    on_progress = None
    on_map = None
    latest = None
    edge_position = None
    moved = False
    active = None

    def __init__(self, session, nav, guard, points, targets, public_host_pid=None):
        self.session = session
        self.guard = guard
        self.points, self.targets = points, targets
        self.data = query(points)
        movement = MaterialMovement(session, guard, host_pid=public_host_pid)
        movement.on_stop = self._after_walk
        self.navigator = MaterialNavigator(movement, nav, guard)
        self.navigator.on_prediction = lambda p, n: self._stage("predicting", p, prediction=n)
        self.first = None

    def scan(self):
        current = observe(self.guard, self.data, self.points)
        if self.first is None:
            self.first = current
        elif current.pawn != self.first.pawn:
            raise TargetRuntimeError("material_player", "角色已变化，停止本次计数。")
        credited = self.moved and self.latest is not None and any(
            current.bag[i] > self.latest.bag[i] for i in self.targets)
        if credited:
            self.edge_position = current.position
        self.latest = current
        if credited and self.active is not None:
            self._stage("credited", self.active[0])
        return current

    def _after_walk(self):
        if self.active is None:
            return
        point, before = self.active
        now = self.scan()
        goal = self.targets[point.item]
        if ((goal and now.bag[point.item] - self.first.bag[point.item] >= goal)
                or (now.states[point.id] in "CD" and now.bag[point.item] > before)):
            raise _PickupReceived

    def _stage(self, stage, point, **details):
        if self.on_progress is not None:
            report = _report(self.points, self.targets, self.first, self.latest, {}, stage, point)
            self.on_progress(dict(report, **details))

    def visit(self, point, origin, attempt):
        self.guard.check_manual_keys()
        start = self.navigator.stand()
        prior, self.edge_position = self.edge_position, None
        self.moved = False
        if (prior is not None and dist(prior[:2], start[:2]) <= 10
                and abs(prior[2] - start[2] - self.navigator.height/2) <= 10
                and dist(start[:2], point.xyz[:2]) <= 5000
                and abs(start[2] - point.xyz[2]) <= self.navigator.height * 1.2
                and self.navigator.nav.locate(start).get("status") == "outside_coverage"):
            from .material_reentry import recover
            start = recover(self.navigator.nav, self.navigator.session, start, point.xyz,
                            self.navigator.stand, self.guard.check_manual_keys)
        trip, reason = self.navigator.plan(point, start)
        if not trip:
            return reason
        self._stage("walking", point)
        self.active = (point, (self.latest or self.first).bag[point.item])
        self.moved = True
        blocked = None
        try:
            if self.on_map is None:
                self.navigator.travel(trip, start)
            else:
                self.navigator.travel(trip, start, on_event=self.on_map)
        except _PickupReceived:
            return "picked"
        except TargetRuntimeError as exc:
            if exc.code not in RETRY and not (
                    exc.code in STOP_REQUIRED and exc.detail.get("input_released") is True):
                raise
            if len(exc.detail.get("submitted_link_ids", ())) != len(exc.detail.get("completed_transfers", ())):
                raise
            actual = self.navigator.stand()
            if exc.code == "navigation_traffic_blocked" and exc.detail.get("contact"):
                blocked = BlockedStance.from_contact(trip.goal.feet, self.navigator.height, exc.detail["contact"])
            if not trip.goal.remote or not in_reach(self.scan().position, point.xyz):
                if blocked:
                    self.navigator.previous[point.id] = blocked
                    return "blocked_stance"
                if exc.code == "navigation_traffic_blocked" and exc.detail.get("reason") == "occupied_goal":
                    # A blocked pickup stance may still be far ahead. The next
                    # attempt must avoid that stance, not the current feet.
                    self.navigator.previous[point.id] = trip.goal.feet
                elif exc.code != "navigation_no_route":
                    self.navigator.previous[point.id] = actual
                return exc.code
        finally:
            self.active = None
        # A neighbouring pickup may already have satisfied this material.
        now = self.scan()
        count = self.targets[point.item]
        if count and now.bag[point.item]-self.first.bag[point.item] >= count:
            return "quota_reached"
        if now.states[point.id] != "A":
            return "instance_changed"
        feet = self.navigator.stand()
        self.navigator.previous[point.id] = blocked or feet
        if not trip.goal.remote or not high_target(point, feet[2], self.navigator.height):
            # Pending credit is polled by harvest. A failed walk-up must
            # never be converted into a hold just because it is in range.
            return "contact_pending"
        if not in_reach(now.position, point.xyz):
            return "outside_range"
        # The route was chosen for an open line of sight. Drift on the last
        # step or a missed stop can put us on the wrong side of a pillar.
        if not self.navigator.visible(point, feet):
            return "blocked_stance" if blocked else "arrival_occluded"
        self._stage("grabbing", point)
        return Grab(self.guard, point, now.pawn).run(self.session)


def collect(session, targets, *, navigation_data=None, public_host_pid=None, node=None, on_progress=None,
            on_map=None):
    """Use one verified public host and one fixed walker throughout this harvest."""
    points = selected_points(targets)
    with session.target.operation(), background_movement.stop_channel(session.target) as stop:
        guard = WindowDrive(session, stop)
        guard.check_manual_keys()
        try:
            options = {} if navigation_data is None else {"data": navigation_data}
            if node is not None:
                options["node"] = node
            with FastestPlanner(actor=FixedWalker(), **options) as nav:
                run = MaterialRun(session, nav, guard, points, targets, public_host_pid)
                run.on_map = on_map

                def publish(report):
                    if on_map is not None and run.latest is not None:
                        report = dict(report, player_cm=run.latest.position)
                    on_progress(report)

                run.on_progress = publish if on_progress else None
                return harvest(points, targets, run.scan, run.visit, on_progress=run.on_progress,
                               last_confirmed=lambda: run.latest)
        finally:
            session.release_all()
