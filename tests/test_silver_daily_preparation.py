"""Daily preparation replay. Never open a real client or spend real energy."""
from contextlib import nullcontext
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
import yaml

from packages.aura_core.scheduler.validation import InputValidator
from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.actions.dungeon_actions import daily_preparation
from plans.silver_city.src.services import daily_preparation as daily
from plans.silver_city.src.services import daily_preparation_query as q
from plans.silver_city.src.services import dungeon_navigation as nav
from test_silver_dungeon_navigation import frame, lua_fixture


PLAN = Path(__file__).resolve().parents[1] / "plans/silver_city"
NAV_WRITES = ["open", "category", "go", "submit"]
TASKS = {
    "日常筹备": ("daily_preparation", 3, 3),
    "潜质探索": ("potential_exploration", 6, 7),
    "行装整顿": ("equipment_preparation", 5, 8),
    "手法积累": ("technique_training", 4, 6),
}


@pytest.mark.parametrize("category", TASKS)
def test_category_and_input_options_are_scoped(category):
    task_id, tab, size = TASKS[category]
    path = PLAN / "tasks" / (task_id + ".yaml")
    task = yaml.safe_load(path.read_text(encoding="utf8"))
    assert task["meta"]["title"] == category
    assert task["steps"]["play"]["params"]["category"] == category
    assert task["steps"]["play"]["action"] == "daily_preparation"
    stages = [s.name for s in q.TRAINING.values() if s.tab == tab]
    assert len(set(stages)) == size
    inputs = task["meta"]["inputs"]
    assert inputs[0]["enum"] == stages
    check = InputValidator(None).validate_inputs_against_meta
    assert check(inputs, {}) == (True, {"stage": stages[0], "multiplier": 1})
    assert not check(inputs, {"stage": "永恒与瞬息"})[0]
    for stage in q.TRAINING.values():
        assert check(inputs, {"stage": stage.name, "multiplier": 2})[0] == (stage.category == category)


def test_excluded_category_and_cross_category_requests_do_not_start():
    session = Mock()
    for category, stage in (("重案回顾", "永恒与瞬息"), ("行装整顿", "重力实验"), ("培养目标", "实战锻炼")):
        with pytest.raises(TargetRuntimeError, match="当前分类"):
            daily.run_daily(session, stage, category=category)
    session.ensure_ready.assert_not_called()
    for group in (20201, 20202):
        with pytest.raises(ValueError):
            q.preflight(group)


def test_user_inputs():
    path = PLAN / "tasks/daily_preparation.yaml"
    inputs = yaml.safe_load(path.read_text(encoding="utf8"))["meta"]["inputs"]
    check = InputValidator(None).validate_inputs_against_meta
    assert check(inputs, {}) == (True, {"stage": "实战锻炼", "multiplier": 1})
    for name in q.STAGES.values():
        assert check(inputs, {"stage": name, "multiplier": 2})[0]
    for other in ("2", 3, 0, True, 1.5):
        assert not check(inputs, {"multiplier": other})[0]
        with pytest.raises(ValueError):
            q.reward(20101, 201011, 123, other)
    assert not check(inputs, {"stage": "护卫的刚韧"})[0]


def test_approach_uses_near_side_of_marker_and_mesh():
    planner = Mock()
    planner.surfaces.return_value = dict(status="ok", candidates=[dict(feet_cm=[95, 0, 11])])
    assert daily.interaction_goal(planner, (315, 0, 10), (0, 0, 110)) == [95, 0, 11]
    planner.surfaces.assert_called_once_with([95, 0, 10], snap_z_cm=150)
    planner.surfaces.return_value["candidates"].append(dict(feet_cm=[95, 0, 90]))
    with pytest.raises(TargetRuntimeError, match="步行面"):
        daily.interaction_goal(planner, (315, 0, 10), (0, 0, 110))
    with pytest.raises(TargetRuntimeError, match="范围"):
        daily.interaction_goal(planner, (9000, 0, 10), (0, 0, 110))


def test_hourglass_clearance_only_expands_at_a_mesh_cutout():
    planner = Mock()
    planner.surfaces.side_effect = [dict(status="outside_coverage"),
                                    dict(status="ok", candidates=[dict(feet_cm=[160, 0, 10])])]
    assert daily.interaction_goal(planner, (400, 0, 10), (0, 0, 110), stand_off_cm=138) == [160, 0, 10]
    assert [c.args[0][0] for c in planner.surfaces.call_args_list] == [138, 160]
    planner.surfaces.reset_mock()
    planner.surfaces.side_effect = [dict(status="ok", candidates=[
        dict(feet_cm=[138, 0, 10]), dict(feet_cm=[138, 0, 105])])]
    with pytest.raises(TargetRuntimeError, match="步行面"):
        daily.interaction_goal(planner, (400, 0, 10), (0, 0, 110), stand_off_cm=138)
    assert planner.surfaces.call_count == 1


