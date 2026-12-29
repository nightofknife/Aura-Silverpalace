"""Offline model, UI and dispatch tests. No game process or window is opened."""
from itertools import count, permutations
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import yaml

from packages.aura_core.scheduler.validation import InputValidator
from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import daily_rewards as rewards, reward_query as q
from test_silver_dungeon_navigation import lua_fixture


def test_task_and_desktop_defaults():
    from desktop import worker

    path = Path(__file__).resolve().parents[1] / "plans/silver_city/tasks/daily_rewards.yaml"
    task = yaml.safe_load(path.read_text(encoding="utf8"))
    assert task["meta"]["title"] == "日常奖励收取"
    assert task["steps"]["collect"]["action"] == "daily_rewards"
    validate = InputValidator(None).validate_inputs_against_meta
    defaults = dict(daily=True, battle_pass=True, property_income=True, preview=False, buy_property=True,
                    income=True, dispatch=True, mission=True, tier=True, events=True, levels=True,
                    group_order="property_income,daily,battle_pass", property_order="income,dispatch,buy_property",
                    daily_order="mission,tier", battle_pass_order="events,levels")
    assert validate(task["meta"]["inputs"], {}) == (True, defaults)
    assert worker.check_input("rewards", {}, confirmed=True) == defaults
    assert task["steps"]["collect"]["params"] == {k: "{{ inputs." + k + " }}" for k in defaults}
    with pytest.raises(ValueError, match="确认"):
        worker.check_input("rewards", {})
    purchase = dict(daily=False, battle_pass=False, property_income=True, buy_property=True)
    assert worker.check_input("rewards", purchase | {"preview": True})["buy_property"]
    with pytest.raises(ValueError, match="购买地产"):
        worker.check_input("rewards", purchase)
    assert worker.check_input("rewards", purchase, confirmed=True)["buy_property"]
    with pytest.raises(ValueError, match="至少开启"):
        worker.check_input("rewards", purchase | {"property_income": False}, confirmed=True)
    assert not worker.check_input("rewards", {"property_income": False})["property_income"]
    assert list(rewards.reward_plan(property_income=False)) == ["daily", "battle_pass"]
    assert list(rewards.reward_plan()) == ["property_income", "daily", "battle_pass"]
    for args in ({"daily": 1}, {"preview": "false"}, {"extra": True}, dict.fromkeys(q.GROUPS, False)):
        with pytest.raises(ValueError):
            worker.check_input("rewards", args)
    with pytest.raises(TargetRuntimeError):
        rewards.run_rewards(None, daily=False, battle_pass=False, property_income=False, preview=True)


@pytest.mark.parametrize("group,raw", [
    ("daily", "30|1,1|20||"), ("daily", "10||20||"), ("daily", "20|-1|||"), ("daily", "20||20||20"),
    ("battle_pass", "1,1,2"), ("battle_pass", "1,1,0|1,2,1"), ("battle_pass", ""),
    ("property_income", "-5"), ("property_income", "nan"),
])
def test_invalid_models(group, raw):
    with pytest.raises(ValueError):
        rewards.parse(group, raw)


def test_rollover_or_unrelated_updates_are_not_receipts():
    before = rewards.parse("daily", "60|3|20,40||")
    assert not rewards.receipt("mission", before, rewards.parse("daily", "0||||"))
    assert not rewards.receipt("mission", before, rewards.parse("daily", "80||20,40||"))
    assert not rewards.receipt("tier", before, rewards.parse("daily", "60|3|40||"))
    assert not rewards.receipt("battle_pass", rewards.parse("battle_pass", "11|3|0||30||"),
                               rewards.parse("battle_pass", "12|3|0||||30"))
    assert not rewards.receipt("property_income", dict(amount=30,last_claim=1), dict(amount=31,last_claim=2))


_SCENE = """
make_node=node
make_controller=controller
_SP.NetWork={GetPlayerUID=function()return 123 end}
UE.USlateBlueprintLibrary.LocalToViewport=function(_,g,v)return {X=v.X,Y=v.Y+(g.y or 0)} end
panel.kind='UMG_MainUIController_C'
UE.EWorldState={EWS_Normal=1}
UE.ELogicKey={LK_Key_F2=89,LK_Key_L=21}
_SP.WorldStateSystem={GetCurrentWorldState=function()return 1 end}
UE.UGameplayStatics.GetPlayerController=function()
 return {bShowMouseCursor=false,IsMoveInputIgnored=function()return false end}
end
keys={OpenDungeon=89,BattlePass=21,OpenMenu=62}
modules.InputSystem={GetCurrentInputState=function()return 1 end,
 SubSystems={InputSystem={ActionNameToLogicKeyByInputStateMap={keys}}}}
dm={DailyMissionInfo={SumActivePoint=20,MissionList={
 {QuestID=1,MaxProgress=1,CurProgress=1,IsGetActivePoint=true},
 {QuestID=2,MaxProgress=150,CurProgress=0,IsGetActivePoint=false},
 {QuestID=3,MaxProgress=3,CurProgress=3,IsGetActivePoint=false},
 {QuestID=6,MaxProgress=1,CurProgress=1,IsGetActivePoint=false}}},
 DailyMissionRewardInfo={}}
for i=1,5 do dm.DailyMissionRewardInfo[i]={NeedActivePoint=i*20,IsGetReward=false} end
modules.DailyMissions={SubSystems={DailyMissions=dm}}
bp={level=38,exp=200,events={{cfg={id=20001,need_count=1},progress=1,claimed=true}},
 rewards={{level=38,slots={{claimed=false,unlocked=true,reward_grade=0},
 {claimed=false,unlocked=true,reward_grade=1}}}}}
modules.BigMonthCard={SubSystems={Data={BigMonthCardInfo=bp,BigMonthCardPeriodInfo={period_id=2}}}}
income,intel=810,30
house={GetTotalCurrentIncome=function()return income end,LastClaimTime=0}
modules.House={SubSystems={HouseV2=house}}
modules.IntelCenter={SubSystems={Collect={GetTotalPendingIncome=function()return intel end}}}
modules.RealtySystem={ViewModel=vm}
function text(s)return {GetText=function()return s end,IsVisible=function()return true end} end
function widget(parent,kind,text,callback,y)
 local owner=node(kind,parent,kind)
 local r=node('root',owner)
 owner.WidgetTree={RootWidget=r}
 local label=node('Text_Info',r,'SPTextBlock')
 label.GetText=function()return text end
 local b=node('Btn_ClickArea',r,'SPButton')
 b.vis,b.y=0,y or 10
 b.OnClicked={Broadcast=function()clicks=clicks+1 if not stalled then callback() end end}
 return b
end
function clear(kind)
 panel.kind=kind
 panel.children={}
end
function daily()
 clear('UMG_DetectiveGuideUI_MainPanel_V2_C')
 panel.UMG_Common_Top={WBP_Common_Title={Txt_System={GetText=function()return '城中漫游' end}}}
 panel.Slot_Main=node('Slot_Main',panel)
 local inner=node('daily',panel.Slot_Main,'UMG_DetectiveGuide_DailyActive_Main_V2_C')
 local info=dm.DailyMissionInfo
 for i,v in ipairs(info.MissionList) do
  if not v.IsGetActivePoint then
   widget(inner,'DailyTask_C',v.CurProgress>=v.MaxProgress and '领取' or '前往',function()
    assert(v.CurProgress>=v.MaxProgress)
    v.IsGetActivePoint=true info.SumActivePoint=info.SumActivePoint+(v.QuestID==3 and 20 or 30)
    daily()
   end, i*50)
  end
 end
 for _,v in ipairs(dm.DailyMissionRewardInfo) do
  widget(inner,'DailyReward_C',tostring(v.NeedActivePoint),function()
   assert(not v.IsGetReward and info.SumActivePoint>=v.NeedActivePoint)
   v.IsGetReward=true
  end)
 end
end
function pass(events)
 clear('UMG_BigMonthCard_C')
 panel.UMG_Common_Top={WBP_Common_Title={Txt_Title=text('侦探行令'),Txt_System=text(events and '纪事' or '行录')}}
 local list={GetListItems=function()return 3 end}
 panel.Tab_PC={List_Tab=list}
 list.GetEntryWidgetFromItem=function(_,i)
  local row=node('Tab',panel)
  row.Btn_ClickArea=widget(row,'Tab_C','纪事',function()pass(i==1) end)
  return row
 end
 claim=widget(panel,'Collect_C','一键收取',function()
  if events then
   bp.events[1].claimed=true bp.level=38 bp.exp=200
   for _,s in ipairs(bp.rewards[1].slots) do s.unlocked=true end
  else
   for _,s in ipairs(bp.rewards[1].slots) do s.claimed=true end
  end
 end)
 panel.Btn_Reward=claim.parent.parent
 panel.Btn_Reward.name='Btn_Reward'
 panel.Btn_Reward.Btn_ClickArea=claim
 panel.Btn_Reward.Text_Info=text('一键收取')
 widget(panel,'Buy_C','购买等级',function()error('purchase')end)
end
function menu()
 clear('UMG_MainMenu_V2_C')
 widget(panel,'HouseEntry_C','地产',function()
  clear('UMG_RealtySystem_Main_C')
  panel.UMG_Common_Top={WBP_Common_Title={Txt_System=text('城市地产')}}
  local wrap=node('UMG_RS_CumulativeEarnings',panel)
  panel.UMG_RS_CumulativeEarnings=wrap
  local c=controller(panel,51)
  c.TotalIncome=income c.CumulativeEarnings=wrap
  wrap.Text_State=text('当前可领取')
  wrap.Text_CumulativeEarnings=text(tostring(income))
  wrap.Btn_Claim=widget(wrap,'Income_C','当前可领取',function()
   if creditIncome then funds[6]=funds[6]+income end
   income=0 intel=0 house.LastClaimTime=os.time()
  end)
  widget(panel,'Upgrade_C','升级',function()error('upgrade')end)
 end)
end
function press(key)
 if key=='f2' then daily()
 elseif key=='l' then pass()
 elseif key=='esc' and panel.kind=='UMG_MainUIController_C' then menu()
 elseif key=='esc' and panel.kind=='UMG_RealtySystem_Main_C' then menu()
 elseif key=='esc' then clear('UMG_MainUIController_C')
 else error(key) end
end
"""


