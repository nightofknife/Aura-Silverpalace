"""Offline UMG protocol tests. Optional Lua fixture executes the actual game-thread query."""
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from packages.aura_core.scheduler.operation_scope import OperationTimeout
from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import umg


PANEL = "CanvasPanel_LayerHigh,Test_C,Test_C_9,15,2"
LIST = "panels|" + PANEL
WRAP = "Group.Action"
TEXT = "返回"


def reply(s):
    return {"ok": True, "result": s}


@pytest.fixture
def pair(monkeypatch):
    target = Mock(binding=SimpleNamespace(pid=7, hwnd=11))
    target.operation.side_effect = nullcontext
    target.is_foreground.return_value = False
    io = Mock(return_value=reply(LIST))
    monkeypatch.setattr(umg.bridge_io, "exchange", io)
    return umg.UmgClient(target), io


def test_read_same_tick(pair):
    client, io = pair
    p = client.panel("Test_C")
    token = "中文,\n|'".encode().hex()
    io.return_value = reply("widgets|SPTextBlock,1,1,3,4.25,21,12," + token + "|-|Image,0,0,0,0,0,0,-")
    label, absent, hidden = client.read(p, "Group.Action.Text_Info", "Missing", "Slot.0.Star")
    assert label == umg.Widget("SPTextBlock", True, True, (3, 4.25, 21, 12), "中文,\n|'")
    assert absent is None and not hidden.visible
    assert io.call_count == 2
    for call in io.call_args_list:
        data = call.args[1]
        assert call.args[0] == 7 and data.startswith(b"E ") and data.count(b"\n") == 1
        assert b"Broadcast" not in data and not call.kwargs["mutating"]


@pytest.mark.parametrize("path", ["", ".a", "a..b", "a.1", "a();", "a'b", "a\nb", "a." * 10 + "b"])
def test_no_interpolated_scripts(pair, path):
    client, io = pair
    with pytest.raises(ValueError):
        client.check_button(client.panel("Test_C"), path, label=TEXT)
    assert io.call_count == 1


def test_ambiguity_and_missing(pair):
    client, io = pair
    for data, code in [(LIST + "|" + PANEL.replace("_9", "_8"), "umg_ambiguous"), ("panels", "umg_missing")]:
        io.return_value = reply(data)
        with pytest.raises(TargetRuntimeError) as exc:
            client.panel("Test_C")
        assert exc.value.code == code


def test_preview_and_click_are_distinct(pair):
    client, io = pair
    p = client.panel("Test_C")
    label = "测试'\nreturn 'dispatched"
    io.side_effect = list(map(reply, ["ready", "dispatched", LIST, "panels|Layer,Next_C,Next_1,14,0"]))
    client.check_button(p, WRAP, label=label)
    client.click(p, WRAP, label=label, expect_panel="Next_C")
    writes = [c for c in io.call_args_list if c.kwargs["mutating"]]
    assert len(writes) == 1
    data = writes[0].args[1]
    assert data.count(b"OnClicked:Broadcast()") == 1 and data.count(b"\n") == 1
    assert label.encode().hex().encode() in data and label.encode() not in data
    assert b"Broadcast" not in io.call_args_list[1].args[1]
    with pytest.raises(TargetRuntimeError, match="latest query"):
        client.read(p, "Group")


@pytest.mark.parametrize("bad", ["widgets", "widgets|SPButton,1,1,NaN,0,2,3,-", "widgets|a,1,1,0,0,1,1,zz",
                                 "widgets|-|-", "private", "X/unknown"])
def test_malformed_or_private_response(pair, bad):
    client, io = pair
    p = client.panel("Test_C")
    io.return_value = reply(bad)
    with pytest.raises(TargetRuntimeError) as exc:
        client.read(p, "Group")
    assert exc.value.code == "umg_read_failed" and "private" not in str(exc.value)


@pytest.mark.parametrize("response,code", [("X/blocked", "umg_blocked"), ("X/stale", "umg_stale"),
                                           ("X/label", "umg_label"), ("bad", "input_result_unknown")])
def test_never_retry_click(pair, response, code):
    client, io = pair
    p = client.panel("Test_C")
    io.return_value = reply(response)
    with pytest.raises(TargetRuntimeError) as exc:
        client.click(p, WRAP, label=TEXT)
    assert exc.value.code == code and io.call_count == 2
    with pytest.raises(TargetRuntimeError):
        client.click(p, WRAP, label=TEXT)
    assert io.call_count == 2


