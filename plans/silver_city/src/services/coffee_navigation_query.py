"""Coffee map entry on the existing world bridge. No direct activity jump."""
from . import dungeon_query as guide, umg_query as umg


OPEN_MAP = guide._line(guide._WORLD + """
if p then return 'X/page' end
local nav=sp.SystemFunctionController
local conf=sp.DataManager.DataTableMap.C_GameplayEntryTable[2]
local npc=sp.DataManager.DataTableMap.C_GameplayNPCTable[2]
local j,t=nav:GetSystemJumpConfig(14002)
if not conf or conf.JumpID~=14002 or conf.TagName~='UMG_IntelEntry_CoffeeMake_C'
 or loc(conf.Title)~='咖啡工坊' or not npc or npc.EntryID~=conf.ID or npc.NPCID~=105004
 or not j or j.ID~=14002 or not j.IntArgs or j.JumpTypeID~=6 or not t or t.SystemFunctionGroup~='BigMapPanel'
 or j.IntArgs[1]~=100 or j.IntArgs[2]~=30 or j.IntArgs[3]~=npc.NPCID then return 'X/target' end
if not nav:IsSystemJumpValid(14002) or not nav:IsSystemJumpUnlock(14002)
 or not nav:IsSystemJumpEnable(14002) then return 'X/locked' end
nav:ExecuteSystemJump(14002)
return 'opened'
""")

_DESTINATION = guide._BASE + """
if page.guide or page.levels then return 'X/page' end
""" + guide._MAP_SIDE + """
if a.WorldID~=100 or #selection~=1 or not pick or not tag or tag.MapID~=100
 or tag.TagType~=30 or tag.TagID~=105004 or pick.TagInfo~=tag
 or pick.TagID~=tag.TagID or pick.TagType~=tag.TagType
 or modules.MapSubModule:GetTagData(100,tag.TagType,tag.TagID)~=tag
 or side.WidgetName~='UMG_IntelligenceCenter_Game' or side.ControllerID~=a.BigMapSideMgr.OpeningControllerID
 then return 'X/target' end
local id=side.RelateTransmitID
if not side.NPCInfo or id~=109004 or side.NPCInfo.TransmitID~=id or tag.bUnlock~=true then return 'X/locked' end
""" + guide._TRAVEL_POINT + """
local paths={{'Btn_Left'}}
""" + umg._RESOLVE + """
local heading=selected.widget.TextBlock_Name
if not state(heading,selected.widget,false) or tostring(heading:GetText())~='咖啡工坊' then return 'X/title' end
local primary=find(selected.widget,paths[1])
if not primary or primary:GetClass():GetName()~='UMG_Common_Btn_Primary_Dark_C' then return 'X/button' end
local verifiedClearHit=true
local expected=hex('快速移动')
""" + umg._BUTTON_LABEL + umg._BOUNDS_ALLOW_EMPTY_POPUP

DESTINATION = guide._line(_DESTINATION + " return stamp")


def submit(stamp):
    return guide._line(_DESTINATION + " if hex(stamp)~='" + stamp.encode("ascii").hex() + """' then return 'X/changed' end
button.OnClicked:Broadcast()
return 'submitted'
""")