@pytest.fixture
def game(monkeypatch):
    lua, run = lua_fixture(_SCENE)
    target = MagicMock()
    target.binding = SimpleNamespace(pid=3, hwnd=4)
    target.is_foreground.return_value = target.is_minimized.return_value = False
    keyboard = MagicMock()
    keyboard.press_key.side_effect = lua.globals().press
    menu = MagicMock()
    def create_menu(reader, shortcut):
        key = "esc" if shortcut.key == "Escape" else shortcut.key.lower()
        menu.enter.side_effect = lambda: keyboard.press_key(key)
        return menu
    monkeypatch.setattr(rewards, "WorldMenu", create_menu)
    monkeypatch.setattr("plans.silver_city.src.services.menu_cursor.settle", lambda *_: None)
    monkeypatch.setattr(rewards, "sleep", lambda _: None)
    monkeypatch.setattr(rewards, "monotonic", count(0, .25).__next__)
    monkeypatch.setattr(rewards, "Reader", lambda *_: MagicMock(request=lambda *_: "123"))
    task = rewards.RewardTask(target)
    writes = []

    def exchange(pid, data, *, operation, kind, mutating, timeout_ms):
        assert pid == 3 and data.count(b"\n") == 1 and len(data) <= 32768
        if operation == "status":
            return dict(ok=True, pid=pid, generation=1, payload={"id": "silver_city"})
        if mutating and b"X/close" in data:
            lua.globals().press("esc")
            return dict(ok=True, result="sent")
        if mutating:
            writes.append(data)
        else:
            assert b"Broadcast" not in data and b"JumpToTabUseIndex" not in data
        return dict(ok=True, result=run(data))

    monkeypatch.setattr(rewards.bridge_io, "exchange", exchange)
    return SimpleNamespace(lua=lua, query=run, task=task, keys=keyboard, writes=writes)


@pytest.mark.parametrize("name,title,ready", [
    ("Text_Title", "累计消耗10点空闲行程", True),
    ("Text_Title", "累计消耗150点精力", True),
    ("Text_Title", "是否消耗10点空闲行程", False),
    ("Text_Title", "累计消耗10点空闲行程购买", False),
    ("Text_Info", "累计消耗10点空闲行程", False),
])
def test_progress_label_in_completed_daily_row(game, name, title, ready):
    game.lua.globals().title = title
    game.lua.globals().field = name
    game.lua.execute("""
    dm.DailyMissionInfo.MissionList[4].IsGetActivePoint=true
    daily()
    local inner=panel.Slot_Main:GetChildAt(0)
    local row=inner:GetChildAt(1).WidgetTree.RootWidget
    local label=make_node(field,row,'SPTextBlock')
    label.GetText=function()return title end
    """)
    raw, state = game.task.read("daily")
    assert state["missions"] == [3]
    assert game.query(q.button("mission", raw)) == ("ready" if ready else "wait")
    assert not game.writes


def test_preview_does_not_navigate_or_click(game):
    summary = game.task.run(q.GROUPS, True)
    assert not game.writes and not game.keys.press_key.called
    assert summary["groups"]["daily"]["before"] == dict(points=20, missions=[3, 6], tiers=[20], pending=3,
                                                       collected=[1], claimed=[])
    assert summary["groups"]["battle_pass"]["before"]["pending"] == 2
    assert summary["groups"]["property_income"]["before"]["amount"] == 810


@pytest.mark.parametrize("foreground,minimized", [(True, False), (False, False), (False, True)])
def test_collect_recalculate_and_repeat(game, foreground, minimized):
    game.task.target.is_minimized.return_value = minimized
    game.task.target.is_foreground.return_value = foreground
    reports = game.task.run(q.GROUPS, False)["groups"]
    assert reports["daily"]["after"] == dict(points=70, missions=[], tiers=[], pending=0,
                                              collected=[1, 3, 6], claimed=[20, 40, 60])
    assert [r["action"] for r in reports["daily"]["receipts"]] == ["mission"]*2+["tier"]*3
    assert reports["battle_pass"]["receipts"] == [dict(action="battle_pass", slots=[380, 381], level=38, exp=200)]
    assert reports["property_income"]["after"]["amount"] == 0
    assert game.lua.globals().clicks == 8
    game.keys.reset_mock()
    game.writes.clear()
    again = game.task.run(q.GROUPS, False)
    assert not game.keys.press_key.called and not game.writes
    assert all(not r["receipts"] for r in again["groups"].values())


