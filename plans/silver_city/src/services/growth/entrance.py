"""Visit a skill dungeon entrance when the activity is unlocked but its world marker isn't."""
from math import dist
from time import monotonic, sleep

from ..daily_preparation_query import TRAINING
from ..fast_travel import FastTravelOptions
from .reader import check
from .resources import _availability, _session, _world


def marker(reader, group, *, entrance=None):
    already_open = entrance is not None
    check(type(group) is int and group in TRAINING and (already_open or group in range(20301, 20307)),
          "不支持此关卡的入口探访")
    check(reader.uid.isdecimal())
    stage = TRAINING[group]
    required = ("row.State~=2 or d:IsWorldDungeonUnlock(group)~=true" if already_open
                else "row.State~=1 or d:IsWorldDungeonUnlock(group)~=false")
    destination = "local v=p.Position return table.concat({p.ID,v.x,v.y,v.z},',')"
    if already_open:
        point, tag = entrance
        check(all(type(n) is int and n > 0 for n in entrance))
        destination = f"local point,tagID={point},{tag} " + """
if p.ID~=point then return 'unavailable' end
local tag=mods.MapSubModule:GetTagData(100,8,tagID) or mods.MapSubModule:GetTagData(100,9,tagID)
if not tag or tag.TagID~=tagID or tag.MapID~=100 or tag.SubRegionID~=p.MapID
 or tag.bUnlock~=true or (tag.TagType~=8 and tag.TagType~=9)
 or not tag.LocationX or not tag.LocationY or not tag.LocationZ then return 'unavailable' end
return table.concat({p.ID,tag.LocationX,tag.LocationY,tag.LocationZ},',')
"""
    raw = reader.request(f"local group,account,expected={group},'{reader.uid}','{stage.name}' " + """
local sp=_SP
local mods=sp.ModuleManager.CurrentModule.SubModules
local d=mods.RepeatableDungeonSystem
local dt=sp.DataManager.DataTableMap
local row=d:GetWorldDungeonInfo(group)
if tostring(sp.NetWork:GetPlayerUID())~=account or not row or row.ID~=group
 or row.bPendingAward~=false then return 'X/account_or_reward' end
if """ + required + f""" or d:IsDungeonGroupUnlock(group)~=true
 or d:GetDungeonTabIDByGroupID(group)~={stage.tab} then return 'unavailable' end
""" + """
local cfg=dt.P_RepeatableDungeonsGroupTable[group]
local ui=dt.C_RepeatableDungeonsGroupTable[group]
if not cfg or cfg.ID~=group or not ui or ui.ID~=group
 or tostring(sp.LocalizeUtil.GetLocalizeText(ui.DungeonGroupName))~=expected then return 'X/group' end
local lm=mods.LocationPointModule
local p=lm.SubSystems.TeleportPoint.TeleportPointInstTable[cfg.TeleportPointID]
if not p or p.ID~=cfg.TeleportPointID or p.Type~=106 or p.TemplateID~=241406002 or p.POITaskID~=0
 or p.MapID//1000000000~=100 or not p.Position then return 'unavailable' end
""" + destination)
    if raw == "unavailable":
        return None
    pin, *xyz = raw.split(",")
    pos = tuple(map(float, xyz))
    check(len(pos) == 3 and all(abs(n) < 10**7 for n in pos) and int(pin) > 0, "历练入口位置异常")
    return int(pin), pos


def nearby_options(reader, group):
    # Map marker, not the free teleport spawn. The first verified 20101
    # destination is also known across sessions. Revalidate both IDs live.
    pair = getattr(reader, "training_entrances", {}).get(group)
    if pair is None and group == 20101:
        pair = (1112463, 104115)
    if pair is not None:
        current = marker(reader, group, entrance=pair)
        if current:
            return dict(entrance_marker=current[1])
    return {}


def route(nav, start, goal, pins, check_keys):
    """Compare walking with free unlocked pins. Require a complete V9 preview."""
    from ..material_routes import _options

    travel = FastTravelOptions()
    starts = [(None, start)] + [(p["id"], p["feet_cm"]) for p in pins
                               if p["unlocked"] is True and p["surface"] is not None and p["feet_cm"]]
    best = None
    for pin, origin in sorted(starts, key=lambda pair: dist(pair[1], goal)):
        check_keys()
        extra = travel.seconds + travel.min_saving if pin else 0
        if best and dist(origin, goal)/710 + extra >= best["score"]:
            continue
        path = nav.preview(origin, goal, **_options(("SMRapidAscent", "SMRapidDescent")))
        if path.get("status") != "ok" or path.get("preview") is not True:
            continue
        seconds = path.get("estimated_seconds")
        links = path.get("links") or []
        if (type(seconds) not in (int, float) or not 0 <= seconds <= 240
                or any(v.partition("|")[0] not in ("SMRapidAscent", "SMRapidDescent") for v in links)):
            continue
        score = seconds + extra
        if not best or score < best["score"]:
            best = dict(pin=pin, score=score, links=links)
    return best


def visit(run, group):
    from ..background_movement import stop_channel
    from ..drive_input import WindowDrive
    from ..fixed_walker import FixedWalker
    from ..material_movement import MaterialMovement
    from ..material_routes import MaterialNavigator
    from ..navigation_planner import FastestPlanner

    reader = run.reader
    _world(reader)
    spot = marker(reader, group)
    if not spot:
        return False
    marker_id, pos = spot
    attempt = run.details["entrance"] = dict(group_id=group, marker=marker_id, unlocked=False)
    with _session(run.config, reader) as session, stop_channel(session.target) as stop:
        guard = WindowDrive(session, stop)
        guard.check_manual_keys()
        movement = MaterialMovement(session, guard)
        with FastestPlanner(actor=FixedWalker(), rollout_workers=0) as nav:
            location = nav.locate(pos)
            if location.get("status") != "ok" or dist(location["feet_cm"], pos) > 150:
                return False
            goal = location["feet_cm"]
            navigator = MaterialNavigator(movement, nav, guard)
            start = navigator.stand()
            pins = movement.fast_travel_points(nav)
            check(pins["ready"] and pins["map_id"] == "SP_OW_Main" and pins["generation"] == reader.generation,
                  "未确认大世界传送点")
            path = route(nav, start, goal, pins["points"], guard.check_manual_keys)
            if not path:
                return False
            attempt.update(path)
            _world(reader)
            check(marker(reader, group) == spot, "历练入口已变化")
            if path["pin"]:
                movement.fast_travel(nav, path["pin"])
                sleep(1.5)
                _world(reader)
            if _availability(reader, [group])[1][group] != "ready":
                navigator._walk(tuple(goal), tuple(path["links"]))
    # No interaction dispatch here. Only a real unlock allows the paid task.
    _world(reader)
    until = monotonic() + 4
    while True:
        _, states = _availability(reader, [group])
        if states[group] == "ready":
            attempt["unlocked"] = True
            return True
        if states[group] == "pending" or monotonic() >= until:
            return False
        sleep(.3)
