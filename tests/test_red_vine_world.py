"""Offline checks for the Red Vine trip, movement ownership and the single close."""
from itertools import count
from unittest.mock import Mock

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services.red_vine import modes, world, world_query as query
from test_silver_dungeon_navigation import _MAP, lua_fixture


_VINE_MAP = _MAP + """
panel.TextBlock_Name.GetText=function()return '红藤秘弈' end
wrap.name,wrap.kind='Btn_Left','UMG_Common_Btn_Primary_Dark_C'
side.WidgetName='UMG_IntelligenceCenter_Game'
side.RelateTransmitID=109005
side.NPCInfo={TransmitID=109005}
tag.TagType,tag.TagID=30,1119
pick.TagType,pick.TagID=30,1119
row.ID=109005
lm.SubSystems.TeleportPoint.TeleportPointInstTable={[row.ID]=row}
"""


@pytest.mark.parametrize("change,expected", [
    ("", "submitted"), ("tag.TagID=105004", "X/target"), ("side.RelateTransmitID=109004", "X/locked"),
    ("tag.bUnlock=false", "X/locked"), ("cfg.CostID=1", "X/cost"), ("popup()", "X/blocked"),
    ("tag.LocationY=32", "X/changed"), ("spawn.Translation.X=1", "X/changed"),
    ("lbl.GetText=function()return '追踪' end", "X/label"),
    ("panel.TextBlock_Name.GetText=function()return '咖啡工坊' end", "X/title"),
])
def test_travel_binds_free_point_and_marker_to_same_button(change, expected):
    lua, run = lua_fixture(_VINE_MAP)
    stamp = run(query.DESTINATION)
    assert stamp.startswith("map|11|12|1119|109005|") and lua.globals().clicks == 0
    lua.execute(change)
    assert run(query.submit(stamp)) == expected
    assert lua.globals().clicks == int(expected == "submitted")


def test_map_opens_the_marker_only_and_keeps_cursor_visible():
    lua, run = lua_fixture("""
panel.kind='UMG_MainUIController_C'
UE.EWorldState={EWS_Normal=1}
_SP.WorldStateSystem={GetCurrentWorldState=function()return 1 end}
pc={bShowMouseCursor=false,IsMoveInputIgnored=function()return false end}
UE.UGameplayStatics.GetPlayerController=function()return pc end
_SP.LocalizeUtil={GetLocalizeText=function(x)return x end}
_SP.DataManager={DataTableMap={
 C_GameplayEntryTable={{ID=1,JumpID=14001,TagName='UMG_IntelEntry_Balatro_C',Title='红藤秘弈'}},
 C_GameplayNPCTable={{EntryID=1,NPCID=1119}}}}
jump={ID=14001,JumpTypeID=6,IntArgs={100,30,1119}}
local function unlocked() return true end
_SP.SystemFunctionController={
 GetSystemJumpConfig=function()return jump,{SystemFunctionGroup='BigMapPanel'} end,
 IsSystemJumpValid=unlocked,IsSystemJumpUnlock=unlocked,IsSystemJumpEnable=unlocked,
 ExecuteSystemJump=function(_,id) opened=id; visible=pc.bShowMouseCursor; pc.bShowMouseCursor=false end}
""")
    lua.execute("jump.IntArgs[3]=105004")
    assert run(query.OPEN_MAP) == "X/target" and lua.globals().opened is None
    assert not lua.globals().pc.bShowMouseCursor
    lua.execute("jump.IntArgs[3]=1119")
    assert run(query.OPEN_MAP) == "opened" and lua.globals().opened == 14001
    assert lua.globals().visible and lua.globals().pc.bShowMouseCursor


def observe(x, state=None, name="红藤秘弈", *, speed=0, instance="target"):
    scene = dict(map="SP_OW_Main", world_state=1, in_combat=False, paused=False)
    player = dict(feet_cm=[x, 0, 0], velocity_cm_s=[speed, 0, 0], grounded=True,
                  move_input_ignored=False, cursor_visible=False, player_controlled=True)
    keys = dict(bindings=[dict(action_id=1, game_action="CommonInteract", key="LK_Key_F",
                               game_binding_matches=True, game_available=True)])
    rows = [] if not state else [dict(state=state, label=name, selected=True, bound=True,
                                     leaving=False, instance=instance)]
    prompt = dict(entries=rows, matched=len(rows), unique=bool(rows))
    return dict(sample_age_ms=8), [scene, player, dict(rotation_deg=[0, 90, 0]), keys, prompt]


