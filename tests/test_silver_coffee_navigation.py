"""World entry uses the map once, then only an unambiguous coffee interaction."""
from itertools import count
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import coffee_navigation as nav, coffee_navigation_query as q
from plans.silver_city.src.services.coffee_workshop import Workshop
from test_silver_dungeon_navigation import _MAP, lua_fixture


_MAP_COFFEE = _MAP + """
panel.TextBlock_Name.GetText=function()return '咖啡工坊' end
wrap.name,wrap.kind='Btn_Left','UMG_Common_Btn_Primary_Dark_C'
side.WidgetName='UMG_IntelligenceCenter_Game'
side.RelateTransmitID=109004
side.NPCInfo={TransmitID=109004}
tag.TagType,tag.TagID=30,105004
pick.TagType,pick.TagID=30,105004
row.ID=109004
lm.SubSystems.TeleportPoint.TeleportPointInstTable={[row.ID]=row}
"""


@pytest.mark.parametrize("change,expected", [
    ("", "submitted"), ("tag.TagID=1119", "X/target"), ("side.RelateTransmitID=1", "X/locked"),
    ("tag.bUnlock=false", "X/locked"), ("cfg.CostID=1", "X/cost"), ("popup()", "X/blocked"),
    ("spawn.Translation.X=2", "X/changed"), ("lbl.GetText=function()return '追踪' end", "X/label"),
    ("panel.TextBlock_Name.GetText=function()return '红藤秘弈' end", "X/title"),
])
def test_map_checks_again_at_submit(change, expected):
    lua, run = lua_fixture(_MAP_COFFEE)
    stamp = run(q.DESTINATION)
    assert stamp.startswith("map|11|12|105004|109004|") and lua.globals().clicks == 0
    lua.execute(change)
    assert run(q.submit(stamp)) == expected
    assert lua.globals().clicks == int(expected == "submitted")


def test_open_map_uses_coffee_marker_only():
    lua, run = lua_fixture("""
panel.kind='UMG_MainUIController_C'
UE.EWorldState={EWS_Normal=1}
_SP.WorldStateSystem={GetCurrentWorldState=function()return 1 end}
UE.UGameplayStatics.GetPlayerController=function()
 return {bShowMouseCursor=false,IsMoveInputIgnored=function()return false end}
end
_SP.LocalizeUtil={GetLocalizeText=function(x)return x end}
_SP.DataManager={DataTableMap={
 C_GameplayEntryTable={[2]={ID=2,JumpID=14002,TagName='UMG_IntelEntry_CoffeeMake_C',Title='咖啡工坊'}},
 C_GameplayNPCTable={[2]={EntryID=2,NPCID=105004}}}}
jump={ID=14002,JumpTypeID=6,IntArgs={100,30,105004}}
local function available() return true end
_SP.SystemFunctionController={
 GetSystemJumpConfig=function()return jump,{SystemFunctionGroup='BigMapPanel'} end,
 IsSystemJumpValid=available,IsSystemJumpUnlock=available,IsSystemJumpEnable=available,
 ExecuteSystemJump=function(_,id)opened=id end}
""")
    lua.execute("jump.IntArgs[3]=1119")
    assert run(q.OPEN_MAP) == "X/target" and lua.globals().opened is None
    lua.execute("jump.IntArgs[3]=105004")
    assert run(q.OPEN_MAP) == "opened" and lua.globals().opened == 14002


def panel(kind):
    return SimpleNamespace(kind=kind)


def observation(x, state=None, label="咖啡工坊"):
    scene = dict(map="SP_OW_Main", world_state=1, in_combat=False, paused=False)
    player = dict(feet_cm=[x, 0, 0], velocity_cm_s=[0, 0, 0], grounded=True,
                  move_input_ignored=False, cursor_visible=False, player_controlled=True)
    keys = dict(bindings=[dict(action_id=1, game_action="CommonInteract", key="LK_Key_F",
                               game_binding_matches=True, game_available=True)])
    rows = [] if not state else [dict(state=state, label=label, selected=True, bound=True,
                                     leaving=False, instance="14")]
    prompt = dict(entries=rows, matched=len(rows), unique=bool(rows))
    return dict(sample_age_ms=10), [scene, player, dict(rotation_deg=[0, 90, 0]), keys, prompt]