def test_timeout_is_not_retried(game):
    game.lua.execute("stalled=true")
    with pytest.raises(TargetRuntimeError) as e:
        game.task.run(["daily"], False)
    assert e.value.code == "input_result_unknown" and len(game.writes) == 1
    assert e.value.detail["daily_rewards"]["groups"]["daily"]["receipts"] == []


@pytest.mark.parametrize("failure", ["shortcut", "account", "world", "unknown"])
def test_only_unsent_shortcut_and_verified_world_can_be_deferred(game, monkeypatch, failure):
    error = ValueError("写入结果未知") if failure == "unknown" else rewards.ShortcutUnavailable("入口尚未就绪")
    menu = MagicMock()
    menu.enter.side_effect = error
    monkeypatch.setattr(rewards, "WorldMenu", lambda *_: menu)
    checks = []

    def world(reader):
        checks.append(reader.uid)
        if len(checks) == 2:
            if failure == "world":
                raise ValueError("无法确认大世界")
            if failure == "account":
                reader.uid = "999"

    monkeypatch.setattr("plans.silver_city.src.services.growth.resources._world", world)
    with pytest.raises(TargetRuntimeError) as caught:
        game.task.run(["daily"], False)
    exc = caught.value
    assert not game.writes and not game.keys.press_key.called
    assert exc.detail["group"] == "daily" and not exc.detail["daily_rewards"]["groups"]["daily"]["receipts"]
    assert checks == ([] if failure == "unknown" else ["123", "123"])
    if failure == "shortcut":
        assert exc.code == "rewards_deferred" and exc.detail["submitted"] is False
        assert exc.detail["returned_to_world"] is True
    else:
        assert exc.code != "rewards_deferred" and "returned_to_world" not in exc.detail


@pytest.mark.parametrize("scene", [
    "bp.rewards[1].slots[1].claimed=true", "claim.disabled=true", "popup()",
    "panel.Btn_Reward.Text_Info=text('购买等级')",
    "clear('UMG_BattlePass_Buy_C')",
])
def test_recheck_same_frame_before_claim(game, scene):
    game.lua.execute("pass()")
    raw = game.query(q.inspect("battle_pass"))
    assert game.query(q.button("battle_pass", raw)) == "ready"
    game.lua.execute(scene)
    assert game.query(q.button("battle_pass", raw, click=True)) != "sent"
    assert game.lua.globals().clicks == 0


def test_missing_data_is_not_no_rewards(game):
    game.lua.execute("dm.DailyMissionRewardInfo={}")
    with pytest.raises(TargetRuntimeError):
        game.task.run(["daily"], False)
    assert not game.writes and not game.keys.press_key.called


def test_manifest_loads_action_with_the_same_parameters(monkeypatch):
    from importlib import import_module
    from packages.aura_core.packaging.core.task_loader import TaskLoader
    from packages.aura_core.packaging.manifest.parser import ManifestParser

    plan = Path(__file__).resolve().parents[1] / "plans/silver_city"
    manifest = plan / "manifest.yaml"
    exports = yaml.safe_load(manifest.read_text(encoding="utf8"))["exports"]
    entry, = (row for row in exports["tasks"] if row["id"] == "daily_rewards")
    assert entry["source"] == "tasks/daily_rewards.yaml"
    loader = TaskLoader("silver_city", plan, ManifestParser.parse(manifest))
    task = loader.get_task_data(entry["id"])
    action, = (row for row in exports["actions"] if row["name"] == task["steps"]["collect"]["action"])
    assert {p["name"]: p["default"] for p in action["parameters"]} == {
        p["name"]: p["default"] for p in task["meta"]["inputs"]}
    module = import_module(action["module"])
    mock = MagicMock(return_value={"preview": True})
    monkeypatch.setattr(module, "resolve_runtime_config", lambda c: c)
    monkeypatch.setattr(module, "run_rewards", mock)
    assert getattr(module, action["function"])("cfg", preview=True, daily=False) == {"preview": True}
    defaults = {p["name"]: p["default"] for p in action["parameters"]}
    mock.assert_called_once_with("cfg", **(defaults | {"daily": False, "preview": True}))


def test_guide_resolves_daily_tab_by_module_and_localized_name(game):
    game.lua.execute("""
    daily()
    panel.Slot_Main:GetChildAt(0).kind='UMG_DetectiveGuideUI_CharacterGuideBook_C'
    local a={WidgetBP=panel,bIsShow=true,bOnControllerFadeInAnimationEndCalled=true,
     SystemFunctionTypeList={109,105},TabSelectIndex=1,JumpToTabUseIndex=function(_,i)assert(i==2) daily() end,
     DetectiveGuideSystem={GetSystemFunctionTypeConfig=function(_,id)
      if id==105 then return {SubModuleName='DetectiveGuideDailyActivity',TransID='城中漫游'} end end}}
    _SP.LocalizeUtil={GetLocalizeText=function(x)return x end}
    _SP.ModuleManager.CurrentModule.SubModules.DetectiveGuide={ViewModel={GetWidgetLuaObjectByUserWidget=function()return a end}}
    guideController=a
    """)
    assert game.query(q.PAGE) == "guide"
    game.lua.execute("guideController.bOnControllerFadeInAnimationEndCalled=false")
    assert game.query(q.READY_DAILY) == "wait"
    game.lua.execute("guideController.bOnControllerFadeInAnimationEndCalled=true")
    game.lua.execute("guideController.TabSelectIndex=2")
    assert game.query(q.READY_DAILY) == "wait" and game.query(q.OPEN_DAILY) == "wait"
    game.lua.execute("guideController.TabSelectIndex=1")
    assert game.query(q.READY_DAILY) == "ready"
    assert game.query(q.OPEN_DAILY) == "sent"
    assert game.query(q.PAGE) == "daily"
    assert game.query(q.READY_DAILY) == "daily"
    assert game.query(q.OPEN_DAILY) == "X/changed"


def test_disabled_categories_are_never_opened(game):
    game.lua.execute("dm.DailyMissionInfo=nil bp.level=0")
    summary = game.task.run(["property_income"], False)
    assert list(summary["groups"]) == ["property_income"]
    assert game.lua.globals().income == 0
    assert len(game.writes) == 2


def test_unknown_popup_does_not_receive_escape_or_lose_confirmed_progress(game):
    game.lua.execute("""
    oldpass=pass
    function pass()
     oldpass()
     local fn=claim.OnClicked.Broadcast
     claim.OnClicked.Broadcast=function()fn() popup() end
    end
    """)
    with pytest.raises(TargetRuntimeError) as e:
        game.task.run(["battle_pass", "property_income"], False)
    group = e.value.detail["daily_rewards"]["groups"]["battle_pass"]
    assert group["receipts"] == [dict(action="battle_pass", slots=[380, 381], level=38, exp=200)]
    game.keys.press_key.assert_called_once_with("l")
    assert game.lua.globals().income == 810


