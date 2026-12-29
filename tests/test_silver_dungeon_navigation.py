"""Offline coverage of the guide, direct selection and verified map travel."""
from contextlib import nullcontext
from dataclasses import replace
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml

from packages.aura_core.scheduler.validation import InputValidator
from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import dungeon_navigation as nav, dungeon_query as query


GUARD = nav.Dungeon(4, 20302, "手法积累", "护卫的刚韧", True, True)
ROW = f"4,20302,{GUARD.category.encode().hex()},{GUARD.name.encode().hex()},1,1"
CATALOG = "catalog|9|" + ROW
STAMP = "map|11|12|104115|1112463|10.0000|20.0000|30.0000|325.0000|20.0000|130.0000"


def test_task_accepts_list_mode_name_and_id():
    path = Path(__file__).resolve().parents[1] / "plans/silver_city/tasks/dungeon_navigation.yaml"
    task = yaml.safe_load(path.read_text(encoding="utf8"))
    for args in ({}, {"target": GUARD.name}, {"target": "20302"}):
        ok, values = InputValidator(None).validate_inputs_against_meta(task["meta"]["inputs"], args)
        assert ok and values == {"target": args.get("target", "")}


def test_exact_name_or_id_and_ambiguity():
    assert nav.parse_catalog(CATALOG) == (9, [GUARD])
    entries = [GUARD, replace(GUARD, group_id=20303)]
    assert nav.choose(entries, "20302") == GUARD
    with pytest.raises(TargetRuntimeError, match="重名"):
        nav.choose(entries, GUARD.name)
    with pytest.raises(TargetRuntimeError, match="完整名称"):
        nav.choose(entries, "护卫")


@pytest.mark.parametrize("bad", ["catalog|9", CATALOG + "|" + ROW, CATALOG[:-1] + "2",
                                  "catalog|9|4,20302,ff,61,1,1", CATALOG.replace("20302", "-1")])
def test_reject_partial_catalog(bad):
    with pytest.raises(ValueError):
        nav.parse_catalog(bad)


def frame(x=10, *, stationary=True, generation=3):
    return dict(quality="ready", pose=dict(feet_xyz_cm=[x, 20, 32]), stationary=stationary,
                world=dict(map_id="SP_OW_Main"), support=dict(grounded=True, falling=False),
                sample=dict(source="live", center_source="player", read_ms=10, game_time_s=100,
                            generation=generation),
                control=dict(context="world", can_move=True, can_look=True, local_pawn=True,
                             player_controlled=True, paused=False, cursor_visible=False),
                interaction=dict(evidence=dict(normal=True, busy=False)))


@pytest.fixture
def game(monkeypatch):
    monkeypatch.setattr(nav, "open_training", lambda *_: nullcontext())
    session = Mock()
    t = session.target
    t.binding = SimpleNamespace(pid=19, hwnd=33)
    t.operation.side_effect = nullcontext
    t.is_foreground.return_value = t.is_minimized.return_value = False
    session.motion_sampler.return_value.stream.return_value = [frame(), frame(), frame()]
    session.writes = []
    session.responses = dict(start="world", guide="guide|7", open="opened", catalog=CATALOG,
                             category="selected", card="ready", scroll="scrolled", go="going",
                             destination=STAMP, submit="submitted", land="world")

    def exchange(pid, data, *, operation, kind, mutating, timeout_ms):
        assert pid == 19 and kind == "dungeon"
        assert data.count(b"\n") == 1 and len(data) <= 32768
        if operation == "status":
            return dict(ok=True, pid=pid, generation=3, payload=dict(id="silver_city"))
        step = operation.removeprefix("dungeon_")
        if step == "cursor":
            assert mutating and data == query.MENU_CURSOR
            return dict(ok=True, result="menu" if session.key_down.called else "world")
        if mutating:
            session.writes.append(step)
        else:
            assert not any(x in data for x in [b"Broadcast", b"JumpToTabUseIndex", b"SelectTabByID", b"SetScrollOffset"])
        result = session.responses[step]
        if isinstance(result, list):
            result = result.pop(0)
        return dict(ok=True, result=result)

    monkeypatch.setattr(nav.bridge_io, "exchange", exchange)
    monkeypatch.setattr(nav, "sleep", lambda _: None)
    monkeypatch.setattr(nav, "monotonic", count(0, .015).__next__)
    return session


