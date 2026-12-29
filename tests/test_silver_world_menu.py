"""Exercise the actual menu queries against a local Lua HUD. No game input."""
from itertools import count
from types import SimpleNamespace

import pytest

from plans.silver_city.src.services import world_menu as menu
from plans.silver_city.src.services.dungeon_query import _line
from test_silver_dungeon_navigation import lua_fixture


_SCENE = """
panel.kind='UMG_MainUIController_C'
uid=98
_SP.NetWork={GetPlayerUID=function()return uid end}
UE.EWorldState={EWS_Normal=1,EWS_Fight=2}
UE.ELogicKey={LK_Key_C=24}
_SP.WorldStateSystem={GetCurrentWorldState=function()return 1 end}
UE.UGameplayStatics.GetPlayerController=function()
 return {bShowMouseCursor=false,IsMoveInputIgnored=function()return false end}
end
local facade={StaticClass=function()return 1 end}
UE.USPCharacterInfoFacade=facade
UE.USPEnterExitBattleSystem=facade
fight=false
_SP.GetSPGameSystem=function() return {
 GetIsInFight=function()return fight end,IsInBattleProcess=function()return false end,
 IsRoleTransitioning=function()return false end,GetCurrentCharacterPawnID=function()return true,1001 end,
 GetCharacterHealthInfo=function()return true,300 end} end
mapping={CharacterGallery=24}
modules.InputSystem={GetCurrentInputState=function()return 1 end,
 SubSystems={InputSystem={ActionNameToLogicKeyByInputStateMap={mapping}}}}
modules.CommonUISubModule={ViewModel=vm}
local holder=node('A6_NavBar',panel)
local nav=node('nav',holder,'UMG_ActivityButtonList_2K_C')
nav.Btn_Toggle=node('toggle',nav)
local toggle=node('Button',nav.Btn_Toggle,'Button')
toggle.vis=0
local owner=controller(nav,5)
entry={JumpID=11201,IconName='icon_hud_lukou_juese',OperationText='<RickTextImage_Input Key="CharacterGallery"/>'}
owner.FoldEnableButtons={{JumpID=11101},entry}
local entries=owner.FoldEnableButtons
function populate(ready)owner.FoldEnableButtons=ready and entries or {} end
list=node('list',nav)
nav.UniFallView_Expand=list
list.vis=1
toggles=0
toggle.OnClicked={Broadcast=function()
 toggles=toggles+1
 list.vis=list.vis==1 and 0 or 1
end}
function list:GetListItems()return #owner.FoldEnableButtons end
row=node('row',list,'UMG_Activity_Button_2K_C')
function list:GetEntryWidgetFromItem(i)if i==1 then return row end end
row.Button=node('Button',row,'Button')
row.Button.vis=0
row.Button.OnClicked={Broadcast=function()
 clicks=clicks+1
 panel.kind='UMG_CharacterShow_Main_C'
end}
keyText='<img id="C"/>'
row.UMG_InputPrompt={Txt_Key={GetText=function()return keyText end}}
function return_to_world()panel.kind='UMG_MainUIController_C' end
"""


@pytest.fixture
def scene(monkeypatch):
    lua, execute = lua_fixture(_SCENE)
    monkeypatch.setattr(menu, "sleep", lambda _: None)
    monkeypatch.setattr(menu, "monotonic", count(0, .125).__next__)

    def request(query, *, write=False, transition=None):
        result = execute(_line(query))
        if result.startswith("X/"):
            raise ValueError(result)
        assert write or result != "sent"
        return result

    return lua, menu.WorldMenu(SimpleNamespace(uid="98", request=request), menu.CHARACTER)


@pytest.mark.parametrize("expanded", [True, False])
def test_return_restores_original_menu(scene, expanded):
    lua, route = scene
    if expanded:
        lua.execute("list.vis=0")
    route.enter()
    assert lua.globals().clicks == 1
    lua.execute("return_to_world()")
    route.returned()
    assert lua.globals().toggles == (0 if expanded else 2)
    assert route._status() == ("expanded" if expanded else "collapsed")


def test_already_on_role_screen(scene):
    lua, route = scene
    lua.execute("panel.kind='UMG_CharacterShow_Main_C'")
    route.enter()
    assert route.origin is None and lua.globals().clicks == lua.globals().toggles == 0