def test_disabled_or_wrong_context_never_gets_input(game):
    game.task.target.binding.hwnd += 1
    with pytest.raises(TargetRuntimeError, match="窗口已改变"):
        game.task.run(["daily"], False)
    game.task.target.binding.hwnd -= 1
    game.lua.execute("keys.OpenDungeon=71")
    with pytest.raises(TargetRuntimeError):
        game.task.run(["daily"], False)
    assert not game.keys.press_key.called and not game.writes


def test_changed_session_blocks_next_click(game):
    game.task.verify()
    game.task.generation += 1
    game.lua.execute("pass()")
    with pytest.raises(TargetRuntimeError) as e:
        game.task.click("battle_pass", game.query(q.inspect("battle_pass")))
    assert e.value.code == "rewards_bridge" and not game.writes


@pytest.mark.parametrize("name", ["BuyLevel_C", "SelectGift_C", "IntelIncome_C", "Upgrade_C"])
def test_unsafe_button_with_matching_label_is_rejected(game, name):
    game.lua.execute("pass()")
    game.lua.globals().claim.parent.parent.name = name
    raw = game.query(q.inspect("battle_pass"))
    assert game.query(q.button("battle_pass", raw, click=True)) == "X/label"
    assert game.lua.globals().clicks == 0


def test_earned_income_can_increase_but_not_decrease_before_click(game):
    game.lua.execute("menu()")
    game.lua.execute("income=811")
    assert game.query(q.button("menu", "810|30|0|0")) == "ready"
    game.lua.execute("income=1")
    assert game.query(q.button("menu", "810|30|0|0", click=True)) == "X/changed"
    assert game.lua.globals().clicks == 0



def test_desktop_routes_through_real_service_offline(game, monkeypatch):
    from threading import Event
    from desktop import worker

    progress = []
    monkeypatch.setattr(worker, "send", lambda kind, message: progress.append(message))
    monkeypatch.setattr(worker, "probe", lambda: {"connected": True, "pid": 3})
    monkeypatch.setattr(rewards.SilverCityWindow, "create", lambda *_: game.task.target)
    request = dict(command="rewards", args=dict(daily=False, battle_pass=True, property_income=False))
    status, result = worker.run_one(request, Event())
    assert status == "result" and result["groups"]["battle_pass"]["summary"] == "已领 0 项纪事、2 份等级奖励"
    assert progress and game.lua.globals().clicks == 1
    assert game.lua.globals().income == 810
    game.lua.execute("stalled=true")
    status, error = worker.run_one(dict(command="rewards", args={"property_income": False}), Event())
    assert status == "error" and error["code"] == "input_result_unknown"
    assert error["groups"]["daily"]["receipts"] == []
    assert game.lua.globals().clicks == 2


def test_desktop_stop_before_first_action(game, monkeypatch):
    from threading import Event
    from desktop import worker

    monkeypatch.setattr(worker, "probe", lambda: {"connected": True, "pid": 3})
    monkeypatch.setattr(rewards.SilverCityWindow, "create", lambda *_: game.task.target)
    stopped = Event()
    stopped.set()
    status, _ = worker.run_one(dict(command="rewards", args={}), stopped)
    assert status == "stopped"
    assert not game.keys.press_key.called and not game.writes



def test_real_daily_bulk_grants_and_obtain_dialog(game):
    game.lua.execute("""
    local normal=press
    function press(key)
     if key=='esc' and dialog then
      dialog.vis=1 dialog=nil return
     end
     normal(key)
     if key~='f2' then return end
     local inner=panel.Slot_Main:GetChildAt(0)
     local first=inner:GetChildAt(1).WidgetTree.RootWidget:GetChildAt(1)
     first.OnClicked.Broadcast=function()
      local info=dm.DailyMissionInfo
      info.MissionList[3].IsGetActivePoint=true info.MissionList[4].IsGetActivePoint=true
      info.SumActivePoint=70
     end
     local tier=inner:GetChildAt(3).WidgetTree.RootWidget:GetChildAt(1)
     tier.OnClicked.Broadcast=function()
      for i=1,3 do dm.DailyMissionRewardInfo[i].IsGetReward=true end
      dialog=make_node('items',layer,'UMG_Common_ObtainItemsUI_C',768)
     end
    end
    """)
    game.keys.press_key.side_effect = game.lua.globals().press
    result = game.task.run(["daily"], False)["groups"]["daily"]
    assert result["receipts"] == [
        dict(action="mission", missions=[3, 6], points=50), dict(action="tier", tiers=[20, 40, 60])]
    assert game.query(q.PAGE) == "world"
    assert len(game.writes) == 2


def test_detective_pass_collects_events_then_new_unlocked_slots(game):
    game.lua.execute("""
    bp.level=37 bp.exp=400
    bp.events[1].claimed=false
    for _,s in ipairs(bp.rewards[1].slots) do s.unlocked=false end
    """)
    result = game.task.run(["battle_pass"], False)["groups"]["battle_pass"]
    assert result["before"]["events"] == [20001] and result["before"]["slots"] == []
    assert result["receipts"] == [
        dict(action="events", events=[20001], level=38, exp=200),
        dict(action="battle_pass", slots=[380, 381], level=38, exp=200)]
    assert len(game.writes) == 4 and game.query(q.PAGE) == "world"


def test_locked_pass_track_and_incomplete_event_are_skipped(game):
    game.lua.execute("""
    bp.events[1].claimed=false bp.events[1].progress=0
    bp.rewards[1].slots[1].claimed=true bp.rewards[1].slots[2].unlocked=false
    """)
    report = game.task.run(["battle_pass"], False)["groups"]["battle_pass"]
    assert report["before"]["pending"] == 0 and not game.writes
    game.keys.press_key.assert_not_called()


def test_property_combined_receipt_and_cooldown(game):
    result = game.task.run(["property_income"], False)["groups"]["property_income"]
    assert result["receipts"] == [dict(action="property_income", decrease=810, intel_decrease=30)]
    game.lua.execute("income=88 intel=6")
    game.keys.reset_mock()
    game.writes.clear()
    report = game.task.run(["property_income"], False)["groups"]["property_income"]
    assert "冷却中" in report["summary"] and report["before"]["pending"] == 0
    game.keys.press_key.assert_not_called()
    assert not game.writes


def test_pass_transition_and_obsolete_data_do_not_authorize_click(game):
    game.lua.execute("pass() fx=make_node('fx',layer,'UMG_BigMonthCard_Levelup_C',6)")
    assert game.query(q.PAGE) == "wait"
    game.lua.execute("fx.vis=1")
    raw = game.query(q.inspect("battle_pass"))
    game.lua.execute("_SP.ModuleManager.CurrentModule.SubModules.BigMonthCard.SubSystems.Data.BigMonthCardPeriodInfo.period_id=3")
    assert game.query(q.button("battle_pass", raw, click=True)) == "X/changed"
    assert game.lua.globals().clicks == 0


@pytest.mark.parametrize("initial", ["nil", "{}"])
def test_cold_pass_can_load_late_after_world_transition(game, monkeypatch, initial):
    game.lua.execute("data=_SP.ModuleManager.CurrentModule.SubModules.BigMonthCard.SubSystems.Data "
                     "data.BigMonthCardInfo=" + initial)
    assert game.query(q.inspect("battle_pass")) == "unloaded"
    waits = []

    def settle(delay):
        if delay == .15:
            waits.append(delay)
            if len(waits) == 25:
                game.lua.execute("data.BigMonthCardInfo=bp")

    monkeypatch.setattr(rewards, "sleep", settle)
    report = game.task.run(["battle_pass"], False)["groups"]["battle_pass"]
    assert report["before"]["pending"] and not report["after"]["pending"]
    assert len(report["receipts"]) == len(game.writes) == 1
    assert game.query(q.PAGE) == "world"