@pytest.mark.parametrize("foreground", [False, True])
def test_blank_target_lists_and_stops(game, foreground):
    game.target.is_foreground.return_value = foreground
    game.key_down.side_effect = lambda _: setattr(game.target.is_foreground, "return_value", not foreground)
    game.responses.update(guide=["world", "wait", "guide|7"], catalog=["wait", CATALOG])
    result = nav.navigate_dungeon(game)
    assert result["status"] == "catalog" and result["entries"][0]["group_id"] == 20302
    game.key_down.assert_called_once_with("f2")
    game.key_up.assert_called_once_with("f2")
    assert game.writes == ["open"]


@pytest.mark.parametrize("flags,code", [("0,1", "dungeon_locked"), ("1,0", "dungeon_world_locked")])
def test_unavailable_entry_never_opens_map(game, flags, code):
    game.responses.update(start="book|7", catalog=CATALOG[:-3] + flags)
    with pytest.raises(TargetRuntimeError) as exc:
        nav.navigate_dungeon(game, GUARD.name)
    assert exc.value.code == code
    game.key_down.assert_not_called()
    assert not game.writes


def test_scroll_to_card_then_stop_at_direct_selection(game):
    game.responses.update(start="book|7", card=["wait", "scroll", "scroll", "ready"], destination="levels")
    assert nav.navigate_dungeon(game, 20302)["status"] == "level_select"
    assert game.writes == ["category", "scroll", "go"]
    game.key_down.assert_not_called()
    game.motion_sampler.assert_not_called()


def test_landing_waits_for_stable_world_and_never_repeats_a_click(game):
    game.responses.update(card=["wait", "ready"], destination=["wait", "X/disabled", STAMP])
    game.motion_sampler.return_value.stream.return_value = [
        frame(10000), frame(10000), frame(stationary=False), frame(), frame(), frame(11)]
    result = nav.navigate_dungeon(game, " 护卫的刚韧 ")
    assert (result["status"], result["error_xy_cm"], result["delta_z_cm"]) == ("landed", 1, 2)
    assert result["marker_cm"] == (325, 20, 130)
    assert game.writes == ["open", "category", "go", "submit"]
    game.key_down.assert_called_once_with("f2")
    game.key_up.assert_called_once_with("f2")


@pytest.mark.parametrize("frames", [[frame(), frame()], [frame(400)] * 3, [frame(generation=4)]])
def test_never_assume_landing(game, frames):
    game.motion_sampler.return_value.stream.return_value = frames
    with pytest.raises(TargetRuntimeError) as exc:
        nav.navigate_dungeon(game, "20302")
    assert exc.value.detail["submitted"] and game.writes.count("submit") == 1


@pytest.mark.parametrize("step,value", [("go", None), ("destination", "X/target"),
                                        ("destination", STAMP.replace("30.0000", "nan")),
                                        ("submit", "X/changed"), ("submit", None)])
def test_no_retry_after_transition_or_unknown_delivery(game, step, value):
    game.responses[step] = value
    with pytest.raises(TargetRuntimeError):
        nav.navigate_dungeon(game, GUARD.name)
    assert game.writes.count("go") == 1 and game.writes.count("submit") == int(step == "submit")
    game.motion_sampler.assert_not_called()


def test_unavailable_window_stops_before_any_input(game):
    game.target.ensure_available.side_effect = TargetRuntimeError("window_target_lost", "lost")
    with pytest.raises(TargetRuntimeError, match="lost"):
        nav.navigate_dungeon(game, GUARD.name)
    game.key_down.assert_not_called()
    assert not game.writes


