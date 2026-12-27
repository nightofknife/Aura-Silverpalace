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
from .material_grab import Grab, high_target
from .material_routes import MaterialNavigator, in_reach, positions
from .navigation_planner import FastestPlanner

NAMES = {41030001: "金枝槲寄生", 41030002: "可回收白砂", 41030003: "短效电激核心", 41030004: "小罐螺"}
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


def harvest(points, targets, scan, visit):
    first = current = scan()
    attempts, reasons = {}, {}

    def update():
        fresh = scan()
        if fresh.pawn != first.pawn:
            raise TargetRuntimeError("material_player", "角色已变化，停止本次计数。")
        return fresh

    def pending(item):
        return targets[item] == 0 or current.bag[item] - first.bag[item] < targets[item]

    while True:
        choices = [p for p in points if p.item in targets and pending(p.item)
                   and current.states[p.id] == "A" and attempts.get(p.id, 0) < 2]
        if not choices:
            break
        point = min(choices, key=lambda p: (attempts.get(p.id, 0), dist(current.position, p.xyz)))
        attempt = attempts.get(point.id, 0)
        attempts[point.id] = attempt + 1
        LOG.info("采集 %s，实例 %d，第 %d 次接近", NAMES[point.item], point.id, attempt+1)
        try:
            reasons[point.id] = visit(point, current.position, attempt)
            if reasons[point.id] in NO_STANCE:
                attempts[point.id] = 2
            before = current
            current = update()
            for _ in range(5):
                if current.states[point.id] in "CD" and current.bag[point.item] > before.bag[point.item]:
                    break
                if reasons[point.id] in NO_STANCE or reasons[point.id] == "navigation_no_route":
                    break
                sleep(.2)
                current = update()
        except TargetRuntimeError as exc:
            exc.detail["material_progress"] = {
                "target_id": point.id, "last_confirmed_gain": {
                    NAMES[k]: current.bag[k]-first.bag[k] for k in targets}}
            raise
        LOG.info("实例 %d 状态 %s，动作 %s，累计新增 %s", point.id, current.states[point.id],
                 reasons[point.id], {NAMES[k]: current.bag[k]-first.bag[k] for k in targets})

    report = {}
    for item, goal in targets.items():
        ids = [p.id for p in points if p.item == item]
        gained = current.bag[item] - first.bag[item]
        changed = [i for i in ids if first.states[i] == "A" and current.states[i] in "CD"]
        left = {i: reasons.get(i, "not_visited") for i in ids if current.states[i] == "A"}
        unknown = [i for i in ids if current.states[i] == "?"]
        locked = [i for i in ids if current.states[i] == "L"]
        ok = gained >= goal if goal else not left and not unknown and not locked and gained >= len(changed)
        report[NAMES[item]] = dict(target=goal, gained=gained, shortage=max(0, goal-gained),
                                   changed=changed, remaining=left, unknown=unknown, locked=locked, complete=ok)
    return dict(complete=all(row["complete"] for row in report.values()), materials=report)


class MaterialRun:
    def __init__(self, session, nav, guard, points, targets):
        self.session = session
        self.guard = guard
        self.points, self.targets = points, targets
        self.data = query(points)
        self.navigator = MaterialNavigator(session, nav, guard)
        self.first = None
        self.started = False

    def scan(self):
        current = observe(self.guard, self.data, self.points)
        if self.first is None:
            self.first = current
        elif current.pawn != self.first.pawn:
            raise TargetRuntimeError("material_player", "角色已变化，停止本次计数。")
        return current

    def visit(self, point, origin, attempt):
        self.guard.check_manual_keys()
        start = self.navigator.stand()
        trip, reason = self.navigator.plan(point, start)
        if not trip:
            return reason
        if not self.started:
            self.session.set_gait("run")
            self.started = True
        try:
            self.navigator.travel(trip, start)
        except TargetRuntimeError as exc:
            if exc.code not in RETRY and not (
                    exc.code in STOP_REQUIRED and exc.detail.get("input_released") is True):
                raise
            if len(exc.detail.get("submitted_link_ids", ())) != len(exc.detail.get("completed_transfers", ())):
                raise
            actual = self.navigator.stand()
            if not trip.goal.remote or not in_reach(self.scan().position, point.xyz):
                if exc.code != "navigation_no_route":
                    self.navigator.previous[point.id] = actual
                return exc.code
        # A neighbouring pickup may already have satisfied this material.
        now = self.scan()
        count = self.targets[point.item]
        if count and now.bag[point.item]-self.first.bag[point.item] >= count:
            return "quota_reached"
        if now.states[point.id] != "A":
            return "instance_changed"
        feet = self.navigator.stand()
        self.navigator.previous[point.id] = feet
        if not trip.goal.remote or not high_target(point, feet[2], self.navigator.height):
            # Pending credit is polled by harvest. A failed walk-up must
            # never be converted into a hold just because it is in range.
            return "contact_pending"
        if not in_reach(now.position, point.xyz):
            return "outside_range"
        # The route was chosen for an open line of sight. Drift on the last
        # step or a missed stop can put us on the wrong side of a pillar.
        if not self.navigator.visible(point, feet):
            return "arrival_occluded"
        return Grab(self.guard, point, now.pawn).run(self.session)


def collect(session, targets, *, navigation_data=None):
    """Use the default PC map unless the caller selects an independent navigation bundle."""
    if not targets or any(k not in NAMES or type(n) is not int or n < 0 for k, n in targets.items()):
        raise ValueError("请选择至少一种材料，数量须为非负整数。")
    points = [p for p in catalog() if p.item in targets]
    with session.target.operation(), background_movement.stop_channel(session.target) as stop:
        guard = WindowDrive(session, stop)
        guard.check_manual_keys()
        try:
            options = {} if navigation_data is None else {"data": navigation_data}
            with FastestPlanner(rollout_workers=0, **options) as nav:
                run = MaterialRun(session, nav, guard, points, targets)
                return harvest(points, targets, run.scan, run.visit)
        finally:
            session.release_all()
