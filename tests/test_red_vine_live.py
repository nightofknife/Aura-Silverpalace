"""Offline red-vine control flow and UMG event guards. No real window required."""
from contextlib import nullcontext
from unittest.mock import Mock

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services.red_vine import live, live_query, public_query as wire


SHOP = "shop|UMG_Balatro_Shop_C_1|10415|0|2|"
OPPONENT = "opponent|UMG_Balatro_OpponentScore_C_2|10415|0|2|32000|"
CARDS = "13,4,6,0,0,0,0;12,4,0,0,0,0,0;11,4,2,0,0,0,0;8,4,5,0,0,0,0;7,4,0,2,0,0,0"
RUN = ("run|UMG_Balatro_Run_C_3|10415|6975|2|32000|3|3|34|" + CARDS
       + "|62,1,0,56,1.0;51,1,0,0,1.0|1,1,1,5,1,1,1,1,1|00000")
VICTORY = "victory|UMG_Balatro_ChallengeVictory_C_4|10416|37655|7|"
NEXT = "shop|UMG_Balatro_Shop_C_5|10416|37655|7|"
REPORT = "37655|30680|32000|1|最终得分 295 x 104 = 30680"


@pytest.fixture
def rig(monkeypatch):
    target = Mock()
    target.is_foreground.return_value = target.is_minimized.return_value = False
    target.operation.side_effect = nullcontext
    log = []
    client = live.Live(target, log=log.append)
    calls = []
    client._host, client._mode = Mock(), "free"

    def responses(*values):
        replies = iter(values)

        def request(method, params, *, timeout):
            op = params["op"]
            assert (method == "red_vine.act") == (op in wire.WRITES)
            assert params["mode"] == "free"
            calls.append((params, op in wire.ACTIONS))
            result = "ready" if op.startswith("check_") else next(replies)
            return {"op": op, "result": result}

        client._host.request = request

    monkeypatch.setattr(live, "sleep", lambda _: None)
    return client, responses, calls, log


@pytest.mark.parametrize("reason", ["TIMEOUT", "BRIDGE_BUSY", "RED_VINE_READ_FAILED"])
def test_loading_only_repolls_the_page(rig, reason):
    client, _, _, _ = rig
    failed = TargetRuntimeError("public_host_rejected", "rejected", {"reason": reason})
    ok = {"op": "table", "result": SHOP}
    client._host.request.side_effect = [ok, failed, ok, ok, failed, failed]
    assert client._wait({"shop"}) == SHOP[:-1]
    assert client._host.request.call_count == 4
    with pytest.raises(TargetRuntimeError):
        client._request(wire.REPORT)
    with pytest.raises(TargetRuntimeError):
        client._request(wire.nav("test","open"), write=True)
    assert client._host.request.call_count == 6


def test_cursor_maintenance_is_scoped_and_never_repeats_clicks(rig, monkeypatch):
    client, responses, calls, _ = rig
    clock = [10.]
    monkeypatch.setattr(live, "monotonic", lambda: clock[0])
    responses(SHOP, SHOP, SHOP, SHOP, SHOP)
    client._request(wire.TABLE)
    client.transition()
    client._request(wire.TABLE)
    client._request(wire.PAGE)
    assert client.waiting_delay(.065) == .005
    clock[0] += 5
    client._request(wire.TABLE)
    assert client.waiting_delay(.065) == .065
    assert [body["op"] in wire.CARRIERS for body, _ in calls] == [False, True, True, False]
    assert not any(click for _, click in calls)
    client.target.is_foreground.return_value = True
    client.transition()
    client._request(wire.TABLE)
    assert len(calls) == 5 and not any(click for _, click in calls)


def play(s):
    assert s.round_id == 10415 and s.levels[7] == 5 and s.jokers[0].mult == 56
    return "play", (0, 1, 2, 3, 4)