def test_walk_to_interaction_supports_the_base_navigation_adapter(game):
    del game.fast_travel
    def walk(planner, goal, *, max_transfers, record, timeout_ms):
        assert max_transfers == 0 and not record and timeout_ms == 30000
        return dict(ok=True, stationary=True, error_xy_cm=12)
    game.navigate.side_effect = walk
    assert daily.run_daily(game)["claimed"]
    assert game.navigate.call_count == 2


@pytest.mark.parametrize("marker,prompt,travel", [
    ((0,20,125),False,False), ((1100,20,125),False,True), ((0,20,420),False,True),
    ((185,20,125),False,True), ((185,20,125),True,False),
])
def test_reuse_adjacent_entrance_only_on_the_same_floor(game, monkeypatch, marker, prompt, travel):
    trip = daily.DailyRun(game, 20101)
    trip.ui = Mock()
    trip.entrance_marker = marker
    position = frame(315)
    position["interaction"]["usable"] = prompt
    trip._stand = Mock(return_value=position)
    trip._approach = Mock(return_value=775)
    trip._interact = Mock()
    trip._select_level = Mock(return_value=(22,201011))
    navigate = Mock(return_value=dict(status="landed", tab_id=3, group_id=20101, marker_cm=marker))
    monkeypatch.setattr(nav.DungeonTrip,"run",navigate)
    planner=Mock()
    assert trip.prepare(planner,1) == (22,201011)
    assert navigate.call_count == int(travel)
    trip._approach.assert_called_once_with(planner,marker,"to_entrance")
    trip._interact.assert_called_once()
    trip._select_level.assert_called_once_with(1)


