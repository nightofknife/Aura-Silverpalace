"""Single read-only overworld snapshot. No movement, battle queries or server requests."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import json
import math
from pathlib import Path

ATLAS = Path(__file__).resolve().parents[2] / "data/hunt-atlas/clusters.json"
MATCH_RADIUS_CM = 2000

# Only query the native counts of clusters in the static streaming set.
# The CD cache is character-specific. Empty cells and missing actors are inconclusive.
READ = """
local nm=sp.ModuleManager.CurrentModule.SubModules.NPCMonster
local ss=nm and nm.bIsActive and nm.SubSystems
local sm=ss and ss.NPCMonsterManager
local stream=sm and sm.CachedStaticClusterStreamingList
local cd=ss and ss.NPCMonster_ServerData and ss.NPCMonster_ServerData.MonsterListInCD
local mm=sp.GetSPGameSystem(UE.UNPCMonsterManager.StaticClass())
local dt=sp.DataManager.DataTableMap
local actor=gs.GetPlayerCharacter(ctx,0)
if not actor or not mm or type(stream)~='table' or type(cd)~='table'
 or not dt.P_PatrolMonsterClusterTable then return 'X/world' end
local v=actor:K2_GetActorLocation()
local out={string.format('P,%.2f,%.2f,%.2f',v.X,v.Y,v.Z)}
local n=0
for _,row in ipairs({ROWS}) do
 local k=row[1]
 local c=dt.P_PatrolMonsterClusterTable[k]
 if not c or c.BlockID~=row[2] or c.RefreshConfigId~=row[3] or c.BattleFieldID~=row[4]
 or c.Time~=row[5] or c.Weather~=row[6] then return 'X/catalog' end
 if cd[k]==true then out[#out+1]='D,'..k end
 if stream[k]==true then
  n=n+1
  if n>64 then return 'X/overflow' end
  local a,b=mm:GetMonsterCountByClusterID(k)
  if type(a)~='number' or type(b)~='number' then return 'X/count' end
  out[#out+1]=table.concat({'S',k,a,b},',')
 end
end
local list=mm:GetCurrentMonsterList()
if not list or list:Length()>128 then return 'X/actors' end
for i=1,list:Length() do
 local id=list:Get(i)
 if type(id)=='number' and mm:IsNPCValid(id) then
  local p=mm:GetNPCLocation(id)
  local t=mm:TryGetBattleMonsterIDFromNPCID(id)
  if p and type(t)=='number' then
   local rot=mm:GetNPCRotation(id)
   local yaw=rot and rot.Yaw
   local ok,alert=pcall(nm.GetNPCAlertValue,nm,id)
   local suffix=type(yaw)=='number' and string.format(',%.3f',yaw) or ',?'
   suffix=suffix..(ok and type(alert)=='number' and string.format(',%.6f',alert) or ',?')
   out[#out+1]=string.format('A,%d,%d,%.2f,%.2f,%.2f',id,t,p.X,p.Y,p.Z)..suffix
  end
 end
end
return table.concat(out,'|')
"""


def catalog():
    return {int(k): v for k, v in json.loads(ATLAS.read_text("utf8")).items()}


def query(atlas):
    from .pin_unlock_query import _PLAYER

    rows = []
    for key, v in atlas.items():
        vals = (key, v["block"], v["refresh"], v["battle"], v["time"], v["weather"])
        if any(type(x) is not int or x < 0 for x in vals):
            raise ValueError("无效的怪组配置")
        rows.append("{" + ",".join(map(str, vals)) + "}")
    script = _PLAYER + READ.replace("ROWS", ",".join(rows))
    data = ("E 850 " + " ".join(script.splitlines()) + "\n").encode()
    if len(data) > 32768:
        raise ValueError("怪组配置超出查询上限")
    return data


def xyz(fields):
    point = list(map(float, fields))
    if len(point) != 3 or not all(map(math.isfinite, point)):
        raise ValueError("位置无效")
    return point


def decode(raw, atlas):
    if not isinstance(raw, str) or not raw.startswith("P,"):
        raise ValueError(f"当前无法确认大世界状态或配置已更新，停止查询 ({str(raw)[:32]})")
    header, *records = raw.split("|")
    player = xyz(header.split(",")[1:])
    cd, streams, actors = set(), {}, {}
    for line in records:
        kind, key, *fields = line.split(",")
        k = int(key)
        if kind == "A" and k not in actors:
            if len(fields) not in (4, 5, 6):
                raise ValueError("怪物位置字段异常")
            actors[k] = dict(id=k, monster=int(fields[0]), xyz_cm=xyz(fields[1:4]))
            for name, raw_value in zip(("yaw_deg", "alert_value"), fields[4:]):
                if raw_value != "?":
                    value = float(raw_value)
                    if not math.isfinite(value):
                        raise ValueError("怪物朝向或警戒值无效")
                    actors[k][name] = value
        elif kind == "D" and k in atlas and k not in cd and not fields:
            cd.add(k)
        elif kind == "S" and k in atlas and k not in streams:
            count, total = map(int, fields)
            if not 0 <= count <= total <= 128:
                raise ValueError("数量变化，无法判读")
            streams[k] = (count, total)
        else:
            raise ValueError("重复或无效的状态记录")

    # Proximity only corroborates the per-cluster counter. Never assign by nearest
    # if multiple streamed groups have the same type inside the search window.
    for actor in actors.values():
        matches = []
        for k in streams:
            v = atlas[k]
            pos, ref = actor["xyz_cm"], v["xyz_cm"]
            if (v["world"] == 100 and actor["monster"] in v["roster"]
                    and abs(pos[2] - ref[2]) <= 400 and math.dist(pos, ref) <= MATCH_RADIUS_CM):
                matches.append(k)
        actor["candidates"] = matches
    results = []
    for k, v in atlas.items():
        count, total = streams.get(k, (None, None))
        matched = [a for a in actors.values() if a["candidates"] == [k]]
        state = "未加载"
        if k in cd:
            state = "冷却中"
            if matched or count:
                state = "信号冲突"
        elif v["world"] != 100:
            state = "其他场景"
        elif k in streams:
            state = "已加载未确认"
            if count and matched and len(matched) <= count and not (
                    Counter(a["monster"] for a in matched) - Counter(v["roster"])):
                state = "现场有怪"
            elif matched:
                state = "信号冲突"
        results.append(dict(cluster=k, state=state, cd=k in cd, streamed=k in streams,
                            counts=[count, total], matched=[a["id"] for a in matched],
                            observed=[a["monster"] for a in matched] if state == "现场有怪" else [],
                            zone=v["zone"], material=v["material"], names=v["names"],
                            distance_m=round(math.dist(player, v["xyz_cm"]) / 100, 1)
                            if v["world"] == 100 else None))
    return dict(player_cm=player, actors=list(actors.values()), clusters=results)


def snapshot(pid, atlas):
    from .bridge_io import exchange

    reply = exchange(pid, query(atlas), operation="hunt_status", kind="hunt",
                     mutating=False, timeout_ms=2000)
    if reply.get("ok") is not True:
        raise RuntimeError("只读请求未完成，不重试")
    return dict(at=datetime.now().astimezone().isoformat(timespec="seconds"),
                **decode(reply.get("result"), atlas))