@pytest.mark.parametrize("blocked", [False, True])
def test_unloaded_pass_requires_verified_close_before_deferral(game, monkeypatch, blocked):
    game.lua.execute("data=_SP.ModuleManager.CurrentModule.SubModules.BigMonthCard.SubSystems.Data "
                     "data.BigMonthCardInfo={}")
    if blocked:
        monkeypatch.setattr(rewards, "sleep", lambda delay: game.lua.execute("popup()") if delay == .15
                            and game.query(q.PAGE) == "battle_pass" else None)
    world = MagicMock()
    monkeypatch.setattr("plans.silver_city.src.services.growth.resources._world", world)
    with pytest.raises(TargetRuntimeError) as failure:
        game.task.run(["battle_pass"], False)
    exc = failure.value
    group = exc.detail["daily_rewards"]["groups"]["battle_pass"]
    assert group["after"] == dict(unloaded=True, pending=None) and not group["receipts"]
    game.keys.press_key.assert_called_once_with("l")
    assert not game.writes
    if blocked:
        assert exc.code == "rewards_rejected" and not world.called
        assert game.query(q.PAGE).startswith("X/blocked")
    else:
        assert exc.code == "rewards_deferred" and world.call_count == 2
        assert game.query(q.PAGE) == "world" and exc.detail["submitted"] is False


def test_pass_missing_title_waits_and_partial_model_is_not_an_empty_pass(game):
    game.lua.execute("pass() panel.UMG_Common_Top=nil bp.level=nil")
    assert game.query(q.PAGE) == "wait"
    assert game.query(q.inspect("battle_pass")) == "X/model"
    assert game.lua.globals().clicks == 0



@pytest.mark.parametrize("label,expected", [("04:58后可领取收益", "cooldown"), ("升级", "X/label")])
def test_realty_panel_is_final_authority(game, label, expected):
    game.lua.execute("menu()")
    raw = game.query(q.inspect("property_income"))
    assert game.query(q.button("menu", raw, click=True)) == "sent"
    game.lua.execute(f"panel.UMG_RS_CumulativeEarnings.Text_State=text('{label}')")
    assert game.query(q.button("property_income", raw, click=True)) == expected
    assert game.lua.globals().income == 810 and game.lua.globals().intel == 30



def test_realty_waits_for_separate_intel_acknowledgement(game, monkeypatch):
    before = rewards.parse("property_income", "1651|66|1000|0")
    samples = iter(("0|66|1336|300", "0|66|1336|300", "4|0|1336|299"))

    def read(group):
        raw = next(samples)
        return raw, rewards.parse(group, raw)

    monkeypatch.setattr(game.task, "read", read)
    _, after, change = game.task.confirm("property_income", "property_income", before)
    assert after["intel"] == 0 and change == dict(action="property_income", decrease=1651, intel_decrease=66)
    assert not game.writes and not game.keys.press_key.called


@pytest.mark.parametrize("recover", [True, False])
def test_income_invalid_model_after_click_never_repeats_claim(game, recover):
    game.lua.execute("""
    invalidReads=0
    house.GetTotalCurrentIncome=function()
     if house.LastClaimTime>0 and invalidReads<limit then
      invalidReads=invalidReads+1 return -1
     end
     return income
    end
    """)
    game.lua.globals().limit = 4 if recover else 1000
    if recover:
        report = game.task.run(["property_income"], False)["groups"]["property_income"]
        assert report["receipts"] == [dict(action="property_income", decrease=810, intel_decrease=30)]
        assert game.lua.globals().invalidReads == 4
    else:
        with pytest.raises(TargetRuntimeError) as error:
            game.task.run(["property_income"], False)
        assert error.value.code == "input_result_unknown"
        assert error.value.detail["reason"] == "X/model"
    assert game.lua.globals().clicks == 2  # Open realty once, press claim once.


def test_income_model_before_click_is_still_strict(game):
    game.lua.execute("house.GetTotalCurrentIncome=function()return -1 end")
    with pytest.raises(TargetRuntimeError) as error:
        game.task.run(["property_income"], False)
    assert error.value.detail["reason"] == "X/model" and not game.writes


@pytest.mark.parametrize("recover", [True, False])
def test_pass_tab_animation_waits_only_on_read_probes(game, recover):
    game.lua.execute("""
    bp.events[1].claimed=false
    for _,s in ipairs(bp.rewards[1].slots) do s.claimed=true end
    badFrames=0
    local base=UE.USlateBlueprintLibrary.LocalToViewport
    UE.USlateBlueprintLibrary.LocalToViewport=function(world,g,v)
     local point=base(world,g,v)
     if g==claim and panel.UMG_Common_Top.WBP_Common_Title.Txt_System:GetText()=='纪事'
      and badFrames<limit then
       if v.X==0 then badFrames=badFrames+1 end
       point.Y=point.Y+9999
     end
     return point
    end
    """)
    game.lua.globals().limit = 3 if recover else 1000
    if recover:
        report = game.task.run(["battle_pass"], False)["groups"]["battle_pass"]
        assert game.lua.globals().badFrames == 3
        assert [row["action"] for row in report["receipts"]] == ["events"]
        assert game.lua.globals().clicks == 2
    else:
        with pytest.raises(TargetRuntimeError) as error:
            game.task.run(["battle_pass"], False)
        assert error.value.code == "rewards_timeout" and error.value.detail["actual"] == "X/bounds"
        assert game.lua.globals().clicks == 1  # Tab only.


_DISPATCH_SCENE = """
assignments={
 [11]={HouseID=11,DispatchState=3,StartDispatchTime=10,EndDispatchTime=20,DispatchedCharacterList={101,102}},
 [12]={HouseID=12,DispatchState=3,StartDispatchTime=10,EndDispatchTime=20,DispatchedCharacterList={103}},
 [13]={HouseID=13,DispatchState=2,StartDispatchTime=10,EndDispatchTime=10,DispatchedCharacterList={104}},
 [14]={HouseID=14,DispatchState=2,StartDispatchTime=10,EndDispatchTime=os.time()+300,DispatchedCharacterList={105}}}
snapshot={}
_SP.ModuleManager.CurrentModule.SubModules.House.SubSystems.HouseDispatch={
 GatAllDispatchInfoConst=function()return assignments end,
 IsDispatchFinished=function(_,id)return assignments[id].EndDispatchTime<=os.time() end,
 GetLastDispatchSnapshotConst=function()return snapshot end}
normal_menu=menu
function menu()
 normal_menu()
 local entry=panel:GetChildAt(0).WidgetTree.RootWidget:GetChildAt(1)
 local enter=entry.OnClicked.Broadcast
 entry.OnClicked.Broadcast=function()
  enter()
  local e=make_node('UMG_RS_Btn_Deploy',panel)
  panel.UMG_RS_Btn_Deploy=e
  e.Text_ClaimTips=text('协助完成，可领取奖励')
  e.Btn_Click=widget(e,'HouseDispatchClaim_C','协助完成，可领取奖励',function()
   local report=make_node('report',layer,'UMG_RealtySystem_Popup_Settlement_V2_C',768)
   local c=make_controller(report,52)
   c.PatrolOverviewUIDataList={}
   report.UMG_BattleResults_Title_Victory={Text_Title=text('协助报告')}
   for _,id in ipairs({11,12}) do
    snapshot[id]=assignments[id].DispatchedCharacterList
    table.insert(c.PatrolOverviewUIDataList,{HouseID=id,HouseDispatchInfo=assignments[id]})
    if not partial or id==11 then assignments[id]={HouseID=id,DispatchState=1} end
   end
   if changed then snapshot[11]={111,102} end
   if mismatch then c.PatrolOverviewUIDataList[1].HouseID=99 end
   report.Btn_1={Text_Info=text('一键协助')}
   report.Btn_1.Btn_ClickArea=widget(report,'HouseDispatchRepeat_C','一键协助',function()
    for id,team in pairs(snapshot) do
     local v=assignments[id]
     v.DispatchState=2 v.StartDispatchTime=os.time() v.EndDispatchTime=os.time()+43200
     v.DispatchedCharacterList=team
    end
    report.vis=1
   end)
  end)
 end
end
"""