# Use the same attached widget tree as the generic UMG tests. Run the real Lua
# again after a change between the read and the single permitted dispatch.
_BASE = """
_SP.CameraSystem={cppCameraSystem={}}
UE.UGameplayStatics={GetCurrentLevelName=function()return 'SP_OW_Main' end,IsGamePaused=function()return false end}
local ts={bTransmitting=false,_frame_PushRequest=false,_pending_requests={}}
local lm={IsInPOITaskRegion=function()return false end}
local rep={IsDungeonGroupUnlock=function()return true end,IsWorldDungeonUnlock=function()return true end,
 GetDungeonTabIDByGroupID=function()return 4 end}
local modules={LocationPointModule=lm,TransmitSystem={SubSystems={TransmitSystem=ts}},RepeatableDungeonSystem=rep}
_SP.ModuleManager={CurrentModule={SubModules=modules}}
local function controller(widget,id)
 local c={WidgetBP=widget,ControllerID=id,bIsShow=true,bOnControllerFadeInAnimationEndCalled=true}
 widget.controller=c
 return c
end
local vm={GetWidgetLuaObjectByUserWidget=function(self,x)return x.controller end}
"""

_MAP = """
panel.kind='UMG_BigMap_Common_Popup_C'
panel.TextBlock_Name=node('heading',panel)
panel.TextBlock_Name.GetText=function()return '护卫的刚韧' end
wrap.name,wrap.kind='Btn_Right','UMG_Common_Btn_Primary_Light_C'
wrap.parent=panel
panel.children={wrap,panel.TextBlock_Name}
lbl.GetText=function()return '快速移动' end
local screen=node('map',layer,'UMG_BigMap_C',1)
local a=controller(screen,11)
side=controller(panel,12)
tag={TagType=8,TagID=104115,MapID=100,SubRegionID=100001001002,bUnlock=true}
tag.LocationX,tag.LocationY,tag.LocationZ=325,20,130
side.TagInfo=tag
side.WidgetName='UMG_BigMap_Dungeon'
side.WorldDungeonGroupID=20302
side.bWorldDungeonUnlocked=true
side.TeleportPointID=1112463
pick={TagID=104115,TagType=8,TagInfo=tag}
a.BigMapSys={CurrentSelectTags={pick}}
a.BigMapSideMgr={OpeningControllerID=12}
a.bTagSelected=true
a.WorldID=100
modules.BigMapSubModule={ViewModel=vm}
modules.MapSubModule={GetTagData=function()return tag end}
row={Type=106,ID=1112463,MapID=tag.SubRegionID,TemplateID=241406002,POITaskID=0}
cfg={ID=row.TemplateID}
lm.SubSystems={TeleportPoint={TeleportPointInstTable={[row.ID]=row},TeleportPointTemplateTable={[cfg.ID]=cfg}}}
lm.GetMapIDFromTransmitPoint=function()return row.MapID end
lm.CheckTransmitPointUnLockState=function()return true end
spawn={Translation={X=10,Y=20,Z=30}}
lm.GetTransformFromTransmitPoint=function()return spawn end
"""