def test_changed_target_foreground_and_expiry(pair, monkeypatch):
    client, io = pair
    p = client.panel("Test_C")
    client.target.binding.hwnd += 1
    with pytest.raises(TargetRuntimeError, match="target changed"):
        client.read(p, "Group")
    client.target.binding.hwnd -= 1
    scope = Mock()
    monkeypatch.setattr(umg, "current_operation_scope", lambda: scope)
    scope.checkpoint.side_effect = OperationTimeout()
    with pytest.raises(OperationTimeout):
        client.read(p, "Group")
    scope.checkpoint.side_effect = None
    client.target.is_foreground.return_value = True
    io.side_effect = [reply("dispatched"), reply("panels")]
    client.click(p, WRAP, label=TEXT)
    assert sum(c.kwargs["mutating"] for c in io.call_args_list) == 1
    client.target.focus.assert_not_called()


def test_postcondition_timeout_never_repeats(pair):
    client, io = pair
    p = client.panel("Test_C")
    io.side_effect = lambda *args, **kw: reply("dispatched" if kw["mutating"] else "panels")
    with pytest.raises(TargetRuntimeError) as exc:
        client.click(p, WRAP, label=TEXT, expect_panel="Next_C", timeout=.1)
    assert exc.value.code == "input_result_unknown"
    assert sum(c.kwargs["mutating"] for c in io.call_args_list) == 1


def test_wait_for_input_blocker_to_leave(pair):
    client, io = pair
    p = client.panel("Test_C")
    next_page = "panels|Layer,Next_C,Next_1,14,0"
    busy = next_page + "|Image_DisableInput,Image,Image_DisableInput,39,0"
    io.side_effect = list(map(reply, ["dispatched", busy, next_page]))
    current = client.click(p, WRAP, label=TEXT, expect_panel="Next_C")
    assert len(current) == 1 and current[0].kind == "Next_C"
    assert sum(c.kwargs["mutating"] for c in io.call_args_list) == 1


def test_discovery_checks_prefix_and_paths(pair):
    client, io = pair
    p = client.panel("Test_C")
    with pytest.raises(ValueError):
        client.discover(p, "';return")
    io.return_value = reply("paths|Group.Action.Btn_ClickArea,SPButton")
    assert client.discover(p, "Btn_") == {"Group.Action.Btn_ClickArea": "SPButton"}
    assert b"Broadcast" not in io.call_args.args[1]
    for row in ["paths|A.B,Button", "paths|A.Btn_x,Button|A.Btn_x,Button", "paths|Foo;Btn_x,Button"]:
        io.return_value = reply(row)
        with pytest.raises(TargetRuntimeError):
            client.discover(p, "Btn_")


def test_window_lost_after_click_is_not_a_precondition_failure(pair):
    client, io = pair
    panel = client.panel("Test_C")
    client.target.ensure_available.side_effect = [None, TargetRuntimeError("lost", "lost")]
    io.return_value = reply("dispatched")
    with pytest.raises(TargetRuntimeError) as exc:
        client.click(panel, WRAP, label=TEXT)
    assert exc.value.code == "input_result_unknown" and io.call_count == 2


_LUA = """
local methods={}
local function node(name,parent,class,z)
 local t=setmetatable({name=name,parent=parent,kind=class or name,z=z or 0,children={},vis=4},
                      {__index=methods})
 if parent then table.insert(parent.children,t) end
 t.Slot={GetZOrder=function() return t.z end}
 return t
end
function methods:GetClass() return {GetName=function()return self.kind end} end
function methods:GetName() return self.name end
function methods:IsVisible() return self.vis~=1 and self.vis~=2 end
function methods:GetParent() return self.parent end
function methods:GetOuter()
 return {GetClass=function()return {GetName=function()return 'WidgetTree' end} end,
         GetOuter=function()return self.parent end}
end
function methods:GetRenderOpacity() return 1 end
function methods:GetVisibility() return self.vis end
function methods:GetIsEnabled() return not self.disabled end
function methods:GetChildrenCount() return #self.children end
function methods:GetChildAt(j) return self.children[j+1] end
function methods:GetWidgetFromName(key) for _,x in ipairs(self.children) do if x.name==key then return x end end end
function methods:GetCachedGeometry() return self end
function methods:IsA() return self.kind=='SPButton' end
main=node('SPGameMainWidget')
root=node('Root',main)
main.WidgetTree={RootWidget=root}
layer=node('CanvasPanel_LayerHigh',root,'CanvasPanel',15)
panel=node('Test_C_9',layer,'Test_C',2)
group=node('Group',panel)
wrap=node('Action',group)
btn=node('Btn_ClickArea',wrap,'SPButton')
btn.vis=0
lbl=node('Text_Info',wrap,'SPTextBlock')
lbl.GetText=function() return '返回' end
clicks=0
btn.OnClicked={Broadcast=function() clicks=clicks+1 end}
function popup() node('dialog',node('CanvasPanel_LayerDialogue',root,'CanvasPanel',17),'Dialog_C') end
_SP={UIManager={GetMainWidget=function()return main end},GetWorld=function()return {} end}
UE={UButton={StaticClass=function()return {} end},FVector2D=function(x,y)return {X=x,Y=y} end,
 UWidgetLayoutLibrary={GetViewportSize=function()return {X=1280,Y=720} end},
 USlateBlueprintLibrary={GetLocalSize=function()return {X=100,Y=40} end,
 LocalToViewport=function(_,g,v)return {X=v.X+(g.x or 0),Y=v.Y} end}}
"""


