"""Replay the exit from each known growth screen using the actual guarded UI queries."""
from types import SimpleNamespace

import pytest

from plans.silver_city.src.services import dungeon_query, menu_cursor, synthesize_materials_query, world_menu
from plans.silver_city.src.services.growth import service, skill_ui, ui
from test_silver_dungeon_navigation import lua_fixture
from test_silver_world_menu import _SCENE


_ROLE = """
local actor={character_id=1501,inst_id=51,level=50}
local bag={IsTempTeam=function()return false end,IsClientCharacterTeam=function()return false end,
 GetCharacterDataMap=function()return {[51]=actor} end}
modules.PlayerDetailDataModule=bag
_SP.DataManager={ConstDataTableMap={P_CharacterConstConfig={CurrencyID=1}}}
modules.CharacterIdentity={ViewModel=vm,GetIsPreviewMaxLevel=function()return false end}
modules.CharacterTalentSkill={ViewModel=vm,SubSystems={Data={_is_preview_max_level=false}}}
modules.MainMenuSubModule={ViewModel=vm}
tab=2
events={}
local function exitButton(name,fn)
 local b=node('Btn_ClickArea',nil,'SPButton')
 b.vis=0
 b.OnClicked={Broadcast=function()table.insert(events,name) fn()end}
 return {Btn_ClickArea=b}
end
function show_menu()
 panel.kind='UMG_MainMenu_V2_C'
 controller(panel,32).NowPage=1
 panel.UMG_Common_Top_OnlyClose={UMG_Common_Btn_CloseGroup=exitButton('menu',return_to_world)}
end
panel.kind='UMG_CharacterShow_Main_C'
local owner=controller(panel,8)
owner.GetSelectedTrainingTab=function()return tab end
modules.CharacterTraining={ViewModel=vm,GetCurrentCharacterData=function()return actor end,
 GetCurrentTrainingTab=function()return tab end,GetCurrentTrainingTabConfigList=function()
 return {{Tab=1,SubModuleName='CharacterIdentity',Slot='Slot_Identity',EntryFunction=1},{Tab=2}} end}
local entry=node('tab',nil,'UMG_CharacterShow_TabItem_C')
entry.Button_Click=exitButton('identity',function()tab=1 end).Btn_ClickArea
owner.TabList=node('tabs',panel)
owner.TabList.GetListItems=function()return 2 end
owner.TabList.GetEntryWidgetFromItem=function(_,i)if i==0 then return entry end end
panel.Slot_Talent=node('talent',panel)
controller(node('skills',panel.Slot_Talent),9)
panel.Slot_Identity=node('identity',panel)
local info=node('identity_info',panel.Slot_Identity,'UMG_CharacterIdentity_V2_C')
info.Text_CharLevel={GetText=function()return '50' end}
local top=node('top',panel)
top.WBP_Common_Btn_CloseGroup=node('close',top)
top.WBP_Common_Btn_CloseGroup.Btn_ClickArea=exitButton('role',function()
 if parent_menu then show_menu() else return_to_world() end
end).Btn_ClickArea
panel.UMG_Common_Top_Character=top
detail=node('detail',layer,'UMG_CharacterTalent_UpgradeUI_C')
controller(detail,10)._current_node_id=4
detail.UMG_Common_Currency_Cell={
 WBP_Common_Title={Txt_Title={GetText=function()return '角色手法' end}},
 WBP_Common_Btn_CloseGroup=exitButton('back',function()detail.vis=1 end)}
"""


@pytest.fixture
def scene(monkeypatch):
    lua, execute = lua_fixture(_SCENE + _ROLE)
    for module in (skill_ui, ui, synthesize_materials_query, world_menu):
        monkeypatch.setattr(module, "sleep", lambda _: None)

    def request(script, *, write=False, transition=None):
        result = execute(dungeon_query._line(menu_cursor.protected(script) if write else script))
        if result.startswith("X/"):
            raise ValueError(result)
        assert write or result != "sent"
        return result

    return lua, SimpleNamespace(uid="98", request=request)


@pytest.mark.parametrize("setup,expected", [
    ("", "back,identity,role"),
    ("parent_menu=true", "back,identity,role,menu"),
    ("detail.vis=1", "identity,role"),
    ("detail.vis=1 tab=1", "role"),
    ("detail.vis=1 show_menu()", "menu"),
    ("detail.vis=1 return_to_world()", ""),
])
def test_no_step_returns_without_opening_or_resending(scene, setup, expected):
    lua, reader = scene
    lua.execute(setup)
    service.return_to_world(reader)
    service.return_to_world(reader)
    assert lua.eval("table.concat(events,',')") == expected
    assert lua.eval("panel.kind") == "UMG_MainUIController_C"
    assert lua.eval("clicks") == 0


@pytest.mark.parametrize("change", ["popup()", "uid=99", "tab=3", "detail.vis=1 return_to_world() fight=true"])
def test_unconfirmed_context_is_not_dismissed(scene, change):
    lua, reader = scene
    lua.execute(change)
    with pytest.raises(ValueError):
        service.return_to_world(reader)
    assert lua.eval("#events") == 0


def test_active_level_only_plan_from_skill_detail_returns_via_parent(scene):
    lua, reader = scene
    lua.execute("parent_menu=true")
    page = service._enter_character(reader, False)
    service.return_to_world(reader, page)
    assert lua.eval("table.concat(events,',')") == "back,identity,role,menu"
    assert lua.eval("panel.kind") == "UMG_MainUIController_C"