_GUIDE = """
panel.kind='UMG_DetectiveGuideUI_MainPanel_V2_C'
panel.UMG_Common_Top={WBP_Common_Title={Txt_System={GetText=function()return '历练' end}}}
modules.DetectiveGuide={ViewModel=vm}
modules.DetectiveGuideDungeon={ViewModel=vm}
_SP.LocalizeUtil={GetLocalizeText=function(x)return x end}
local a=controller(panel,7)
a.TabSelectIndex=1
a.SystemFunctionTypeList={109}
a.GetIndexBySystemFunctionType=function()return 1 end
a.DetectiveGuideSystem={GetSystemFunctionTypeConfig=function()return
 {SubModuleName='DetectiveGuideDungeon',TransID='历练'}end,GetCurShownSystemFunctionType=function()return 109 end}
panel.Slot_Main=node('main',panel)
local b=controller(node('book',panel.Slot_Main),8)
b.WidgetBP.Slot_Play=node('slot',b.WidgetBP)
b.SlotPlayWidget=node('sheet',b.WidgetBP.Slot_Play)
local c=controller(b.SlotPlayWidget,9)
local d={}
c.DungeonSystem=d
c.bIsTabLoadedFinish=true
c.TabIDList={1,4}
c.TabInfoMap={{IsTop=true},[4]={IsTop=false,DungeonTabConfig={ID=4,TabName='手法积累',bHidden=false},
 DungeonGroupIDList={20302}}}
c.GetTabIndexByTabID=function()return 2 end
local group={ID=20302,DungeonGroupName='护卫的刚韧',bHidden=false}
d.GetDungeonGroupConfig=function()return group end
d.IsDungeonTabUnLock=function()return true end
d.IsDungeonGroupUnLock=function()return true end
d.GetCurDungeonTabID=function()return 4 end
c.CurSelectTabIndex=2
c.CurDungeonGroupIDList={20302}
local view=node('view',b.SlotPlayWidget)
view.GetListItems=function()return 1 end
c.GetCurActiveUniFallView=function()return view end
card=node('card',nil,'UMG_DetectiveGuideUI_Common_List_Slot_V2_C')
card.Btn_Level=btn
card.Text_Go=node('go',card)
card.Text_Go.GetText=function()return '前往' end
card.Text_Name=node('name',card)
card.Text_Name.GetText=function()return '护卫的刚韧' end
entry={ParentController=c,DungeonSystem=d,DungeonGroupID=20302,DungeonGroupConfig=group,
 WidgetBP=card,OnButtonClicked_Btn_Enter=function()end,HandleList={7}}
c.EntryControllerList={entry}
event={LuaObject=entry,Callback=entry.OnButtonClicked_Btn_Enter}
_SP.DelegateEntry={EventIDTable={[7]=event}}
"""


def lua_fixture(scene):
    lua = pytest.importorskip("lupa.lua54").LuaRuntime()
    from test_silver_umg import _LUA

    lua.execute(_LUA + _BASE + scene)
    return lua, lambda cmd: lua.execute(cmd.decode().split(" ", 2)[2])


def test_f2_is_only_required_when_opening_the_guide():
    lua, run = lua_fixture("""
panel.kind='UMG_MainUIController_C'
UE.EWorldState={EWS_Normal=1}
UE.ELogicKey={LK_Key_F2=89}
_SP.WorldStateSystem={GetCurrentWorldState=function()return 1 end}
UE.UGameplayStatics.GetPlayerController=function()
 return {bShowMouseCursor=false,IsMoveInputIgnored=function()return false end}
end
keys={OpenDungeon=89}
modules.InputSystem={GetCurrentInputState=function()return 1 end,
 SubSystems={InputSystem={ActionNameToLogicKeyByInputStateMap={keys}}}}
""")
    assert run(query.INSPECT) == "world"
    lua.execute("keys.OpenDungeon=94")
    assert run(query.INSPECT) == "X/binding"
    assert run(query.LANDING) == "world"
    lua.execute("_SP.ModuleManager.CurrentModule.SubModules.TransmitSystem.SubSystems.TransmitSystem.bTransmitting=true")
    assert run(query.LANDING) == "wait"


def test_dungeon_allows_only_passive_in_scene_execution_marks():
    lua, run = lua_fixture("""
panel.kind='UMG_MainUIController_C'
scene=node('CanvasPanel_LayerInScene',root,'CanvasPanel',1)
mark=node('mark',scene,'UMG_ExecutionMark_C',1)
""")
    inspect = query._line(query._BASE + " return 'clear'")
    for visibility in (3, 4):
        lua.globals().mark.vis = visibility
        assert run(inspect) == "clear"
    lua.execute("mark.vis=0")
    assert run(inspect) == "X/blocked"
    lua.execute("mark.vis=4 scene.name='CanvasPanel_LayerDialogue'")
    assert run(inspect) == "X/blocked"