@pytest.mark.parametrize("permanent", [False, True])
def test_unfocused_shortcut_can_refold_before_first_row_is_ready(scene, permanent):
    lua, route = scene
    original = route.reader.request
    attempts = []
    def request(script, **kwargs):
        if "local op='expand_open'" in script:
            attempts.append(script)
            if permanent or len(attempts)==1:
                # The list folded again before its shortcut dispatched.
                return "wait"
        return original(script, **kwargs)
    route.reader.request = request
    if permanent:
        with pytest.raises(menu.ShortcutUnavailable, match="collapsed"):
            route.enter()
    else:
        route.enter()
    assert len(attempts) == (4 if permanent else 2) and lua.globals().clicks == int(not permanent)


@pytest.mark.parametrize("expanded", [False, True])
def test_refold_while_waiting_for_prompt_on_visible_row(scene, expanded):
    lua, route = scene
    if expanded:
        lua.execute("list.vis=0")
    lua.execute("""
    label=row.UMG_InputPrompt.Txt_Key
    row.UMG_InputPrompt.Txt_Key=nil
    """)
    original = route.reader.request
    states = []

    def request(script, **kwargs):
        result = original(script, **kwargs)
        if "local op='inspect'" in script:
            states.append(result)
            if len(states) == 1:
                lua.execute("row.UMG_InputPrompt.Txt_Key=label keyText='B'")
            elif len(states) == 2:
                lua.execute('list.vis=1 keyText=\'<img id="C"/>\'')
        return result

    route.reader.request = request
    route.enter()
    assert states[:3] == ["prompt_pending", "prompt_pending", "collapsed"]
    assert lua.globals().clicks == 1 and lua.globals().toggles == 2 - int(expanded)


def test_persistent_wrong_label_never_clicks_or_accepts_row(scene):
    lua, route = scene
    lua.execute("keyText='B'")
    with pytest.raises(menu.ShortcutUnavailable, match="prompt_pending"):
        route.enter()
    assert lua.globals().clicks == 0 and lua.globals().toggles == 1


def test_empty_list_populates_only_after_last_expansion(scene):
    lua, route = scene
    original = route.reader.request
    lua.execute("populate(false)")

    def request(script, **kwargs):
        result = original(script, **kwargs)
        if "local op='expand_open'" in script:
            assert result == "wait"
            if lua.globals().toggles < 4:
                lua.execute("list.vis=1")
            else:
                lua.execute("populate(true)")
        return result

    route.reader.request = request
    route.enter()
    assert lua.globals().toggles == 4 and lua.globals().clicks == 1


@pytest.mark.parametrize("permanent", [False, True])
def test_hud_probe_may_lose_read_frames_before_first_input(scene, permanent):
    lua, route = scene
    original = route.reader.request
    probes = []

    def request(script, **kwargs):
        if "local op='status'" in script:
            assert not kwargs.get("write")
            probes.append(script)
            if permanent or len(probes) < 3:
                raise menu.ReadUnavailable("读取缺帧")
        return original(script, **kwargs)

    route.reader.request = request
    if permanent:
        with pytest.raises(menu.ShortcutUnavailable):
            route.enter()
        assert lua.globals().toggles == lua.globals().clicks == 0
    else:
        route.enter()
        assert len(probes) == 3 and lua.globals().clicks == 1


@pytest.mark.parametrize("lost", [False, True])
def test_no_defer_or_second_click_if_destination_result_unknown(scene, lost):
    lua, route = scene
    original = route.reader.request

    def request(script, **kwargs):
        result = original(script, **kwargs)
        if result == "sent":
            if lost:
                raise ValueError("未收到写入回执")
            lua.execute("return_to_world()")
        return result

    route.reader.request = request
    with pytest.raises(ValueError) as error:
        route.enter()
    assert not isinstance(error.value, menu.ShortcutUnavailable)
    assert lua.globals().clicks == 1


@pytest.mark.parametrize("change", [
    "popup()", "fight=true", "uid=99", "mapping.CharacterGallery=17", "entry.JumpID=11801",
    "entry.IconName='other'", "entry.OperationText='OpenTeam'", "row.Button.disabled=true",
    "keyText='B'", "_SP.UIManager.bErrorPanelShow=true",
])
def test_no_click_when_shortcut_or_context_changes(scene, change):
    lua, route = scene
    lua.execute("list.vis=0")
    assert route._wait("local op='inspect' " + menu._HUD, ("ready",)) == "ready"
    lua.execute(change)
    with pytest.raises(ValueError):
        route._send("open")
    assert lua.globals().clicks == lua.globals().toggles == 0