_SCENE = """
energy,charges,admitted,exits=240,0,0,0
rates={}
offense,defense=false,false
local assist={IsOffensiveAssistEnabled=function()return offense end,IsDefenseAssistEnabled=function()return defense end}
UE.USPAdaptiveDifficultySystem={StaticClass=function()return {} end}
_SP.GetSPGameSystem=function()return assist end
_SP.LocalizeUtil={GetLocalizeText=function(x)return x end}
_SP.WorldStateSystem={GetCurrentWorldState=function()return 1 end}
UE.EWorldState={EWS_Normal=1}
UE.UGameplayStatics.GetPlayerController=function()
 return {bShowMouseCursor=false,IsMoveInputIgnored=function()return false end}
end
UE.ELogicKey={LK_Key_F=16}
modules.InputSystem={GetCurrentInputState=function()return 1 end,
 SubSystems={InputSystem={ActionNameToLogicKeyByInputStateMap={{CommonInteract=16}}}}}
modules.PlayerDetailDataModule={GetItemCount=function(_,id) assert(id==770003) return energy end}
info={ID=20101,State=2,bPendingAward=false}
rep.GetWorldDungeonInfo=function()return info end
rep.GetDungeonTabIDByGroupID=function()return 3 end
rep.GetPendingRewardWorldDungeon=function()return info.bPendingAward and {info.AwardDungeonID} or {} end
modules.WorldDungeonGameplayModule={GetCurrentActiveGameplaySystem=function()return active end}
for _,k in ipairs({'DungeonUIModule','GameDungeonSettlementUI','DungeonLevelSelectUI'})do
 modules[k]={ViewModel=vm}
end
local function text(parent,key,title)
 local t=node(key,parent)
 t.GetText=function()return t.title end
 t.title=title
 parent[key]=t
 return t
end
local function button(parent,key,title,cb)
 local wrap=node(key,parent,'UMG_Common_Btn_Primary_Light_C')
 local b=node('Btn_ClickArea',wrap,'SPButton')
 b.vis=0
 b.OnClicked={Broadcast=cb}
 text(wrap,'Text_Info',title)
 return b
end
function world()
 panel.kind='UMG_MainUIController_C'
 panel.children={}
end
function prompt(name)
 local fn=function()end
 row={InstanceID=775,HandleID=20,State=2,ActionName=name}
 local item={ActionID=20,InstanceID=775,ActionName=name,callback=fn,luaobject={ProcessInteractive=fn}}
 menu={NowSelectedInstanceID=775,ShowDataList={row},HandleMap={[20]=1},UIActionTable={[775]={[20]=item}}}
 modules.InteractingObjectSubModule={SubSystems={UIActionSystem=menu}}
end
function levels()
 panel.kind='UMG_DungeonLevelSelectUI_Main_V2_C'
 panel.children={}
 panel.UMG_Common_Top={WBP_Common_Title={Txt_System={GetText=function()return '实战锻炼' end}}}
 local a=controller(panel,17)
 a.IsOpenState=true
 a.CurLvWidgetIndex=initialTier or 3
 local labels={'一阶','二阶','三阶','四阶','五阶','六阶'}
 tier={CurDungeonId=201013,CurDungeonGroupID=20101,DungeonListData={{201011,1,1},{201012,2,1},{201013,3,1}},
   IsInDungeonFight=false,IsDungeonUnLock=function()return true end,
   GetCurDungeonID=function(self)return self.CurDungeonId end,
   GetCurDungeonContinuousTimes=function()return 1 end,GetCurTypeVitalityCost=function()return 30 end}
 a.SysRepeatableDungeonsUI=tier
 local right=node('UMG_Dungeon_Right',panel)
 panel.UMG_Dungeon_Right=right
 local title=text(right,'TextTitle','实战锻炼·'..labels[a.CurLvWidgetIndex])
 right.UMG_Common_CurrencyCost=node('cost',right)
 cost=text(right.UMG_Common_CurrencyCost,'Text_Cost','消耗：<img id="icon_item_770003"/><S_White20>30</>')
 local function choose(i)
  tier.CurDungeonId=201010+i
  a.CurLvWidgetIndex=i
  title.title='实战锻炼·'..labels[i]
 end
 choose(a.CurLvWidgetIndex)
 a.BindTab_LvList={}
 a.OnClicked_LvListChild=choose
 _SP.DelegateEntry={EventIDTable={}}
 for i=1,#labels do
  local entry=node('entry'..i,nil,'UMG_DungeonLevelSelectUI_EntryBtn_V2_C')
  text(entry,'Text_LevelTitle','实战锻炼·'..labels[i])
  entry.Btn=node('Btn',entry,'Button')
  entry.Btn.OnClicked={Broadcast=function()choose(i)end}
  tier.DungeonListData[i]={201010+i,i,1}
  a.BindTab_LvList[entry]=52+i
  _SP.DelegateEntry.EventIDTable[52+i]={Args={i,201010+i},LuaObject=a,Callback=choose}
 end
 button(right,'UMG_BtnChallenge','进入历练',function()
  assert(tier.CurDungeonId==201010+(expectedTier or 1))
  admitted=admitted+1
  active={SubSystemName='WorldRepeatableDungeonsGameplaySystem',CurrentDungeonID=tier.CurDungeonId,CurrentContinuousFightCount=1}
  world()
 end)
end
function win()
 world()
 active=nil
 info.bPendingAward=true
 info.AwardDungeonID=tier and tier.CurDungeonId or 201011
 info.AwardExpireTime=1797775038+admitted
 prompt('领取奖励')
end
function victory(copies)
 panel.kind='UMG_Dungeon_Settlement_Victory_C'
 panel.children={}
 local a=controller(panel,39)
 a.SysDungeonSettlementData={CurDungeonGroupID=20101,CurDungeonId=info.AwardDungeonID,bExitAllowable=true}
 a.DungeonsGroupNameId='实战锻炼'
 a.DungeonRewardsData={{Item_ID=1,ItemNum=1600*copies},{Item_ID=11201002,ItemNum=4*copies}}
 panel.UMG_BattleResults_Title_Victory=node('victory',panel)
 text(panel.UMG_BattleResults_Title_Victory,'Text_Title','历练成功')
 button(panel,'Btn_Exit','退出历练',function() exits=exits+1 world() prompt('开启历练') end)
end
function offer()
 panel.kind='UMG_Dungeon_Popup_New_C'
 panel.children={}
 dialog=controller(panel,18)
 dialog.System={DungeonID=info.AwardDungeonID,SubSystemName='DungeonRewardConfirm',SingleCost=30,MultiCost=60,MultiRewardRate=2}
 dialog.SingleCost,dialog.MultipleCost,dialog.MultiRewardRate=30,60,2
 dialog.bIsSelMultiple=doubleDefault==true
 panel.UMG_Popup_Top=node('top',panel)
 text(panel.UMG_Popup_Top,'TextBlock_Title','领取奖励')
 for i=1,2 do
  local key='UMG_Popup_Slot_'..i
  local slot=node(key,panel)
  panel[key]=slot
  text(slot,'Txt_Magnification',tostring(i))
  text(slot,'Txt_Content','消耗<img id="icon_item_770003"/> x'..(30*i)..(i==1 and '获取奖励' or '获取2倍奖励'))
  slot.Btn_Dungeon=node('select',slot)
  slot.Btn_Dungeon.OnClicked={Broadcast=function()dialog.bIsSelMultiple=i==2 end}
 end
 local bottom=node('UMG_Popup_Bottom_Button',panel)
 claim=button(bottom,'Btn_1','领取奖励',function()
  charges=charges+1
  local copies=dialog.bIsSelMultiple and 2 or 1
  rates[#rates+1]=copies
  energy=energy-30*copies
  info.bPendingAward=false
  victory(copies)
 end)
 button(bottom,'Btn_2','放弃奖励',function()error('unexpected abandon')end)
end
world()
prompt('开启历练')
"""