_PINS = """
local id,block=11112401,100001001001
row={Type=106,TemplateID=241406001,ID=id,MapID=block,POITaskID=0}
cfg={ID=row.TemplateID}
live={TeleportPointInstTable={[id]=row},UnlockedTeleportPointList={[id]=row},
 TeleportPointTemplateTable={[241406001]=cfg}}
point={bInitializeOver=true,SubSystems={TeleportPoint=live},status=1}
function point:GetTeleportPointState(i) return self.status end
function point:CheckTransmitPointUnLockState(i,t) return i==id and t==106 and self.status==1 end
function point:GetMapIDFromTransmitPoint(i,t) if i==id and t==106 then return block end end
function point:IsDefaultTeleportPoint(i) return false end
function point:IsInPOITaskRegion()return false end
spawn={Translation={X=10,Y=20,Z=30},Rotation={X=0,Y=0,Z=0,W=1}}
function point:GetTransformFromTransmitPoint(i,t)if i==id and t==106 then return spawn end end
ts={bTransmitting=false,_frame_PushRequest=false,_pending_requests={}}
enums={TeleportPointState={Locked=0,Unlocked=1},MapTagType={Teleport=16},FunctionalNPCType={TeleportPoint=106}}
_SP.DataManager={DataEnumTypeConfig=enums}
UE.EWorldState={EWS_Normal=1}
_SP.WorldStateSystem={GetCurrentWorldState=function()return 1 end}
tag={TagID=id,TagType=16,SubRegionID=block,MapID=100,IconID=8,bUnlock=true}
local map={GetTagData=function(self,world,ty,r) if world==100 and ty==16 and r==id then return tag end end}
local vm={}
_SP.ModuleManager={CurrentModule={SubModules={LocationPointModule=point,
 TransmitSystem={SubSystems={TransmitSystem=ts}},MapSubModule=map,BigMapSubModule={ViewModel=vm}}}}
layer.name='CanvasPanel_LayerDefault'
panel.kind='UMG_BigMap_Common_Popup_C'
panel.vis=1
local screen=node('map',layer,'UMG_BigMap_C',1)
local high=node('CanvasPanel_LayerHigh',root,'CanvasPanel',16)
local holder=node('placeholder',high,'UMG_BottomPopupPanel_C',3)
holder.WidgetTree={RootWidget=node('SB_Root')}
ov=node('Overlay',holder.WidgetTree.RootWidget)
wrap.name='Btn_Right'
wrap.kind='UMG_Common_Btn_Primary_Light_C'
wrap.parent=panel
panel.children={wrap}
lbl.GetText=function()return '快速移动' end
local sys={CurrentSelectTags={},IsInAnimation=false,CanTagClick=function()return true end}
a={BigMapSys=sys,BigMapSideMgr={OpeningControllerID=22,bLoading=false},bIsShow=true,WorldID=100,
 bOnControllerFadeInAnimationEndCalled=true,bTagSelected=false}
w={WidgetBP=panel,TagInfo=tag,WidgetInfo={WidgetName='UMG_BigMap_Teleport'},ControllerID=22,
 bIsShow=true,bOnControllerFadeInAnimationEndCalled=true}
function vm:GetWidgetLuaObjectByUserWidget(widget)if widget==screen then return a elseif widget==panel then return w end end
function sys:OnClickTag(t)
 assert(t==tag)
 self.CurrentSelectTags={{TagID=id,TagType=16,TagInfo=tag}}
 a.bTagSelected=true
 panel.vis=4
end
function sys:TryJumpToTag(world,ty,i)
 assert(world==100 and ty==16 and i==id)
 self:OnClickTag(tag)
 jumped=true
end
"""