@pytest.mark.parametrize("foreground", [True, False])
def test_next_opponent_discard_play_victory(rig, foreground):
    client, responses, calls, log = rig
    client.target.is_foreground.return_value = foreground
    first = RUN.replace("|3|3|34|", "|3|4|35|")
    responses(SHOP, SHOP, "sent", SHOP, OPPONENT, OPPONENT, "sent", "wait", first, first,
              "sent", "sent", first, first, "wait", RUN, RUN, *(["sent"] * 6),
              "6975|6975|32000|1|old", REPORT, VICTORY, VICTORY, "sent", NEXT, NEXT)
    result = client.play_round(lambda s: ("discard", (0,)) if s.discards == 4 else play(s))
    assert result == dict(round_id=10415, target=32000, score=37655, won=True,
                          plays=1, discards=1, money=7, next_round_id=10416)
    assert [e["event"] for e in log] == ["next", "opponent", "decision", "decision", "score"]
    assert log[3]["preview"] == ("同族 5级", 110, 18)
    assert log[4]["delta"] == 30680
    assert sum(write for _, write in calls) == 11


def test_last_hand_does_not_touch_settlement(rig):
    client, responses, calls, _ = rig
    s = RUN.replace("|3|3|34|", "|1|3|34|")
    responses(s, s, *(["sent"] * 6), "10000|3025|32000|1|score")
    result = client.play_round(play)
    assert not result["won"] and result["score"] == 10000
    assert sum(write for _, write in calls) == 6


def test_shop_then_two_seals_refreshes_each_frame_and_returns_on_win(rig):
    client, responses, calls, _ = rig
    after_shop = SHOP.replace("|2|", "|1|")
    after_first = RUN.replace("|6975|2|", "|6975|4|")
    after_second = RUN.replace("|6975|2|", "|6975|8|")
    responses(SHOP, SHOP, "wait/shop", after_shop, after_shop, "sent",
              RUN, RUN, "wait/animation", after_first, after_first, after_second, after_second,
              *(["sent"] * 6), REPORT)
    before_shop = Mock()
    before_hand = Mock(side_effect=[True, True])
    decide = Mock(side_effect=play)
    result = client.play_round(decide, before_shop=before_shop, before_hand=before_hand, return_on_win=True)
    before_shop.assert_called_once_with(SHOP[:-1])
    assert [call.args[1].money for call in before_hand.call_args_list] == [2, 4]
    assert decide.call_args.args[0].money == 8
    assert result["won"] and result["score"] == 37655
    writes = [src for src, write in calls if write]
    assert len(writes) == 7 and after_shop[:-1].encode().hex() == writes[0]["expected"]
    assert after_second[:-6].encode().hex() == writes[-1]["expected"]


@pytest.mark.parametrize("rid", [10412, 10420, 10106])
def test_gateway_and_final_win_leave_panels_untouched(rig, rid):
    client, responses, calls, _ = rig
    state = RUN.replace("10415", str(rid))
    responses(state, state, *(["sent"] * 6), REPORT)
    hook = Mock(return_value=None)
    result = client.play_round(lambda _: ("play", (0, 1, 2, 3, 4)), before_hand=hook)
    assert hook.call_count == 1 and result["won"]
    assert sum(write for _, write in calls) == 6


@pytest.mark.parametrize("state,hook", [(SHOP, "before_shop"), (RUN, "before_hand")])
def test_changed_round_after_hook_stops_before_another_action(rig, state, hook):
    client, responses, calls, _ = rig
    changed = state.replace("10415", "10416")
    responses(state, state, changed, changed)
    callback = Mock(return_value=True)
    with pytest.raises(TargetRuntimeError):
        client.play_round(play, **{hook: callback})
    assert callback.call_count == 1 and not any(write for _, write in calls)


def test_window_change_during_seal_does_not_resend(rig):
    client, responses, calls, _ = rig
    responses(RUN, RUN)

    def takeover(stamp, state):
        client.target.binding.hwnd = 88
        return True

    with pytest.raises(TargetRuntimeError):
        client.play_round(play, before_hand=takeover)
    assert len(calls) == 2 and not any(write for _, write in calls)


@pytest.mark.parametrize("bad", ["0,4,6,0,0,0,0", "13,9,6,0,0,0,0", "13,4,6,0,1,0,0"])
def test_unknown_card_stops_before_any_input(rig, bad):
    client, responses, calls, _ = rig
    invalid = RUN.replace("13,4,6,0,0,0,0", bad)
    responses(invalid, invalid)
    with pytest.raises(TargetRuntimeError):
        client.play_round(play)
    assert not any(write for _, write in calls)