@pytest.fixture
def game(monkeypatch, request):
    monkeypatch.setattr(daily, "open_training", lambda *_: nullcontext())
    gid = getattr(request, "param", 20101)
    stage = q.TRAINING[gid]
    scene = (_SCENE.replace("20101", str(gid)).replace("实战锻炼", stage.name)
             .replace("GetDungeonTabIDByGroupID=function()return 3", f"GetDungeonTabIDByGroupID=function()return {stage.tab}"))
    lua, run = lua_fixture(scene)
    t = Mock(binding=SimpleNamespace(pid=111, hwnd=222))
    t.operation.side_effect = nullcontext
    t.is_foreground.return_value = t.is_minimized.return_value = False
    session = Mock(target=t)
    session.group_id = gid
    session.cursor_open = False

    def press(key):
        assert key in ("f2", "f")
        session.cursor_open = True
        if key == "f":
            lua.execute("if info.bPendingAward then offer() else levels() end")

    session.key_down.side_effect = press
    planner = Mock()
    planner.surfaces.return_value = dict(status="ok", candidates=[dict(feet_cm=[95, 20, 32])])
    monkeypatch.setattr(daily, "FastestPlanner", lambda **kw: nullcontext(planner))
    session.navigate.return_value = dict(ok=True, stationary=True, error_xy_cm=20)
    session.operations = []
    session.changes = {}
    session.replies = {}
    session.lua = lua
    # Replay the guide and map responses through the real navigation state machine.
    guide = dict(start="world", guide="guide|7", open="opened", category="selected", card="ready",
                 catalog=f"catalog|9|{stage.tab},{gid},{stage.category.encode().hex()},{stage.name.encode().hex()},1,1",
                 go="going", destination="map|23|25|104115|1112463|315|20|30|0|20|125",
                 submit="submitted", land="world")
    session.frames = [False, True, False, True]

    def sample(**kwargs):
        assert kwargs["hz"] == 24
        if kwargs["duration_ms"] == 60000:
            return [frame(315, stationary=False), frame(315), frame(315), frame(315)]
        assert kwargs["duration_ms"] == 4000
        selected = session.frames.pop(0)
        row = frame(95 if selected else 315)
        row["interaction"].update(selection="selected" if selected else "none", source="menu",
                                  usable=selected, selected_id=775)
        return [row]

    session.motion_sampler.return_value.stream.side_effect = sample
    session.combat = Mock(return_value=dict(reason="outside_fight", frames=427))

    def fight(*args, **params):
        lua.execute("win()")
        return session.combat(*args, **params)

    monkeypatch.setattr(daily, "run_solo", fight)
    monkeypatch.setattr(daily, "sleep", lambda _: None)
    monkeypatch.setattr(nav, "sleep", lambda _: None)
    monkeypatch.setattr(nav, "monotonic", count(0, .015).__next__)

    def exchange(pid, data, *, operation, kind, timeout_ms, mutating):
        assert pid == 111 and len(data) < 32768 and data.count(b"\n") == 1
        if operation == "status":
            return dict(ok=True, pid=111, generation=3, payload=dict(id="silver_city"))
        step = operation.removeprefix("dungeon_")
        if step == "cursor":
            assert mutating and data == nav.query.MENU_CURSOR
            return dict(ok=True, result="menu" if session.cursor_open else "world")
        session.cursor_open = False
        if mutating:
            session.operations.append(step)
        else:
            assert b"OnClicked:Broadcast" not in data
        if step in session.changes:
            lua.execute(session.changes.pop(step))
        if step in guide:
            result = guide[step]
        elif step == "battle":
            result = "C2|23|SP_OW_Main|1001|100|6625|0|0|1|111111|1|2,4,none,30,1,0,0"
        else:
            result = run(data)
        if step in session.replies:
            result = session.replies.pop(step)
        return dict(ok=True, result=result)

    monkeypatch.setattr(nav.bridge_io, "exchange", exchange)
    return session