@pytest.fixture
def trip(monkeypatch):
    monkeypatch.setattr(nav, "sleep", lambda _: None)
    monkeypatch.setattr(nav, "monotonic", count(0, .1).__next__)
    monkeypatch.setattr(nav.CoffeeTrip, "_generation", lambda _: 1)
    game = Mock()
    game.target.is_minimized.return_value = game.target.is_foreground.return_value = False
    t = nav.CoffeeTrip(game)
    t._request = Mock(return_value="world")
    t._once = Mock()
    t._wait = Mock(return_value="map|11|12|105004|109004|0|0|96|260|0|130")
    t._land = Mock(return_value=dict(actual_cm=[0, 0, 0]))
    t.host.info = dict(continuous_move=dict(supported=True), input_tap=dict(action_ids=[1]),
                       write_methods=["control.start", "control.stop", "input.tap"])
    t.host.read.side_effect = [observation(-900), observation(0), observation(70, 1),
                               observation(70, 2), observation(70, 2)]
    t.host.request.side_effect = [dict(control_id="a", active=True, move_mode="continuous_move"),
                                  dict(released=True, active=False),
                                  dict(action_id=1, key="LK_Key_F", active=False, held_actions=[],
                                       pressed=True, released=True)]
    t.coffee.panels.side_effect = [[], [panel(nav.cc.MENU)]]
    t.coffee.read.return_value = [Mock(visible=True, text="咖啡工坊")]
    return t


def test_world_entry_stops_moving_before_pressing_f_once(trip):
    result = trip.enter()
    assert result["interaction_cm"] == [70, 0, 0]
    assert [c.args[0] for c in trip._once.call_args_list] == ["coffee_map", "coffee_submit"]
    trip._land.assert_called_once_with((0, 0, 96))
    calls = trip.host.request.call_args_list
    assert [c.args[0] for c in calls] == ["control.start", "control.stop", "input.tap"]
    assert calls[0].args[1]["right"] == pytest.approx(-.72)
    assert calls[1].args[1] == {"control_id": "a"}


def test_waits_for_coasting_and_transient_prompt_to_finish(trip):
    coasting = observation(55, 1, "")
    coasting[1][1]["velocity_cm_s"] = [60, 0, 0]
    trip.host.read.side_effect = [observation(-900), observation(0), coasting,
                                  observation(110, 2), observation(110, 2)]
    assert trip.enter()["interaction_cm"] == [110, 0, 0]
    assert [c.args[0] for c in trip.host.request.call_args_list] == ["control.start", "control.stop", "input.tap"]


def test_lost_landing_stops_before_any_movement(trip):
    trip._land.side_effect = TargetRuntimeError("dungeon_unconfirmed", "未确认落地")
    with pytest.raises(TargetRuntimeError, match="未确认落地"):
        trip.enter()
    assert [c.args[0] for c in trip._once.call_args_list] == ["coffee_map", "coffee_submit"]
    trip.host.request.assert_not_called()


def test_selector_skips_navigation_and_unknown_screen_stops(trip, monkeypatch):
    game = trip.session
    create = Mock()
    monkeypatch.setattr(nav, "CoffeeTrip", create)
    game.ui.panels.side_effect = [[panel(nav.cc.MENU)], [panel(nav.cc.MAIN)], [panel("UMG_MainUIController_C")]]
    assert Workshop.prepare_entry(game) is None
    with pytest.raises(TargetRuntimeError):
        Workshop.prepare_entry(game)
    create.assert_not_called()
    Workshop.prepare_entry(game)
    create.assert_called_once_with(game)


@pytest.mark.parametrize("bad", ["other", "multiple", "combat", "changed_key", "far"])
def test_invalid_world_or_prompt_never_sends_input(trip, bad):
    sample = observation(70, 2, "开启历练" if bad == "other" else "咖啡工坊")
    scene, player, _, bindings, prompt = sample[1]
    if bad == "multiple":
        prompt["unique"] = False
    if bad == "combat":
        scene["in_combat"] = True
    if bad == "changed_key":
        bindings["bindings"][0]["game_binding_matches"] = False
    if bad == "far":
        player["feet_cm"][0] = 5000
    trip.host.read.side_effect = [observation(0), sample]
    with pytest.raises(TargetRuntimeError):
        trip.enter()
    trip.host.request.assert_not_called()


def test_uncertain_interaction_does_not_repeat(trip):
    trip.host.read.side_effect = [observation(0), observation(90, 2), observation(90, 2)]
    trip.host.request.side_effect = [dict(pressed=True, released=False)]
    with pytest.raises(TargetRuntimeError, match="未重复"):
        trip.enter()
    assert trip.host.request.call_count == 1


def test_no_menu_after_interaction_does_not_repeat(trip):
    trip.coffee.panels.side_effect = None
    trip.coffee.panels.return_value = []
    with pytest.raises(TargetRuntimeError, match="未重复"):
        trip.enter()
    assert [c.args[0] for c in trip.host.request.call_args_list].count("input.tap") == 1


def test_blocked_walk_releases_and_stops(trip):
    trip.host.read.side_effect = [observation(-900), observation(0), observation(0)]
    with pytest.raises(TargetRuntimeError, match="移动受阻"):
        trip.enter()
    assert [c.args[0] for c in trip.host.request.call_args_list] == ["control.start", "control.stop"]