@pytest.fixture
def trip(monkeypatch):
    monkeypatch.setattr(world, "sleep", lambda _: None)
    monkeypatch.setattr(world, "monotonic", count(0, .1).__next__)
    monkeypatch.setattr(world.RedVineTrip, "_generation", lambda _: 2)
    live = Mock()
    live.target.is_minimized.return_value = live.target.is_foreground.return_value = False
    t = world.RedVineTrip(live)
    t._request = Mock(return_value="world")
    t._once = Mock()
    t._wait = Mock(return_value="map|11|12|1119|109005|0|0|96|454|0|153")
    t._land = Mock(return_value=dict(actual_cm=[0, 0, 0]))
    t.host.info = dict(continuous_move=dict(supported=True), input_tap=dict(action_ids=[1]),
                       read_methods=["ui.panels", "ui.widget"],
                       write_methods=["control.start", "control.stop", "input.tap", "ui.activate"])
    t.host.read.side_effect = [observe(-800, 2, "咖啡工坊"), observe(0), observe(90, speed=87),
                               observe(110), observe(220, 1), observe(220, 2), observe(220, 2)]
    t.host.request.side_effect = [
        dict(control_id="a", active=True, move_mode="continuous_move"), dict(released=True, active=False),
        dict(control_id="b", active=True, move_mode="continuous_move"), dict(released=True, active=False),
        dict(action_id=1, key="LK_Key_F", active=False, held_actions=[], pressed=True, released=True)]
    return t


def test_trip_waits_for_landing_coast_and_two_bound_prompts(trip):
    result = trip.enter()
    assert result["interaction_cm"] == [220, 0, 0] and result["steps"] == 2
    assert [c.args[0] for c in trip._once.call_args_list] == ["vine_map", "vine_submit"]
    trip._land.assert_called_once_with((0, 0, 96))
    calls = trip.host.request.call_args_list
    assert [c.args[0] for c in calls] == ["control.start", "control.stop"] * 2 + ["input.tap"]
    assert calls[0].args[1]["right"] == pytest.approx(-.72)
    assert calls[1].args[1] == {"control_id": "a"}
    assert calls[3].args[1] == {"control_id": "b"}
    assert calls[4].args[1]["action_id"] == 1


@pytest.mark.parametrize("error", ["busy", "combat", "old", "binding", "missing_controls", "target", "landing"])
def test_preconditions_prevent_input(trip, error):
    sample, data = observe(-300)
    if error == "busy":
        data[1]["move_input_ignored"] = True
    if error == "combat":
        data[0]["in_combat"] = True
    if error == "old":
        sample["sample_age_ms"] = 200
    if error == "binding":
        data[3]["bindings"][0]["key"] = "LK_Key_G"
    if error == "missing_controls":
        trip.host.info["write_methods"].remove("control.stop")
    if error == "target":
        trip._wait.return_value = "map|11|12|105004|109004|0|0|96|260|0|130"
    if error == "landing":
        trip._land.side_effect = TargetRuntimeError("dungeon_unconfirmed", "落地超时")
    trip.host.read.side_effect = [(sample, data)]
    with pytest.raises(TargetRuntimeError):
        trip.enter()
    assert trip._once.call_count == {"target": 1, "landing": 2}.get(error, 0)
    trip.host.request.assert_not_called()


@pytest.mark.parametrize("error", ["wrong", "many", "changed", "gone", "stuck", "release", "distance"])
def test_unconfirmed_approach_never_taps(trip, error):
    second = observe(220, 2)
    if error == "wrong":
        second = observe(220, 2, "其他")
    if error == "many":
        second[1][-1].update(matched=2, unique=False)
    if error == "changed":
        second = observe(220, 2, instance="new")
    if error == "gone":
        second = observe(220)
    if error == "distance":
        second = observe(2500)
    trip.host.read.side_effect = [observe(220, 2), second]
    if error in ("stuck", "release"):
        trip.host.read.side_effect = [observe(0), observe(1)]
    if error == "release":
        trip.host.request.side_effect = [dict(control_id="bad", active=True, move_mode="continuous_move"),
                                         dict(released=False, active=True)]
    with pytest.raises(TargetRuntimeError):
        trip._approach((454, 0, 153))
    assert not any(c.args[0] == "input.tap" for c in trip.host.request.call_args_list)


def test_lease_released_even_when_step_fails(trip, monkeypatch):
    def interrupt(_):
        raise KeyboardInterrupt
    monkeypatch.setattr(world, "sleep", interrupt)
    with pytest.raises(KeyboardInterrupt):
        trip._step(0)
    assert trip.host.request.call_args.args == ("control.stop", {"control_id": "a"})