@pytest.mark.parametrize("game", list(q.TRAINING), indirect=True)
@pytest.mark.parametrize("multiplier", [1, 2])
def test_all_world_training_stages_and_multipliers(game, multiplier):
    stage = q.TRAINING[game.group_id]
    report = daily.run_daily(game, stage.name, multiplier, category=stage.category)
    assert report["category"] == stage.category and report["name"] == stage.name
    assert report["group_id"] == game.group_id and report["difficulty"] == 1
    assert report["status"] == "completed" and report["energy_spent"] == multiplier * 30
    assert game.lua.execute("return admitted,charges,exits") == (1, 1, 1)


def test_growth_reserves_energy_before_another_entry(game):
    game.lua.globals().energy = 90
    result = batch(game, 3, reserve_energy=45)
    assert result["reason"] == "insufficient_energy" and result["energy_spent"] == 30
    assert game.operations.count("enter") == 1 and game.lua.globals().energy == 60


def batch(game, target, difficulty=3, **kwargs):
    stage = q.TRAINING[game.group_id]
    game.lua.globals().expectedTier = difficulty
    game.lua.globals().initialTier = 1
    game.frames = [False, True, False, True] * 6
    return daily.run_training(game, category=stage.category, stage=stage.name, difficulty=difficulty,
                              target=target, **kwargs)


@pytest.mark.parametrize("game", list(q.TRAINING), indirect=True)
def test_all_desktop_stages_farm_three_copies_with_one_travel(game):
    events = []
    result = batch(game, 3, progress=events.append)
    assert result["reason"] == "completed" and result["copies"] == 3 and result["rounds"] == 2
    assert result["energy_spent"] == 90
    assert result["last"]["level_id"] == game.group_id * 10 + 3
    assert result["last"]["difficulty"] == 3
    assert game.lua.execute("return admitted, charges, exits, energy, table.concat(rates,',')") == (2, 2, 2, 150, "2,1")
    assert game.operations.count("submit") == 1 and game.operations.count("enter") == 2
    assert game.combat.call_count == 2
    assert [(e["rounds"],e["copies"],e["energy_spent"]) for e in events if e["phase"]=="settled"] == [
        (1,2,60), (2,3,90)]


@pytest.mark.parametrize("difficulty", range(1,7))
@pytest.mark.parametrize("target,balance,expected", [
    (1, 240, [1]), (2, 60, [2]), (3, 90, [2, 1]), (4, 240, [2, 2]), (5, 240, [2, 2, 1]),
    (8, 240, [2, 2, 2, 2]), (3, 59, [1]), (4, 89, [2]), (5, 119, [2, 1]), (1, 29, []), (4, 0, []),
])
def test_batch_tier_budget_and_default_double_selection(game, difficulty, target, balance, expected):
    game.lua.globals().energy = balance
    game.lua.globals().doubleDefault = True
    result = batch(game, target, difficulty)
    assert result["reason"] == ("completed" if sum(expected)==target else "insufficient_energy")
    assert result["copies"] == sum(expected) and result["rounds"] == len(expected)
    assert result["energy_spent"] == 30*sum(expected)
    assert game.lua.execute("return table.concat(rates,','),energy") == (
        ",".join(map(str,expected)), balance - result["energy_spent"])
    assert game.operations.count("enter") == game.operations.count("exit") == len(expected)
    if not expected:
        assert game.operations == []
        game.key_down.assert_not_called()


@pytest.mark.parametrize("step,change", [
    ("levels","tier.IsDungeonUnLock=function()return false end"),
    ("levels","tier.DungeonListData[3][1]=201012"),
    ("choose","tier.DungeonListData[3][2]=1"),
    ("enter","tier.CurDungeonId=201011"),
    ("enter","energy=59"),
])
def test_batch_never_substitutes_a_tier_or_enters_after_budget_changes(game, step, change):
    game.changes[step] = change
    with pytest.raises(TargetRuntimeError):
        batch(game, 3)
    assert game.lua.execute("return admitted,charges") == (0,0)