def test_different_round_is_not_acknowledged(rig):
    client, responses, calls, _ = rig
    changed = OPPONENT.replace("10415", "10416")
    responses(SHOP, SHOP, "sent", changed, changed)
    with pytest.raises(TargetRuntimeError):
        client.play_round(play)
    assert sum(write for _, write in calls) == 1


@pytest.mark.parametrize("action", [("discard", ()), ("play", (0, 0)), ("play", (True,)),
                                    ("play", (5,)), ("play", (-1,)), ("settle", (0,))])
def test_bad_action_before_select(rig, action):
    client, responses, calls, _ = rig
    responses(RUN, RUN)
    with pytest.raises(TargetRuntimeError):
        client.play_round(lambda s: action)
    assert not any(write for _, write in calls)


@pytest.mark.parametrize("response", ["unknown", "X/blocked", "X/changed", "wait", None])
def test_stop_after_uncertain_first_pick(rig, response):
    client, responses, calls, _ = rig
    responses(RUN, RUN, response)
    with pytest.raises(TargetRuntimeError):
        client.play_round(play)
    assert sum(write for _, write in calls) == 1


def test_manual_control_or_reward_panel(rig):
    client, responses, calls, _ = rig
    selected = RUN[:-5] + "10000"
    responses(selected, selected, "stop/UMG_IntelCenter_CompleteSettlement_V2_C")
    for _ in range(2):
        with pytest.raises(TargetRuntimeError):
            client.play_round(play)
    client.target.ensure_available.side_effect = TargetRuntimeError("window_target_lost", "lost")
    with pytest.raises(TargetRuntimeError, match="lost"):
        client.play_round(play)
    assert not any(write for _, write in calls)


_LUA = """
pc={bShowMouseCursor=true}
local methods={}
local function node(name,parent,kind)
 local t=setmetatable({name=name,parent=parent,kind=kind or name,children={},vis=4},
                      {__index=methods})
 if parent then table.insert(parent.children,t) parent[name]=t end
 t.Slot={GetZOrder=function() return 0 end}
 return t
end
function methods:GetClass() return {GetName=function()return self.kind end} end
function methods:GetName() return self.name end
function methods:IsVisible() return self.vis~=1 and self.vis~=2 end
function methods:GetParent() return self.parent end
function methods:GetOuter() return {GetOuter=function()return self.parent end} end
function methods:GetRenderOpacity() return self.opacity or 1 end
function methods:GetVisibility() return self.vis end
function methods:GetIsEnabled() return not self.disabled end
function methods:GetChildrenCount() return #self.children end
function methods:GetChildAt(j) return self.children[j+1] end
function methods:GetText() return self.text end
function methods:GetCachedGeometry() return self end
function methods:IsA() return self.kind=='Button' end
local main=node('SPGameMainWidget')
local root=node('Root',main)
main.WidgetTree={RootWidget=root}
local layer=node('CanvasPanel_LayerDefault',root)
panel=node('UMG_Balatro_Run_C_3',layer,'UMG_Balatro_Run_C')
function popup() node('Dialog',layer,'UMG_Dialog_C') end
local function control(name,text)
 local parent=node(name,panel)
 node('Text_Info',parent).text=text
 local btn=node('Btn_ClickArea',parent,'Button')
 btn.vis=0 btn.opacity=0
 btn.OnClicked={Broadcast=function() last=name end}
end
control('Btn_Play','出牌(3)')
control('Btn_Discard','弃牌(3)')
node('Text_Hand',panel).text='同族 5级'
local calc=node('Calculation',panel)
node('Text_Chips',calc).text='110'
node('Text_Mult',calc).text='18'
local hand={}
a={bIsShow=true,bShowFinish=true,Order={},ChooseCardList={},JokerCard={JokerList={}},
 CurHandCardList=hand,HandCardList=hand,longPressBtns={},BindPokerClicked={}}
for i,rank in ipairs({13,12,11,8,7}) do
 hand[i]={Number=rank,Suit=4,Edition=0,Seal=0}
 a.Order[i]=i a.ChooseCardList[i]=false a.BindPokerClicked[i]=i
 local owner=node('Card'..i,nil,'UMG_Balatro_Hand_C')
 local btn=node('Btn_Click',owner,'Button')
 btn.vis=0 btn.opacity=0
 btn.OnClicked={Broadcast=function() a.ChooseCardList[i]=true end}
 a.longPressBtns[i]={_widget=btn}
end
g={GetCurrentRoundID=function() return 10415 end,GetTotalScore=function() return 6975 end,
 GetTargetScore=function() return 32000 end,GetMoney=function() return 2 end,
 GetBlindState=function() return 1 end,GetHandCards=function() return hand end,
 GetHandLimit=function() return 5 end,GetDeckCardCount=function() return 34 end,
 GetHandsRemaining=function() return 3 end,GetDiscardsRemaining=function() return 3 end,
 GetHandLevels=function()return {nil,nil,nil,1,1,1,5,1,1,1,1,1} end}
b={DataSystem={GameController=g},GetEnableBalatroUIInput=function() return true end,
 ViewModel={GetWidgetLuaObjectByUserWidget=function() return a end}}
_SP={UIManager={GetMainWidget=function()return main end},GetWorld=function()return {} end,
 ModuleManager={GetSubModule=function() return b end}}
UE={UButton={StaticClass=function()return {} end},FVector2D=function(x,y)return {X=x,Y=y} end,
 UGameplayStatics={GetPlayerController=function()return pc end},
 UWidgetLayoutLibrary={GetViewportSize=function()return {X=1280,Y=720} end},
 USlateBlueprintLibrary={GetLocalSize=function()return {X=100,Y=40} end,
 LocalToViewport=function(_,g,v)return {X=v.X,Y=v.Y} end}}
"""