def test_dispatch_preview_is_read_only(game):
    game.lua.execute(_DISPATCH_SCENE)
    report = game.task.run(["property_income"], True)["groups"]["property_income"]
    assert report["dispatch"]["due"] == 2
    assert not game.writes and not game.keys.press_key.called


@pytest.mark.parametrize("cooldown", [True, False])
def test_dispatch_repeat_once_with_same_teams(game, cooldown):
    game.lua.execute(_DISPATCH_SCENE)
    if cooldown:
        game.lua.execute("house.LastClaimTime=os.time()")
    report = game.task.run(["property_income"], False)["groups"]["property_income"]
    assert [r["action"] for r in report["receipts"]] == (
        ([] if cooldown else ["property_income"]) + ["dispatch_claim", "dispatch_repeat"])
    state = report["dispatch"]
    assert state["after"]["14"] == state["before"]["14"]
    for house in ("11", "12"):
        assert state["after"][house]["team"] == state["before"][house]["team"]
        assert not state["after"][house]["done"]
    game.writes.clear()
    game.task.run(["property_income"], False)
    assert not game.writes


def test_menu_failure_after_rent_and_renewal_keeps_confirmed_receipts(game, monkeypatch):
    game.lua.execute(_DISPATCH_SCENE)
    close = game.task.close

    def fail_after_close(*args):
        close(*args)
        raise ValueError("返回时无法确认菜单")

    monkeypatch.setattr(game.task, "close", fail_after_close)
    with pytest.raises(TargetRuntimeError) as failure:
        game.task.run(["property_income"], False, buy_property=True)
    exc = failure.value
    assert exc.code == "rewards_navigation" and "submitted" not in exc.detail
    group = exc.detail["daily_rewards"]["groups"]["property_income"]
    assert [r["action"] for r in group["receipts"]] == ["property_income", "dispatch_claim", "dispatch_repeat"]
    assert "purchase" not in group and game.lua.globals().income == 0
    assert game.query(q.PAGE) == "world"


@pytest.mark.parametrize("flag", ["changed", "partial", "mismatch"])
def test_dispatch_never_repeat_after_unconfirmed_claim_or_changed_team(game, flag):
    game.lua.execute(_DISPATCH_SCENE + flag + "=true house.LastClaimTime=os.time()")
    with pytest.raises(TargetRuntimeError) as error:
        game.task.run(["property_income"], False)
    report = error.value.detail["daily_rewards"]["groups"]["property_income"]
    assert len(report["receipts"]) == int(flag != "partial")
    assert game.lua.globals().clicks == 2


def test_dispatch_rechecks_roster_in_click_frame(game):
    dispatch = rewards.house_dispatch
    game.lua.execute(_DISPATCH_SCENE + "menu()")
    raw, rows = dispatch.read(game.task)
    game.lua.execute("panel:GetChildAt(0).WidgetTree.RootWidget:GetChildAt(1).OnClicked:Broadcast()")
    original = dispatch.finished(rows)
    assert game.query(dispatch.button("dispatch_claim", raw, original)) == "ready"
    game.lua.execute("assignments[11].DispatchedCharacterList={201,202}")
    assert game.query(dispatch.button("dispatch_claim", raw, original, click=True)) == "X/changed"
    assert game.lua.globals().clicks == 1


def test_unreadable_dispatch_does_not_disable_passive_income(game):
    game.lua.execute(_DISPATCH_SCENE + "assignments[11].DispatchedCharacterList={}")
    report = game.task.run(["property_income"], False)["groups"]["property_income"]
    assert "派遣状态未知" in report["summary"]
    assert [r["action"] for r in report["receipts"]] == ["property_income"]


_ESTATES = """
local mods=_SP.ModuleManager.CurrentModule.SubModules
local hm=mods.House
funds={[6]=100,[17]=932912}
local dt={P_HouseTable={},P_MoneyTable={[6]={MoneyType=6,ItemID=21000000},[17]={MoneyType=17,ItemID=21100008}}}
_SP.DataManager={DataTableMap=dt}
mods.PlayerDetailDataModule={GetItemCount=function(_,id)return funds[id==21000000 and 6 or 17] end}
mods.Popup=mods.RealtySystem
stock={}
house.HouseData=stock
local function add(id,kind,name,price,owned,locked)
 local coin=kind==5 and 17 or 6
 stock[id]={HouseID=id,HouseType=kind,Price=price,PriceMoneyType=coin,name=name,owned=owned,locked=locked,
   IsToBePurchased=function(self)return not self.owned end}
 dt.P_HouseTable[id]={ID=id,HouseType=kind,Price=price,PriceMoneyType=coin}
end
add(1,3,'地标甲',80)
add(2,2,'街区',50)
add(3,1,'中心',20,false,true)
add(4,5,'青藤小居',800000)
add(5,5,'望塔公馆',1500000)
add(6,3,'地标乙',1,true)
add(7,4,'情报站',5)
add(8,2,'条件未满足',1)
function hm:IsOwnedHouse(id)return stock[id].owned==true end
function hm:IsUnlockHouse(id)return not stock[id].locked end
function hm:GetHouseBusinessName(id)return stock[id].name end
function hm:GetHousePriceMoneyType(id)return stock[id].PriceMoneyType end
function hm:GetHousePriceMoneyAmount(id)return funds[stock[id].PriceMoneyType] end
function hm:IsSatisfyHouseBuyPrice(id)return self:GetHousePriceMoneyAmount(id)>=stock[id].Price end
function hm:IsSatisfyHouseBuyProperty(id)return id~=7 end
function hm:IsSatisfyHouseBuyUnlockCondition(id)return id~=8 end
function hm:CheckCanBuyHouse(id)return 0 end
function hm:GetHousePriceRichImgID(id)
 return stock[id].HouseType==5 and 'Currency_21100008' or 'Currency_RealtySystem'
end
payments=0
function hm:OpenHouseDetailByID(id)
 local item=stock[id]
 local coin=item.PriceMoneyType
 local typename=({'PrimaryEstate','NearbyEstate','Landmark','IntelEstate','InteriorEstate'})[item.HouseType]
 clear('UMG_RealtySystem_DetailsScreen_C')
 panel.UMG_Common_Top={WBP_Common_Title={Txt_System=text('建筑详情'),Txt_Title=text('城市地产')}}
 local c=make_controller(panel,40)
 c.CurrencyType=coin
 c.RealtyDetailSystem={GetHouseID=function()return id end}
 local e=make_node('estate',panel)
 panel['UMG_RS_Details_'..typename]=e
 e.UMG_RS_Show={Text_Name=text(item.name)}
 e.UMG_RS_Item_Price=make_node('price',e)
 local price=item.Price==800000 and '800,000' or tostring(item.Price)
 e.UMG_RS_Item_Price.Text_Price=text(wrongPrice and '999' or price)
 local buy=make_node('buy',e)
 e.Btn_Purchasable=buy
 buy.Text_Info=text(item.HouseType==5 and '购置' or '资助')
 local function pay()
  payments=payments+1
  if not noOwnership then item.owned=true end
  funds[coin]=funds[coin]-item.Price+(wrongDebit and 1 or 0)
  if id==2 then stock[3].locked=false end
 end
 buy.Btn_ClickArea=widget(buy,'Buy_C','购置',function()
  if direct and coin==6 then pay() return end
  local popup=make_node('dialog',layer,'UMG_Popup_Decision_C',999)
  local controller=make_controller(popup,41)
  controller.luaObject=wrongOwner and {} or c
  local terms='是否花费<img id="'..hm:GetHousePriceRichImgID(id)..'"/><Highlight>'..price..
   '</>购买<Highlight>'..item.name..'</>？'
  popup.TextBlock_Content=text(wrongTerms or terms)
  local bar=make_node('buttons',popup)
  popup.UMG_Popup_Bottom_Button=bar
  bar.Btn_2={Text_Info=text('取消')}
  bar.Btn_1={Text_Info=text('确认'),Btn_ClickArea=widget(bar,'Buy_C','确认',function()
   pay() popup.vis=1
  end)}
  if changedBalance then funds[coin]=funds[coin]+1 end
 end)
end
"""