def test_batch_uncertain_second_receipt_does_not_retry(game):
    def lose_receipt(event):
        if event["phase"]=="settled":
            game.replies["claim"] = None
    with pytest.raises(TargetRuntimeError) as error:
        batch(game, 5, progress=lose_receipt)
    assert error.value.code == "input_result_unknown"
    assert error.value.detail["training_progress"]["copies"] == 2
    assert error.value.detail["daily_preparation"]["claim_submitted"] is None
    assert game.lua.execute("return admitted,charges,exits,energy") == (2,2,1,120)


def test_batch_refuses_a_previous_rounds_offer(game):
    def stale(event):
        if event["phase"]=="settled":
            game.changes["pending"]="info.AwardExpireTime=1797775039"
    with pytest.raises(TargetRuntimeError) as err:
        batch(game, 3, progress=stale)
    assert err.value.code=="daily_award"
    assert err.value.detail["training_progress"]["copies"]==2
    assert game.lua.execute("return admitted,charges,energy") == (2,1,180)


def test_batch_checks_assists_again_before_next_entry(game):
    def changed(event):
        if event["phase"]=="settled":
            game.lua.execute("defense=true")
    with pytest.raises(TargetRuntimeError) as err:
        batch(game, 3, progress=changed)
    assert err.value.code=="daily_assist"
    assert game.lua.execute("return admitted,charges,energy") == (1,1,180)


def test_batch_accepts_a_delayed_entrance_prompt_but_never_another_action(game, monkeypatch):
    interaction = []
    def delay(event):
        if event["phase"]=="settled" and event["rounds"]==1:
            game.lua.execute("prompt('领取奖励')")
            exchange = nav.bridge_io.exchange
            def update(*args, **kwargs):
                reply = exchange(*args, **kwargs)
                if kwargs["operation"]=="dungeon_interaction":
                    interaction.append(reply["result"])
                    if len(interaction)==1:
                        game.lua.execute("prompt('开启历练')")
                return reply
            monkeypatch.setattr(nav.bridge_io, "exchange", update)
    assert batch(game, 3, progress=delay)["copies"]==3
    assert interaction[:2]==["wait","interact"]


def test_cancel_after_first_settlement_starts_no_second_fight(game):
    import asyncio
    from threading import Event
    from packages.aura_core.scheduler.operation_scope import OperationScope
    stop = Event()
    def cancel(event):
        if event["phase"]=="settled":
            stop.set()
    with OperationScope(cancel_check=stop.is_set).activate(), pytest.raises(asyncio.CancelledError):
        batch(game, 5, progress=cancel)
    assert game.lua.execute("return admitted,charges,exits,energy") == (1,1,1,180)


@pytest.mark.parametrize("game", [20301], indirect=True)
def test_desktop_message_to_three_real_reward_units_in_replay(game, monkeypatch):
    from desktop import training, worker
    events = []
    game.frames *= 2
    game.lua.execute("energy=90 initialTier=1 expectedTier=3 doubleDefault=true")
    monkeypatch.setattr(worker,"probe",lambda: dict(connected=True,pid=111))
    monkeypatch.setattr(training.SilverCityBridgeAdapter,"open_session",lambda *_:game)
    monkeypatch.setattr(worker,"send",lambda kind,**kw:events.append((kind,kw["message"])))
    req = dict(command="training",confirmed=True,args=dict(category="手法积累",stage="英雄的道路",
                difficulty=3,target=3,auto_ultimate=False,auto_dodge=True,auto_parry=True,auto_skill=True))
    result = worker.execute(req)
    assert result["reason"]=="completed" and result["copies"]==3 and result["rounds"]==2
    assert result["last"]["level_id"]==203013 and result["energy_spent"]==90
    assert game.lua.execute("return table.concat(rates,','),energy,admitted,exits")==("2,1",0,2,2)
    assert game.combat.call_count==2 and all(not c.args[1].auto_ultimate for c in game.combat.call_args_list)
    assert any("第 2 场" in msg and "×1" in msg for _,msg in events)
    assert "3/3 份" in events[-1][1] and "90 精力" in events[-1][1]
    game.close.assert_called_once()


@pytest.mark.parametrize("tab,category,name", [(7, "重案回顾", "永恒与瞬息"), (3, "日常筹备", "资金筹集")])
def test_catalog_drift_rejected_before_any_card_action(game, tab, category, name):
    game.replies["catalog"] = f"catalog|9|{tab},20101,{category.encode().hex()},{name.encode().hex()},1,1"
    with pytest.raises(TargetRuntimeError, match="当前历练目录"):
        daily.run_daily(game)
    assert game.operations == ["open"]