@pytest.mark.parametrize("change,response", [
    ("", "submitted"), ("point.status=0", "X/locked"), ("live.UnlockedTeleportPointList={}", "X/locked"),
    ("cfg.CostID=42", "X/locked"), ("row.POITaskID=3", "X/locked"), ("a.WorldID=103", "X/world"),
    ("w.ControllerID=7", "X/panel"), ("w.TagInfo={}", "X/panel"), ("tag.TagID=11112402", "X/identity"),
    ("w.WidgetInfo.WidgetName='UMG_BigMap_Dungeon'", "X/panel"), ("ts.bTransmitting=true", "X/busy"),
    ("spawn.Translation.Z=650", "X/spawn"), ("tag.bUnlock=false", "X/hidden"),
    ("btn.disabled=true", "X/disabled"), ("btn.x=1240", "X/bounds"), ("popup()", "X/blocked"),
    ("ov.children={true}", "X/popup"), ("lbl.GetText=function()return '确认' end", "X/label"),
    ("a.BigMapSys.CurrentSelectTags[1].TagID=999", "X/selection"),
])
def test_quick_move_rechecks_active_pin_on_same_frame_as_button(change, response):
    from plans.silver_city.src.services import fast_travel_query as q
    from plans.silver_city.src.services.fast_travel import Pin

    runtime = pytest.importorskip("lupa.lua54").LuaRuntime()
    runtime.execute(_LUA + _PINS)
    pin = Pin(11112401, 100001001001, "莫戈街", "临河区", (0, 0, 0), True, (10, 20, 30))

    def run(step):
        return runtime.execute(q.panel(pin, step).decode().split(" ", 2)[2])

    assert run("inspect") == "map"
    assert run("select") == "selected"
    assert run("inspect") == "pin"
    assert run("ready") == "ready" and runtime.globals().clicks == 0
    runtime.execute(change)
    assert run("submit") == response
    assert runtime.globals().clicks == int(response == "submitted")


def test_distant_icon_is_neither_an_unlock_flag_nor_an_activation():
    from plans.silver_city.src.services import fast_travel_query as q
    from plans.silver_city.src.services.fast_travel import Pin

    runtime = pytest.importorskip("lupa.lua54").LuaRuntime()
    runtime.execute(_LUA + _PINS + "tag.IconID=7 point.status=0 live.UnlockedTeleportPointList={}")
    pin = Pin(11112401, 100001001001, "莫戈街", "临河区", (0, 0, 0), True, (10, 20, 30))

    def run(cmd):
        return runtime.execute(cmd.decode().split(" ", 2)[2])

    catalog = q.catalog([(pin.id, pin.block_id)])
    assert run(catalog) == "ready|11112401,0"
    assert run(q.panel(pin, "select")) == "X/locked"
    runtime.execute("point.status=1")
    assert run(catalog) == "ready|11112401,?"
    runtime.execute("live.UnlockedTeleportPointList[11112401]=row")
    assert run(catalog) == "ready|11112401,1,10.0000,20.0000,30.0000,0.0000"
    assert run(q.panel(pin, "select")) == "selected"
    assert runtime.globals().jumped and runtime.globals().clicks == 0


def test_month_card_prompt_is_read_only_and_follows_visible_slot_content():
    runtime = pytest.importorskip("lupa.lua54").LuaRuntime()
    runtime.execute(_LUA + """
panel.kind='UMG_MonthCard_ClaimPopup_MallUI_C'
panel.name=panel.kind..'_2147379392'
local slot=group
for i=1,12 do slot=node('nested'..i,slot) end
prompt=node('prompt',slot,'SPTextBlock')
prompt.GetText=function()return '点击领取' end
reward=node('dismiss',slot,'SPTextBlock')
reward.GetText=function()return '点击空白区域关闭' end
reward.vis=1
""")
    query = umg.umg_query.month_card_prompt(runtime.globals().panel.name)
    assert query.count(b"\n") == 1 and b"Broadcast" not in query
    def read():
        return runtime.execute(query.decode().split(" ", 2)[2])
    assert read() == "claim"
    runtime.execute("reward.vis=4")
    assert read() == "X/ambiguous"
    runtime.execute("prompt.vis=1")
    assert read() == "close"
    runtime.execute("reward.GetText=function()return '购买月卡' end")
    assert read() == "waiting"
    runtime.execute("prompt.vis=4; group.vis=1")
    assert read() == "waiting"
    runtime.execute("group.vis=4; panel.name='other'")
    assert read() == "X/stale"
    assert runtime.globals().clicks == 0
    with pytest.raises(ValueError):
        umg.umg_query.month_card_prompt("invalid'instance")