def test_incomplete_interaction_receipt_is_never_replayed(trip):
    trip.host.request.side_effect = [dict(action_id=1, key="LK_Key_F", pressed=True, released=False)]
    with pytest.raises(TargetRuntimeError, match="回执"):
        trip._interact()
    assert trip.host.request.call_count == 1


@pytest.fixture
def close(monkeypatch):
    monkeypatch.setattr(world, "sleep", lambda _: None)
    monkeypatch.setattr(world, "monotonic", count(0, .2).__next__)
    live = Mock()
    menu = modes.Menu.read("main|panel|90|1|0|1|101|101")
    live._request.return_value = world.WORLD_PAGE
    sample, (scene, player, _, _, _) = observe(100)
    panel = dict(oid="one", name="panel", kind=world.ENTRANCE)
    ready = dict(visible=True, enabled=True, geometry_ready=True, panel_oid="one")
    before = sample, [dict(complete=True, panels=[panel])]
    controls = sample, [dict(ready, text="红藤秘弈"), dict(ready, button=True, name="Btn_ClickArea", oid="close")]
    receipt = dict(delivered=True, executed=True, page_oid="one", widget_oid="close")
    after = sample, [dict(complete=True, panels=[dict(kind=world.HUD)]), scene, player]
    live.host.read.side_effect = [before, after, after]
    live.host.request.side_effect = [controls, receipt]
    return live, menu, before, controls, receipt, after


def test_close_once_even_if_first_world_samples_are_loading(close):
    live, menu, before, _, _, after = close
    incomplete = TargetRuntimeError("public_sample_incomplete", "loading")
    busy = TargetRuntimeError("public_host_rejected", "loading", {"reason": "BRIDGE_BUSY"})
    moving = after[0], [*after[1][:2], dict(after[1][2], move_input_ignored=True)]
    live.host.read.side_effect = [before, incomplete, busy, after, moving, after, after]
    world.return_to_world(live, menu)
    assert live.host.read.call_count == 7
    assert [c.args[0] for c in live.host.request.call_args_list] == ["data.batch", "ui.activate"]
    live.host.request.assert_called_with("ui.activate", {"widget_oid": "close"}, timeout=1.8)
    assert [c.args[0]["event"] for c in live.log.call_args_list] == ["vine_returning", "vine_world_returned"]


@pytest.mark.parametrize("bad", ["ambiguous", "instance", "caption", "disabled", "owner", "receipt", "paused", "session"])
def test_changed_world_or_menu_stops_without_second_close(close, bad):
    live, menu, before, controls, receipt, after = close
    panels = before[1][0]["panels"]
    if bad == "ambiguous":
        panels.append(dict(panels[0]))
    if bad == "instance":
        panels[0]["name"] = "changed"
    if bad == "caption":
        controls[1][0]["text"] = "咖啡工坊"
    if bad == "disabled":
        controls[1][1]["enabled"] = False
    if bad == "owner":
        controls[1][1]["panel_oid"] = "another"
    if bad == "receipt":
        receipt["delivered"] = False
    if bad == "paused":
        after[1][1]["paused"] = True
        live.host.read.side_effect = [before] + [after] * 160
    if bad == "session":
        live.host.read.side_effect = [before, TargetRuntimeError("public_host_changed", "changed")]
    with pytest.raises(TargetRuntimeError):
        world.return_to_world(live, menu)
    count_clicks = sum(c.args[0] == "ui.activate" for c in live.host.request.call_args_list)
    assert count_clicks == int(bad in ("receipt", "paused", "session"))
    assert all(c.args[0]["event"] != "vine_world_returned" for c in live.log.call_args_list)


def test_scene_change_refreshes_only_observations_and_closes_exactly_once(close):
    live, menu, before, _, _, after = close
    stale = TargetRuntimeError("public_host_rejected", "scene",
                               {"operation":"data.batch", "reason":"SCENE_CHANGED"})
    live.host.read.side_effect = [stale, before, stale, after, after]
    world.return_to_world(live, menu)
    assert live.exit_scene.call_count == 3
    assert [c.args[0] for c in live.host.request.call_args_list] == ["data.batch", "ui.activate"]
    assert live._ready.call_count == 2


def test_close_never_retries_a_rejected_activation(close):
    live, menu, _, controls, _, _ = close
    stale = TargetRuntimeError("public_host_rejected", "scene",
                               {"operation":"ui.activate", "reason":"SCENE_CHANGED"})
    live.host.request.side_effect = [controls, stale]
    with pytest.raises(TargetRuntimeError):
        world.return_to_world(live, menu)
    assert [c.args[0] for c in live.host.request.call_args_list] == ["data.batch", "ui.activate"]
    assert live.exit_scene.call_count == 1