@pytest.mark.parametrize("copies,initial", [(1, 1), (1, 2), (2, 1), (2, 2)])
def test_full_flow_selects_first_tier_and_one_payment(game, copies, initial):
    game.lua.globals().doubleDefault = initial == 2
    game.replies.update(tier="wait", offer="X/blocked", victory="wait", world="X/blocked")
    config = yaml.safe_load((PLAN / "config.yaml").read_text(encoding="utf8"))
    adapter = Mock()
    adapter.open_session.return_value = game
    result = daily_preparation(adapter, config, multiplier=copies)
    game.close.assert_called_once()
    assert result["status"] == "completed" and result["level_id"] == 201011
    assert result["energy_before_claim"] == 240 and result["energy_after"] == 240 - 30 * copies
    assert result["multiplier"] == copies and result["claimed"] is True
    assert result["rewards"][0] == dict(item_id=1, count=1600 * copies)
    assert game.operations == NAV_WRITES + ["choose", "enter"] + (["multiplier"] if initial != copies else []) + ["claim", "exit"]
    assert game.lua.execute("return admitted,charges,exits") == (1, 1, 1)
    assert result["navigation"]["point_id"] == 1112463
    assert game.key_down.call_args_list == game.key_up.call_args_list == [call("f2"), call("f"), call("f")]
    game.combat.assert_called_once()
    assert game.navigate.call_count == 2
    assert all(c.kwargs["fast_travel"] is False for c in game.navigate.call_args_list)


@pytest.mark.parametrize("change,code", [
    ("offense=true", "daily_assist"), ("defense=true", "daily_assist"),
    ("win()", "daily_pending"), ("energy=59", "daily_energy"), ("energy=20", "daily_energy"),
    ("info.State=1", "daily_locked"),
])
def test_no_travel_if_run_is_not_eligible(game, change, code):
    game.lua.execute(change)
    with pytest.raises(TargetRuntimeError) as exc:
        daily.run_daily(game, multiplier=2)
    assert exc.value.code == code
    game.key_down.assert_not_called()
    assert not game.operations


@pytest.mark.parametrize("step,change", [
    ("interaction", "row.ActionName='领取奖励'"),
    ("interaction", "menu.HandleMap={}"),
    ("levels", "tier.IsDungeonUnLock=function()return false end"),
    ("choose", "tier.DungeonListData[1][2]=2"),
    ("enter", "tier.CurDungeonId=201013"),
    ("enter", "cost.title='消耗 60'"),
    ("enter", "tier.GetCurDungeonContinuousTimes=function()return 2 end"),
    ("enter", "offense=true"),
    ("active", "active.CurrentDungeonID=201013"),
    ("pending", "info.AwardDungeonID=201013"),
    ("pending", "row.ActionName='开启历练'"),
    ("offer", "dialog.MultiRewardRate=3"),
    ("offer", "dialog.System.MultiCost=90"),
    ("offer", "energy=59"),
    ("offer", "panel.UMG_Popup_Slot_2.Txt_Content.title='60'"),
    ("claim", "dialog.bIsSelMultiple=false"),
    ("claim", "dialog.ControllerID=19"),
    ("claim", "dialog.System.DungeonID=201013"),
    ("claim", "info.AwardExpireTime=1797775040"),
    ("claim", "energy=180"),
    ("claim", "claim.disabled=true"),
    ("claim", "claim.parent:GetWidgetFromName('Text_Info').title='放弃奖励'"),
    ("claim", "popup()"),
])
def test_stale_or_unsafe_state_never_charges(game, step, change):
    game.changes[step] = change
    with pytest.raises(TargetRuntimeError):
        daily.run_daily(game, multiplier=2)
    assert not game.changes
    assert game.lua.globals().charges == 0
    if step in ("levels", "choose", "enter", "active"):
        game.combat.assert_not_called()


def test_missing_receipt_stops_without_retry(game):
    game.replies["claim"] = None
    with pytest.raises(TargetRuntimeError) as exc:
        daily.run_daily(game, multiplier=2)
    assert exc.value.code == "input_result_unknown"
    assert exc.value.detail["daily_preparation"]["claim_submitted"] is None
    assert game.lua.execute("return charges,energy") == (1, 180)
    assert game.operations.count("claim") == 1 and "exit" not in game.operations


