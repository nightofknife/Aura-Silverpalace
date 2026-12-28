"""Read house assignments independently from the passive realty income timer."""
import re

from . import dungeon_query, reward_query as query
from ....aura_base.src.platform.contracts import TargetRuntimeError


_MODEL = """
local d=_SP.ModuleManager.CurrentModule.SubModules.House.SubSystems.HouseDispatch
local function roster(list)
 if type(list)~='table' then return end
 local ids={}
 for index,value in pairs(list) do
  local id=type(value)=='table' and (value.CharacterInstID or value.inst_id) or value
  if type(index)~='number' or index<1 or index>#list or index%1~=0
   or not tostring(id):match('^[1-9]%d*$') then return end
  ids[index]=tostring(id)
 end
 if #ids==0 or #ids>16 then return end
 return table.concat(ids,',')
end
local function assignments()
 if not d or type(d.GatAllDispatchInfoConst)~='function' then return 'unknown' end
 local rows={}
 for id,v in pairs(d:GatAllDispatchInfoConst()) do
  if v.DispatchState==3 then
   local team=roster(v.DispatchedCharacterList)
   if id~=v.HouseID or not team or type(v.StartDispatchTime)~='number'
    or type(v.EndDispatchTime)~='number' or v.StartDispatchTime<=0
    or v.EndDispatchTime<=v.StartDispatchTime then return 'unknown' end
   local done=v.EndDispatchTime<=os.time() and d:IsDispatchFinished(id)==true
   rows[#rows+1]=table.concat({id,v.StartDispatchTime,v.EndDispatchTime,done and 1 or 0,team},':')
  elseif v.DispatchState~=1 and v.DispatchState~=2 then return 'unknown' end
 end
 table.sort(rows)
 return table.concat(rows,'|')
end
"""
READ = dungeon_query._line(_MODEL + " return assignments()")


def parse(raw):
    if raw == "unknown":
        return None
    result = {}
    for row in raw.split("|") if raw else ():
        if not re.fullmatch(r"[1-9][0-9]{0,9}:[0-9]{1,10}:[0-9]{1,10}:[01]:[1-9][0-9]{0,19}(?:,[1-9][0-9]{0,19}){0,15}", row):
            raise ValueError
        house, start, end, done, members = row.split(":")
        team = members.split(",")
        if house in result or len(set(team)) != len(team) or not 0 < int(start) < int(end):
            raise ValueError
        result[house] = dict(start=int(start), end=int(end), done=done == "1", team=team)
    return result


def finished(rows):
    return {k: v for k, v in rows.items() if v["done"]}


def renewed(original, current):
    return all(k in current and not current[k]["done"] and current[k]["team"] == old["team"]
               and current[k]["start"] >= old["end"] for k, old in original.items())


def button(action, raw, original, *, click=False):
    rows = parse(raw)
    if not original or rows is None or len(raw) > 4096:
        raise ValueError
    if action == "dispatch_claim":
        if finished(rows) != original:
            raise ValueError
    elif action == "dispatch_repeat":
        if finished(rows) or original.keys() & rows.keys():
            raise ValueError
    else:
        raise ValueError
    src = query._PAGE + " if page~='property_income' then return 'X/page' end " + _MODEL
    src += f" local action='{action}' if assignments()~='{raw}' then return 'X/changed' end "
    src += """
if tostring(w.UMG_Common_Top.WBP_Common_Title.Txt_System:GetText())~='城市地产' then return 'X/title' end
"""
    if action == "dispatch_repeat":
        expected = {}
        for house, old in original.items():
            if not re.fullmatch('[1-9][0-9]{0,9}', house) or not all(
                    re.fullmatch('[1-9][0-9]{0,19}', member) for member in old["team"]):
                raise ValueError
            expected[house] = ",".join(old["team"])
        teams = ",".join(f"[{k}]='{v}'" for k, v in expected.items())
        src += " local expected={" + teams + "} " + """
local snapshot=d:GetLastDispatchSnapshotConst()
if type(snapshot)~='table' then return 'X/roster' end
for id,v in pairs(snapshot) do
 if not expected[id] or roster(v.DispatchedCharacterList or v)~=expected[id] then return 'X/roster' end
 expected[id]=nil
end
if next(expected) then return 'X/roster' end
"""
    event = " button.OnClicked:Broadcast() return 'sent'" if click else " return 'ready'"
    return dungeon_query._line(src + query._FIND + event)


def read(task):
    raw = task.request(READ)
    try:
        return raw, parse(raw)
    except ValueError as exc:
        raise TargetRuntimeError("rewards_data", "房产派遣记录异常。") from exc
