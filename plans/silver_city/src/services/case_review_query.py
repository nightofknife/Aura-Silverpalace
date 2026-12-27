"""Direct-entry Case Review panels, deliberately separate from paid world training."""
from . import daily_preparation_query as training, dungeon_query as guide, umg_query as umg

REVIEWS = {20202: "永恒与瞬息", 20201: "告别与焚毁"}
TAB = 7
COST = 60
CATEGORY = "重案回顾"
PAID_GROUP = 20201
PAID_STAGE = REVIEWS[PAID_GROUP]
WEEKLY_MAX = 3
DEFAULT_TIER = 2


def _stage(group):
    if type(group) is not int or group not in REVIEWS:
        raise ValueError("Unknown Case Review")
    return f"local gid,tab,name,price={group},{TAB},'{REVIEWS[group]}',{COST} "


_READY = """
local assist=sp.GetSPGameSystem(UE.USPAdaptiveDifficultySystem.StaticClass())
if not assist or assist:IsOffensiveAssistEnabled()~=false or assist:IsDefenseAssistEnabled()~=false
 then return 'X/assist' end
if rep:GetDungeonTabIDByGroupID(gid)~=tab or not rep:IsDungeonGroupUnlock(gid)
 or rep:IsWorldDungeonUnlock(gid)~=true then return 'X/locked' end
local info=rep:GetWorldDungeonInfo(gid)
if info and info.bPendingAward then return 'X/pending' end
local balance=modules.PlayerDetailDataModule:GetItemCount(770003)
if type(balance)~='number' or balance<0 then return 'X/energy' end
"""


def inspect(group):
    return guide._line(_stage(group) + "local owner=nil " + guide._BASE + _READY + training._PANEL + """
if not s.DungeonListData or #s.DungeonListData==0 then return 'wait' end
local function val(fn)
 local ok,value=pcall(fn)
 if ok and (type(value)=='string' or type(value)=='number' or type(value)=='boolean') then
  return (tostring(value):gsub('[|\\r\\n]',' '))
 end
 return '-'
end
local right=w.UMG_Dungeon_Right
local res={'case',a.ControllerID,gid,balance,val(function()return a.CurLvWidgetIndex end),
 val(function()return s:GetCurDungeonID() end),val(function()return s:GetCurDungeonContinuousTimes() end),
 val(function()return s:GetCurTypeVitalityCost() end),val(function()return tostring(right.TextTitle:GetText())end),
 val(function()return tostring(right.UMG_Common_CurrencyCost.Text_Cost:GetText())end)}
for i,t in ipairs(s.DungeonListData) do
 if i>6 or t[2]~=i or t[1]~=gid*10+i then return 'X/level' end
 local unlocked=s:IsDungeonUnLock(t[1])
 if type(unlocked)~='boolean' then return 'wait' end
 res[#res+1]=t[1]..','..(unlocked and 1 or 0)
end
return table.concat(res,'|')
""")


def choose(group, tier, owner, *, enter=False):
    if type(tier) is not int or not 1 <= tier <= len(training.TIERS):
        raise ValueError("Unknown Case Review difficulty")
    head = (_stage(group) + f"local difficulty,tierLabel={tier},'{training.TIERS[tier-1]}' "
            + "local owner=" + guide._id(owner) + " ")
    src = head + guide._BASE + _READY + training._LEVELS
    if not enter:
        return guide._line(src + """
if selectedTier then return 'X/changed' end
local button=entry.Btn
""" + umg._BOUNDS_ALLOW_EMPTY_POPUP + " button.OnClicked:Broadcast() return 'picked'")
    return guide._line(src + " if not selectedTier then return 'X/changed' end "
                       + training._SELECTED + " button.OnClicked:Broadcast() return 'entered'")


# Bind a new session after a map change. This is observation only and cannot start a challenge.
SESSION = guide._line("""
local modules=_SP.ModuleManager.CurrentModule.SubModules
local world=modules.WorldDungeonGameplayModule
local current=world and world:GetCurrentActiveGameplaySystem()
local out={'session',modules.PlayerDetailDataModule:GetItemCount(770003),
 tostring(current and current.SubSystemName or '-'),tostring(current and current.CurrentDungeonID or '-')}
return table.concat(out,'|')
""")