@pytest.mark.parametrize("step,change,paid", [
    ("receipt", "energy=209", False),
    ("victory", "panel.controller.SysDungeonSettlementData.CurDungeonId=201013", True),
])
def test_no_repeat_when_payment_or_exit_cannot_be_confirmed(game, step, change, paid):
    game.changes[step] = change
    with pytest.raises(TargetRuntimeError) as exc:
        daily.run_daily(game)
    detail = exc.value.detail["daily_preparation"]
    assert detail["claim_submitted"] and detail["claimed"] is paid
    assert game.lua.execute("return charges,exits") == (1, 0)


def test_no_combat_if_wrong_interaction_or_manual_control(game):
    game.navigate.side_effect = TargetRuntimeError("movement_interrupted", "Manual control")
    with pytest.raises(TargetRuntimeError) as exc:
        daily.run_daily(game)
    assert exc.value.code == "movement_interrupted"
    game.key_down.assert_called_once_with("f2")
    game.combat.assert_not_called()


def test_usable_prompt_after_planner_rejects_final_adjustment(game):
    game.navigate.side_effect = [game.navigate.return_value,
                                 TargetRuntimeError("navigation_no_route", "no_feasible_prediction")]
    result = daily.run_daily(game)
    assert result["to_reward"]["planner_stop"] == "navigation_no_route"
    assert result["claimed"]


def test_settled_beside_corridor_needs_matching_height_and_prompt(game):
    game.navigate.side_effect = TargetRuntimeError("navigation_goal_layer", "edge")
    result = daily.run_daily(game)
    assert result["to_reward"]["planner_stop"] == "navigation_goal_layer" and result["claimed"]


@pytest.mark.parametrize("wrong_floor", [(95, 20, 240), (210, 20, 32)])
def test_reject_prompt_when_outside_corridor_and_goal_tolerance(game, wrong_floor):
    game.navigate.side_effect = TargetRuntimeError("navigation_goal_layer", "edge")
    mock_planner = daily.FastestPlanner().__enter__()
    mock_planner.surfaces.return_value["candidates"][0]["feet_cm"] = wrong_floor
    with pytest.raises(TargetRuntimeError, match="步行面"):
        daily.run_daily(game)
    game.key_down.assert_called_once_with("f2")


def test_no_f_if_planner_stops_without_prompt(game):
    game.frames = [False, False]
    game.navigate.side_effect = TargetRuntimeError("navigation_no_route", "no_feasible_prediction")
    with pytest.raises(TargetRuntimeError, match="互动提示"):
        daily.run_daily(game)
    game.key_down.assert_called_once_with("f2")


def test_no_reward_if_combat_stops(game):
    game.combat.return_value = dict(reason="approach_stalled")
    with pytest.raises(TargetRuntimeError, match="自动战斗中止"):
        daily.run_daily(game)
    assert game.operations == NAV_WRITES + ["choose", "enter"]
    assert game.key_down.call_args_list == game.key_up.call_args_list == [call("f2"), call("f")]


_TIP = """
panel.kind='UMG_GuideTips_2K_C'
panel.children={group}
hint=node('Text_Title',panel)
hint.GetText=function()return '蓝光攻击' end
wrap.kind='UMG_Common_Btn_Primary_Light_C'
lbl.GetText=function()return '确定' end
_SP.WorldStateSystem.GetCurrentWorldState=function()return 9 end
modules.InputSystem.GetCurrentInputState=function()return 13 end
active={SubSystemName='WorldRepeatableDungeonsGameplaySystem',CurrentDungeonID=201011,CurrentContinuousFightCount=1}
"""


@pytest.mark.parametrize("change,clicked", [
    ("", True), ("panel.kind='UMG_PauseMenu_C'", False), ("panel.name='OtherWindow'", False),
    ("hint.GetText=function()return '其它提示' end", False),
    ("lbl.GetText=function()return '开启辅助' end", False), ("active.CurrentDungeonID=201012", False),
    ("active=nil", False), ("popup()", False), ("btn.disabled=true", False),
])
def test_only_the_same_visible_combat_guide_can_be_confirmed(change, clicked):
    lua, run = lua_fixture(_SCENE + _TIP)
    assert run(q.guide_tip(201011)) == "blue|Test_C_9"
    assert lua.globals().clicks == 0
    lua.execute(change)
    assert (run(q.guide_tip(201011, confirm="Test_C_9")) == "confirmed") == clicked
    assert lua.globals().clicks == int(clicked)