def test_gateway_rechecks_both_labels_and_only_clicks_nightmare():
    lua = pytest.importorskip("lupa.lua54").LuaRuntime()
    lua.execute(_LUA + """
    panel.kind='UMG_Balatro_ChallengeVictory_C'
    panel.name=panel.kind..'_42'
    g.GetCurrentRoundID=function() return 10512 end
    node('Text_ChallengeObjective',panel).text='竞秘成功'
    control('Btn_Nightmare','红藤尽头')
    control('Btn_Settle','结算')
    """)
    stamp, mask = lua.execute(live_query.READ).rsplit("|", 1)
    assert stamp.startswith("gateway|")
    assert lua.execute(live_query.click(stamp, mask, "continue")) == "X/action"
    query = live_query.click(stamp, mask, "nightmare")
    lua.execute("panel.Btn_Nightmare.Text_Info.text='结算'")
    assert lua.execute(query) == "wait/continue"
    assert lua.globals().last is None
    lua.execute("panel.Btn_Nightmare.Text_Info.text='红藤尽头'")
    assert lua.execute(query) == "sent"
    assert lua.globals().last == "Btn_Nightmare"


def test_scene_hud_and_empty_popup_allow_play_but_dialog_still_blocks():
    lua = pytest.importorskip("lupa.lua54").LuaRuntime()
    lua.execute(_LUA + """
    local scene=node('CanvasPanel_LayerInScene',root)
    local low=node('CanvasPanel_LayerLow',root)
    scene.Slot.GetZOrder=function()return -2 end
    low.Slot.GetZOrder=function()return -1 end
    node('Numbers',scene,'UMG_BattleDynamicUI_NumberPop_C')
    node('Common',low,'UMG_CommonUIController_C')
    local high=node('CanvasPanel_LayerHigh',root)
    high.Slot.GetZOrder=function()return 1 end
    local popup=node('Popup',high,'UMG_BottomPopupPanel_C')
    local sb=node('SB_Root',popup)
    popup.WidgetTree={RootWidget=sb}
    local overlay=node('Overlay',sb)
    function block() node('Dialog',overlay) end
    """)
    stamp, mask = lua.execute(live_query.READ).rsplit('|',1)
    q = live_query.click(stamp, mask, 'discard')
    assert lua.execute(q) == "sent"
    lua.execute("last=nil block()")
    assert lua.execute(q) == "stop/popup"
    assert lua.globals().last is None