def test_lua_discovery_and_read(pair):
    runtime = pytest.importorskip("lupa.lua54").LuaRuntime()
    runtime.execute(_LUA)
    client, io = pair
    io.side_effect = lambda pid, data, **kw: reply(runtime.execute(data.decode().split(" ", 2)[2]))
    panel = client.panel("Test_C")
    assert client.discover(panel, "Btn_") == {WRAP + ".Btn_ClickArea": "SPButton"}
    label, unknown = client.read(panel, WRAP + ".1", "Group.2")
    assert label.text == TEXT and unknown is None
    runtime.execute("group.vis=1")
    assert client.discover(panel, "Btn_") == {}
    assert not client.read(panel, WRAP + ".Text_Info")[0].visible
    assert runtime.globals().clicks == 0


def test_coffee_heat_reads_named_widgets_before_releasing(pair):
    from plans.silver_city.src.services import coffee_controls as cc
    from silver_coffee_support import simulated_ui

    runtime = pytest.importorskip("lupa.lua54").LuaRuntime()
    runtime.execute(_LUA + """
layer.name='CanvasPanel_LayerDefault'
panel.kind='UMG_CoffeeMake_QTE_1_New_C'
panel.name=panel.kind..'_9'
cursor=node('Image_Cursor',panel)
goal=node('Image_Bar_QTE_1',panel)
cursor.y=530
goal.y=295
UE.USlateBlueprintLibrary.LocalToViewport=function(_,g,v)return {X=v.X,Y=v.Y+g.y} end
controller={bIsShow=true,GameStatus=2}
local sm={GetCoffeeMakeProcessV2=function()return {ProcessData={}} end,
 ViewModel={GetWidgetLuaObjectByUserWidget=function()return controller end}}
_SP.ModuleManager={GetSubModule=function()return sm end}
""")
    target = pair[0].target
    target.is_minimized.return_value = False
    ui = simulated_ui(runtime, target)
    panel = ui.panel(cc.HEAT)
    assert ui.send("heat", panel) == "hold"
    runtime.execute("cursor.y=296")
    assert ui.send("heat", panel) == "release"
    runtime.execute("goal.vis=2")
    assert ui.send("heat", panel) == "wait"


@pytest.mark.parametrize("change,response", [
    ("", "dispatched"), ("popup()", "X/blocked"), ("group.vis=1", "X/disabled"),
    ("group.disabled=true", "X/disabled"), ("panel.name='Test_C_8'", "X/stale"),
    ("btn.x=1250", "X/bounds"), ("lbl.GetText=function() return '其他' end", "X/label"),
    ("btn.kind='CheckBox'", "X/not_button"), ("btn.vis=3", "X/disabled"),
    ("btn.GetRenderOpacity=function() return 0 end", "X/disabled"),
])
def test_lua_guards(pair, change, response):
    runtime = pytest.importorskip("lupa.lua54").LuaRuntime()
    runtime.execute(_LUA)
    client, io = pair
    p = client.panel("Test_C")

    def run(command):
        return runtime.execute(command.decode().split(" ", 2)[2])

    assert run(umg.umg_query.command()) == LIST
    assert run(umg.umg_query.command(p, (WRAP,), label=TEXT)) == "ready"
    assert runtime.globals().clicks == 0
    runtime.execute(change)
    assert run(umg.umg_query.command(p, (WRAP,), label=TEXT, click=True)) == response
    assert runtime.globals().clicks == int(response == "dispatched")