def test_menu_handoff_only_changes_in_game_cursor_mode():
    lua, run = lua_fixture("""
UE.EWorldState={EWS_Normal=1}
st,mode=1,1
_SP.WorldStateSystem={GetCurrentWorldState=function()return st end}
pc={bShowMouseCursor=false}
UE.UGameplayStatics.GetPlayerController=function()return pc end
modules.InputSystem={GetCurrentInputState=function()return mode end}
""")
    assert run(query.MENU_CURSOR) == "world"
    assert lua.globals().pc.bShowMouseCursor
    lua.execute("st,mode=5,19 pc.bShowMouseCursor=false")
    assert run(query.MENU_CURSOR) == "switching" and not lua.globals().pc.bShowMouseCursor
    lua.execute("st,mode=9,13")
    assert run(query.MENU_CURSOR) == "menu" and lua.globals().pc.bShowMouseCursor
    lua.execute("st,mode=7,2 pc.bShowMouseCursor=false")
    assert run(query.MENU_CURSOR) == "X/context" and not lua.globals().pc.bShowMouseCursor


def test_handoff_releases_even_if_window_changes(game):
    game.key_down.side_effect = lambda _: setattr(game.target.binding, "hwnd", 99)
    with pytest.raises(TargetRuntimeError, match="游戏窗口"):
        nav.navigate_dungeon(game)
    game.key_down.assert_called_once_with("f2")
    game.key_up.assert_called_once_with("f2")
    assert not game.writes


def test_direct_entry_requires_matching_group_and_title():
    lua, run = lua_fixture("""
panel.kind='UMG_DungeonLevelSelectUI_Main_V2_C'
local a=controller(panel,13)
a.IsOpenState=true
mode={CurDungeonGroupID=20202,IsInDungeonFight=false}
a.SysRepeatableDungeonsUI=mode
modules.DungeonLevelSelectUI={ViewModel=vm}
label='永恒与瞬息'
panel.UMG_Common_Top={WBP_Common_Title={Txt_System={GetText=function()return label end}}}
""")
    entry = nav.Dungeon(7, 20202, "重案回顾", "永恒与瞬息", True, True)
    assert run(query.destination(entry)) == "levels"
    assert run(query.destination(entry, submit=STAMP)) == "X/changed"
    lua.execute("mode.CurDungeonGroupID=20201")
    assert run(query.destination(entry)) == "X/level"
    lua.execute("mode.CurDungeonGroupID=20202 label='告别与焚毁'")
    assert run(query.destination(entry)) == "X/level"
    assert lua.globals().clicks == 0


@pytest.mark.parametrize("change,expected", [
    ("", "going"), ("entry.WidgetBP=nil", "scroll"), ("entry.DungeonGroupID=20304", "X/changed"),
    ("event.LuaObject={}", "X/delegate"), ("btn.x=500", "scroll"), ("popup()", "X/blocked"),
    ("card.Text_Go.GetText=function()return '领取' end", "X/label"),
    ("card.Text_Name.GetText=function()return '英雄的道路' end", "X/label"),
])
def test_go_rechecks_virtualized_card(change, expected):
    lua, run = lua_fixture(_GUIDE)
    assert run(query.catalog(7)) == CATALOG
    assert run(query.card(7, 9, GUARD, "ready")) == "ready"
    lua.execute(change)
    assert run(query.card(7, 9, GUARD, "go")) == expected
    assert lua.globals().clicks == int(expected == "going")


@pytest.mark.parametrize("change,expected", [
    ("", "submitted"), ("side.WorldDungeonGroupID=20303", "X/target"),
    ("pick.TagID=1", "X/target"), ("tag.bUnlock=false", "X/locked"), ("popup()", "X/blocked"),
    ("row.TemplateID=241406001", "X/point"), ("cfg.CostID=1", "X/cost"),
    ("spawn.Translation.Z=55", "X/changed"), ("btn.disabled=true", "X/disabled"),
    ("panel.TextBlock_Name.GetText=function()return '其他关卡' end", "X/title"),
    ("lbl.GetText=function()return '追踪' end", "X/label"),
])
def test_submit_rechecks_map_and_button(change, expected):
    lua, run = lua_fixture(_MAP)
    assert run(query.destination(GUARD)) == STAMP
    assert lua.globals().clicks == 0
    lua.execute(change)
    assert run(query.destination(GUARD, submit=STAMP)) == expected
    assert lua.globals().clicks == int(expected == "submitted")