@pytest.fixture
def estates(game, monkeypatch):
    monkeypatch.setattr(rewards.house_purchase, "sleep", lambda _: None)
    monkeypatch.setattr(rewards.house_purchase, "monotonic", count(0, .25).__next__)
    game.lua.execute(_ESTATES)
    return game


def test_property_preview_lists_every_status_without_writes(estates):
    groups = estates.task.run(["property_income"], True, buy_property=True)["groups"]
    assert list(groups) == ["property_income"]
    result = groups["property_income"]["purchase"]
    assert result["before"] == result["after"] == dict(owned=1, unowned=7, pending=3,
                                                       balances={6: 100, 17: 932912})
    assert {x["id"]: x["state"] for x in result["properties"]} == {
        1: "ready", 2: "ready", 3: "locked", 4: "ready", 5: "funds", 6: "owned", 7: "attribute", 8: "condition"}
    assert not estates.writes and not estates.keys.press_key.called


@pytest.mark.parametrize("direct", ["true", "false"])
def test_property_rescans_unlocks_and_spends_both_wallets_once(estates, direct):
    estates.lua.execute("house.LastClaimTime=os.time() direct=" + direct)
    report = estates.task.run(["property_income"], False, buy_property=True)["groups"]["property_income"]["purchase"]
    assert [x["id"] for x in report["receipts"]] == [2, 3, 4]
    assert report["after"] == dict(owned=4, unowned=4, pending=0, balances={6: 30, 17: 132912})
    assert estates.lua.globals().income == 810 and estates.lua.globals().payments == 3
    assert estates.query(q.PAGE) == "world"
    estates.writes.clear()
    estates.task.run(["property_income"], False, buy_property=True)
    assert not estates.writes


def test_purchase_uses_income_after_dispatch_and_before_daily(estates):
    estates.lua.execute(_DISPATCH_SCENE + """
      funds[6]=0 funds[17]=0 creditIncome=true
      local original=_SP.ModuleManager.CurrentModule.SubModules.House.OpenHouseDetailByID
      function _SP.ModuleManager.CurrentModule.SubModules.House:OpenHouseDetailByID(id)
       assert(income==0 and intel==0 and assignments[11].DispatchState==2 and assignments[12].DispatchState==2)
       assert(dm.DailyMissionInfo.SumActivePoint==20)
       original(self,id)
      end
    """)
    groups = estates.task.run(["property_income", "daily"], False, buy_property=True)["groups"]
    assert list(groups) == ["property_income", "daily"]
    report = groups["property_income"]
    assert [row["action"] for row in report["receipts"]] == ["property_income", "dispatch_claim", "dispatch_repeat"]
    assert report["purchase"]["before"]["balances"][6] == 810
    assert [row["id"] for row in report["purchase"]["receipts"]] == [2, 3, 1]
    assert report["purchase"]["after"]["balances"][6] == 660
    assert groups["daily"]["after"]["points"] == 70


def test_unsent_menu_after_purchase_is_not_deferred_or_retried(estates, monkeypatch):
    menu = MagicMock()
    menu.enter.side_effect = rewards.ShortcutUnavailable("收租入口尚未就绪")
    monkeypatch.setattr(rewards, "WorldMenu", lambda *_: menu)
    with pytest.raises(TargetRuntimeError) as failure:
        estates.task.run(["property_income"], False, buy_property=True, property_order="buy_property,income,dispatch")
    exc = failure.value
    assert exc.code == "rewards_navigation" and "submitted" not in exc.detail
    group = exc.detail["daily_rewards"]["groups"]["property_income"]
    assert [r["id"] for r in group["purchase"]["receipts"]] == [2, 3, 4]
    assert estates.lua.globals().payments == 3 and estates.lua.globals().income == 810
    menu.enter.assert_called_once()


def test_purchase_requires_parent_and_explicit_opt_in(estates):
    with pytest.raises(TargetRuntimeError):
        estates.task.run(["buy_property"], False)
    with pytest.raises(TargetRuntimeError):
        estates.task.run(["daily"], False, buy_property=True)
    assert not estates.writes
    report = estates.task.run(["property_income"], False)["groups"]["property_income"]
    assert "purchase" not in report and estates.lua.globals().payments == 0


def test_worker_passes_purchase_as_income_option(estates, monkeypatch):
    from threading import Event
    from desktop import worker

    monkeypatch.setattr(worker, "send", lambda *args, **kwargs: None)
    monkeypatch.setattr(worker, "probe", lambda: {"connected": True, "pid": 3})
    monkeypatch.setattr(rewards.SilverCityWindow, "create", lambda *_: estates.task.target)
    args = dict(property_income=True, daily=False, battle_pass=False)
    status, result = worker.run_one(dict(command="rewards", args=args, confirmed=True), Event())
    assert status == "result" and list(result["groups"]) == ["property_income"]
    income = result["groups"]["property_income"]
    assert income["after"]["amount"] == 0
    assert len(income["purchase"]["receipts"]) == 3
    assert "本次购买 3 处" in income["summary"]


