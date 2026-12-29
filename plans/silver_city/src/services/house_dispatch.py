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
  if v.DispatchState==3 or (v.DispatchState==2 and v.EndDispatchTime~=v.StartDispatchTime) then
   local team=roster(v.DispatchedCharacterList)
   if id~=v.HouseID or not team or type(v.StartDispatchTime)~='number'
    or type(v.EndDispatchTime)~='number' or v.StartDispatchTime<=0
    or v.EndDispatchTime<=v.StartDispatchTime then return 'unknown' end
   local done=v.DispatchState==3 and v.EndDispatchTime<=os.time() and d:IsDispatchFinished(id)==true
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
    page = "settlement" if action == "dispatch_repeat" else "property_income"
    src = query._PAGE + f" if page~='{page}' then return 'X/page' end " + _MODEL
    src += f" if assignments()~='{raw}' then return 'X/changed' end "
    src += """
local vm=_SP.ModuleManager.CurrentModule.SubModules.RealtySystem.ViewModel
local c=vm:GetWidgetLuaObjectByUserWidget(w)
if not c or c.WidgetBP~=w or not c.bIsShow or not c.bOnControllerFadeInAnimationEndCalled then return 'wait' end
local button
"""
    if action == "dispatch_claim":
        src += """
if tostring(w.UMG_Common_Top.WBP_Common_Title.Txt_System:GetText())~='城市地产' then return 'X/title' end
local e=w.UMG_RS_Btn_Deploy
if not e or not e:IsVisible() or not e.Text_ClaimTips:IsVisible()
 or tostring(e.Text_ClaimTips:GetText())~='协助完成，可领取奖励' then return 'wait' end
button=e.Btn_Click
"""
    else:
        expected = {}
        for house, old in original.items():
            if not re.fullmatch('[1-9][0-9]{0,9}', house) or not all(
                    re.fullmatch('[1-9][0-9]{0,19}', member) for member in old["team"]):
                raise ValueError
            expected[house] = ",".join(old["team"])
        teams = ",".join(f"[{k}]='{v}'" for k, v in expected.items())
        src += " local expected={" + teams + "} " + """
if tostring(w.UMG_BattleResults_Title_Victory.Text_Title:GetText())~='协助报告'
 or tostring(w.Btn_1.Text_Info:GetText())~='一键协助' then return 'X/title' end
button=w.Btn_1.Btn_ClickArea
local snapshot=d:GetLastDispatchSnapshotConst()
local reported={}
for _,row in ipairs(c.PatrolOverviewUIDataList or {}) do
 local id=row.HouseID
 if reported[id] or not expected[id] or not row.HouseDispatchInfo
  or roster(row.HouseDispatchInfo.DispatchedCharacterList)~=expected[id] then return 'X/report' end
 reported[id]=true
end
if type(snapshot)~='table' then return 'X/roster' end
for id,v in pairs(snapshot) do
 if not reported[id] or not expected[id] or roster(v.DispatchedCharacterList or v)~=expected[id] then return 'X/roster' end
 expected[id]=nil
end
if next(expected) then return 'X/roster' end
"""
    return query.realty_button(src, click=click)


def read(task):
    raw = task.request(READ)
    try:
        return raw, parse(raw)
    except ValueError as exc:
        raise TargetRuntimeError("rewards_data", "房产派遣记录异常。") from exc