@pytest.mark.parametrize("change,allowed", [
    ("", True),
    ("process.ProcessData.GameplayMode=1", False),
    ("process.ProcessData.MatchedOrderCount=99", False),
    ("process.bIsPaused=false", False),
    ("content.GetText=function() return '领取奖励？' end", False),
    ("lbl.GetText=function() return '领取奖励' end", False),
    ("wrap.GetRenderOpacity=function() return 0 end", False),
    ("popup()", False),
])
def test_peak_exit_confirmation(pair, monkeypatch, change, allowed):
    from plans.silver_city.src.services import coffee_controls as cc
    from silver_coffee_support import simulated_ui

    runtime = pytest.importorskip("lupa.lua54").LuaRuntime()
    runtime.execute(_LUA + """
panel.kind='UMG_Popup_Decision_C'
panel.name=panel.kind..'_9'
node('Hud',layer,'UMG_CoffeeMake_Main_C')
node('Pause',layer,'UMG_ConfirmAndPauseUI_Main_C')
local top=node('UMG_Popup_Top_Decision',panel)
node('TextBlock_Title',top).GetText=function() return '结束经营' end
content=node('TextBlock_Content',panel)
content.GetText=function() return '是否结束当前的日常营业关卡？' end
group.name='UMG_Popup_Bottom_Button'
wrap.name='Btn_1'
lbl.GetText=function() return '确认' end
btn.GetRenderOpacity=function() return 0 end
process={bIsPaused=true,ProcessData={GameplayMode=2,MatchedOrderCount=100}}
_SP.ModuleManager={GetSubModule=function()
 return {GetCoffeeMakeProcessV2=function() return process end}
end}
""")
    client, io = pair
    client.target.is_minimized.return_value = False
    client = simulated_ui(runtime, client.target)
    panel = client.panel(cc.DECISION)
    runtime.execute(change)
    if allowed:
        assert cc.leave_peak(client, panel, cc.PeakGoal()) == "dispatched"
    else:
        with pytest.raises(TargetRuntimeError) as exc:
            cc.leave_peak(client, panel, cc.PeakGoal())
        assert exc.value.code in ("coffee_ui", "umg_label", "umg_blocked", "umg_disabled")
    assert runtime.globals().clicks == int(allowed)


@pytest.mark.parametrize("mode,change,allowed", [
    ("peak", "", True),
    ("daily", "", True),
    ("peak", "count.GetText=function() return '25/50' end", False),
    ("daily", "count.GetText=function() return '2/2' end", False),
    ("peak", "price=102", False),
    ("peak", "balance=286", False),
    ("daily", "process.ProcessData.GameplayMode=2", False),
    ("peak", "process.ProcessData.Score=0", False),
    ("peak", "lbl.GetText=function() return '重新挑战' end", False),
    ("peak", "popup()", False),
])
def test_claim_rechecks_live_cost_and_label(pair, monkeypatch, mode, change, allowed):
    from plans.silver_city.src.services import coffee_controls as cc
    from silver_coffee_support import simulated_ui

    runtime = pytest.importorskip("lupa.lua54").LuaRuntime()
    runtime.execute(_LUA + """
panel.kind='UMG_IntelCenter_CompleteSettlement_V2_C'
panel.name=panel.kind..'_9'
node('Text_Title',panel).GetText=function() return '营业完成' end
group.name='CliamReward_Refresh'
count=node('Text_Count_Complete',group)
count.GetText=function() return '50/50' end
local cost=node('Text_Cost',node('CurrencyCost',panel))
price=100
cost.GetText=function()
 return '消耗：<img id="Icon_Stamina_IntelCenter"/><S_White20>'..price..'</>'
end
group.children={}
table.insert(group.children,count)
wrap.parent=panel
table.insert(panel.children,wrap)
wrap.name='Btn_Currency_Light'
lbl.GetText=function() return '领取奖励' end
btn.GetRenderOpacity=function() return 0 end
balance=287
process={ProcessData={GameplayMode=2,StageID=40000001,MatchedOrderCount=100,Score=29154}}
_SP.ModuleManager={GetSubModule=function()
 return {GetCoffeeMakeProcessV2=function() return process end,GetCurrentStamina=function() return balance end}
end}
""")
    client, io = pair
    client.target.is_minimized.return_value = False
    client = simulated_ui(runtime, client.target)
    panel = client.panel(cc.RESULT)
    if mode == "daily":
        runtime.execute("process.ProcessData.GameplayMode=1 process.ProcessData.StageID=33671003 price=6 count.GetText=function() return '1/1' end")
    runtime.execute(change)
    report = dict(mode=mode, passed=True, score=29154, matched=100, stage_id=33671003 if mode=="daily" else 40000001)
    args = (client, panel, report, 100 if mode == "peak" else 6, 287)
    if allowed:
        assert cc.claim_reward(*args) == "dispatched"
    else:
        with pytest.raises(TargetRuntimeError) as exc:
            cc.claim_reward(*args)
        assert exc.value.code in ("coffee_ui", "umg_label", "umg_blocked", "umg_disabled")
    assert runtime.globals().clicks == int(allowed)