def test_guarded_lua_events():
    lua = pytest.importorskip("lupa.lua54").LuaRuntime()
    lua.execute(_LUA)
    stamp, mask = lua.execute(live_query.READ).rsplit("|", 1)
    state = live._snapshot(stamp)
    assert state.jokers == () and len(state.hand) == 5
    for i in range(1, 6):
        query = live_query.click(stamp, mask, "pick", index=i)
        assert lua.execute(query) == "sent"
        assert lua.execute(query) == "X/changed"
        mask = "1" * i + "0" * (5-i)
    query = live_query.click(stamp, mask, "play", preview=live._preview(state, tuple(range(5))))
    lua.execute("panel.Calculation.Text_Mult.text='19'")
    assert lua.execute(query) == "X/preview"
    guard = live_query.ready(stamp, mask, "play", preview=live._preview(state, tuple(range(5))))
    assert "Broadcast" not in guard
    assert lua.execute(guard) == "wait/preview"
    lua.execute("panel.Calculation.Text_Mult.text='18'")
    assert lua.execute(guard) == "ready" and lua.globals().last is None
    assert lua.execute(query) == "sent"
    assert lua.globals().last == "Btn_Play"
    lua.execute("popup()")
    assert lua.execute(query) == "stop/UMG_Dialog_C"


def test_animation_button_requires_known_scale_and_empty_selection():
    lua = pytest.importorskip("lupa.lua54").LuaRuntime()
    lua.execute(_LUA + """
    b.DataSystem.FlowAnimationScale=1
    a.InteractionArea={CurAnimScale=1}
    local area=node('InteractionArea',panel)
    local btn=node('Btn_Click',node('UMG_Scale',area),'Button')
    btn.vis=0
    btn.OnClicked={Broadcast=function() b.DataSystem.FlowAnimationScale=2 end}
    """)
    stamp, _ = lua.execute(live_query.READ).rsplit('|', 1)
    assert lua.execute(live_query.SCALE) == '1'
    event = live_query.speed(stamp,1)
    lua.execute('a.ChooseCardList[1]=true')
    assert lua.execute(event) == 'X/scale'
    lua.execute('a.ChooseCardList[1]=false')
    assert lua.execute(event) == 'sent'
    assert lua.execute(live_query.SCALE) == 'wait/scale'
    lua.execute('a.InteractionArea.CurAnimScale=2')
    assert lua.execute(live_query.SCALE) == '2'
    assert lua.execute(event) == 'X/scale'


def test_ready_hand_has_no_fixed_sleeps_and_waits_only_for_preview(rig, monkeypatch):
    client, *_ = rig
    waits = []
    monkeypatch.setattr(live, "sleep", waits.append)
    stamp = RUN.rsplit("|", 1)[0]
    state = live._snapshot(stamp)
    for status in ([], ["wait/preview", "wait/disabled"]):
        client._request = Mock(side_effect=["sent"] * 5 + status + ["ready", "sent"])
        client._act(stamp, state, *play(state))
        assert len(waits) == len(status)
        writes = [c for c in client._request.call_args_list if c.kwargs.get("write")]
        assert len(writes) == 6
        assert sum(c.args[0].op == 'hand_play' for c in writes) == 1


def test_preview_changed_after_ready_rechecks_same_selection(rig):
    client, responses, calls, _ = rig
    stamp = RUN.rsplit("|", 1)[0]
    responses("X/preview", "sent")
    client._click(stamp, "play", "11111", preview=live._preview(live._snapshot(stamp), range(5)))
    assert [write for _,write in calls] == [False, True, False, True]
    assert calls[:2] == calls[2:]


@pytest.mark.parametrize("outcome", ["X/changed", "unknown", "X/blocked"])
def test_unknown_play_never_repeats(rig, outcome):
    client, responses, calls, _ = rig
    stamp = RUN.rsplit("|", 1)[0]
    responses(outcome)
    with pytest.raises(TargetRuntimeError):
        client._click(stamp, "play", "11111", preview=live._preview(live._snapshot(stamp), range(5)))
    assert len(calls) == 2


def test_early_ready_frame_still_requires_two_matching_reads(rig, monkeypatch):
    client, responses, calls, _ = rig
    waits = []
    monkeypatch.setattr(live, "sleep", waits.append)
    responses("wait/mask", SHOP, NEXT, NEXT)
    assert client._wait({"shop"}) == NEXT[:-1]
    assert len(calls) == 4 and max(waits) < .1