def test_worker_honors_both_order_levels_and_disabled_steps(estates, monkeypatch):
    from threading import Event
    from desktop import worker

    monkeypatch.setattr(worker, "send", lambda *args, **kwargs: None)
    monkeypatch.setattr(worker, "probe", lambda: {"connected": True, "pid": 3})
    monkeypatch.setattr(rewards.SilverCityWindow, "create", lambda *_: estates.task.target)
    args = dict(group_order="battle_pass,daily,property_income", daily_order="tier,mission",
                property_order="buy_property,income,dispatch", dispatch=False, income=False,
                levels=False, events=True)
    status, result = worker.run_one(dict(command="rewards", args=args, confirmed=True), Event())
    assert status == "result"
    groups = result["groups"]
    assert list(groups) == ["battle_pass", "daily", "property_income"]
    assert groups["battle_pass"]["steps"] == ["events"] and not groups["battle_pass"]["receipts"]
    assert [x["action"] for x in groups["daily"]["receipts"]] == ["tier", "mission", "mission"]
    assert groups["property_income"]["steps"] == ["buy_property"]
    assert estates.lua.globals().payments == 3 and estates.lua.globals().income == 810


@pytest.mark.parametrize("change", ["stalled=true", "partial=true"])
def test_incomplete_income_or_dispatch_blocks_purchase(estates, change):
    estates.lua.execute(_DISPATCH_SCENE + change)
    with pytest.raises(TargetRuntimeError) as exc:
        estates.task.run(["property_income"], False, buy_property=True)
    assert "purchase" not in exc.value.detail["daily_rewards"]["groups"]["property_income"]
    assert estates.lua.globals().payments == 0


@pytest.mark.parametrize("change", ["wrongPrice=true", "wrongTerms='是否购买其他商品？'", "wrongOwner=true",
                                     "changedBalance=true", "stock[2].Price=60"])
def test_property_no_payment_when_quote_or_dialog_changes(estates, change):
    estates.lua.execute(change)
    with pytest.raises(TargetRuntimeError):
        estates.task.run(["property_income"], False, buy_property=True)
    assert estates.lua.globals().payments == 0


@pytest.mark.parametrize("change", ["noOwnership=true", "wrongDebit=true"])
def test_property_never_retries_unknown_payment(estates, change):
    estates.lua.execute(change)
    with pytest.raises(TargetRuntimeError) as exc:
        estates.task.run(["property_income"], False, buy_property=True)
    assert exc.value.code == "input_result_unknown"
    report = exc.value.detail["daily_rewards"]["groups"]["property_income"]
    assert report["receipts"][0]["action"] == "property_income"
    assert not report["purchase"]["receipts"]
    assert "已收取房产" in report["summary"] and "请核对游戏" in report["summary"]
    assert estates.lua.globals().payments == 1


@pytest.mark.parametrize("bad", [
    dict(group_order="property_income,daily,daily"),
    dict(group_order="daily,battle_pass"),
    dict(property_order="income,mission,buy_property"),
    dict(daily_order="tier,events"),
    dict(battle_pass_order="levels,levels"),
    dict(group_order=["property_income", "daily", "battle_pass"]),
    dict(events=1), dict(income=None),
    dict(income=False, dispatch=False, buy_property=False, daily=False, battle_pass=False),
])
def test_reward_plan_rejects_invalid_hierarchy(bad):
    from desktop import worker
    with pytest.raises(ValueError):
        worker.check_input("rewards", bad, confirmed=True)
    with pytest.raises(ValueError):
        rewards.reward_plan(**bad)


@pytest.mark.parametrize("groups", list(permutations(q.GROUPS)))
def test_group_order_is_executed_without_crossing_groups(game, groups):
    plan = rewards.reward_plan(group_order=",".join(groups), buy_property=False, dispatch=False)
    result = game.task.run_plan(plan, False)
    assert list(result["groups"]) == list(groups)
    assert [c.args[0] for c in game.keys.press_key.call_args_list] == [
        {"daily": "f2", "property_income": "esc", "battle_pass": "l"}[g] for g in groups]
    assert game.query(q.PAGE) == "world"


@pytest.mark.parametrize("order", list(permutations(("income", "dispatch", "buy_property"))))
def test_all_estate_orders_use_wallet_at_selected_position(estates, order):
    estates.lua.execute(_DISPATCH_SCENE + "funds[6]=0 funds[17]=0 creditIncome=true")
    plan = rewards.reward_plan(daily=False, battle_pass=False, property_order=",".join(order))
    report = estates.task.run_plan(plan, False)["groups"]["property_income"]
    assert report["steps"] == list(order)
    earning_first = order.index("income") < order.index("buy_property")
    assert report["purchase"]["before"]["balances"][6] == (810 if earning_first else 0)
    assert estates.lua.globals().payments == (3 if earning_first else 0)
    income = ["property_income"]
    dispatch = ["dispatch_claim", "dispatch_repeat"]
    assert [r["action"] for r in report["receipts"]] == (
        income + dispatch if order.index("income") < order.index("dispatch") else dispatch + income)
    assert estates.query(q.PAGE) == "world"


@pytest.mark.parametrize("step", ["income", "dispatch", "buy_property"])
def test_each_property_step_runs_independently(estates, step):
    estates.lua.execute(_DISPATCH_SCENE)
    flags = {key: key == step for key in ("income", "dispatch", "buy_property")}
    report = estates.task.run(["property_income"], False, **flags)["groups"]["property_income"]
    assert report["steps"] == [step]
    assert (estates.lua.globals().income == 0) == (step == "income")
    assert ("dispatch" in report) == (step == "dispatch")
    assert (estates.lua.globals().payments > 0) == (step == "buy_property")
    assert estates.query(q.PAGE) == "world"


@pytest.mark.parametrize("mission,tier,expected", [
    (True, True, ["tier", "mission", "mission"]),
    (True, False, ["mission", "mission"]), (False, True, ["tier"]),
])
def test_daily_switches_and_reversed_order(game, mission, tier, expected):
    result = game.task.run(["daily"], False, daily_order="tier,mission", mission=mission, tier=tier)
    report = result["groups"]["daily"]
    assert [r["action"] for r in report["receipts"]] == expected
    assert report["after"]["claimed"] == ([20] if tier else [])
    assert report["after"]["points"] == (70 if mission else 20)


@pytest.mark.parametrize("events,levels,expected", [
    (True, True, ["battle_pass", "events"]), (True, False, ["events"]), (False, True, ["battle_pass"]),
])
def test_pass_switches_and_reversed_order(game, events, levels, expected):
    game.lua.execute("bp.events[1].claimed=false")
    result = game.task.run(["battle_pass"], False, battle_pass_order="levels,events", events=events, levels=levels)
    report = result["groups"]["battle_pass"]
    assert [r["action"] for r in report["receipts"]] == expected
    assert game.query(q.PAGE) == "world"


def test_only_enabled_previews_are_read_and_no_purchase_confirmation_needed(game):
    from desktop import worker
    game.lua.execute("dm.DailyMissionInfo=nil bp.level=0")
    args = worker.check_input("rewards", dict(preview=True, daily=False, events=False, levels=False,
                                               dispatch=False, buy_property=False))
    plan = rewards.reward_plan(**args)
    assert plan == {"property_income": ["income"]}
    result = game.task.run_plan(plan, True)
    assert "派遣" not in result["message"] and "购买" not in result["message"]
    assert not game.writes and not game.keys.press_key.called
