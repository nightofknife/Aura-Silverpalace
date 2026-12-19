"""Offline red-vine market replay. No window, model, pipe or input transport."""
from dataclasses import replace
from itertools import chain, count, repeat
import re
from unittest.mock import Mock

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services.red_vine import live, live_market as lm, live_market_query as query


# Shop 10502 after buying the second entry. An empty slot retains its index.
STOCK = "2,4,0,0,0;1,72,1,0,1;2,7,0,0,0;3,5,0,0,0"
JOKER = "72,1,0,0,1.0,0"
LEVELS = "1,1,1,1,1,1,1,1,1"
DECK = "52,0,0,0,0,0,0,0,0"
PASS = (lm.market.PASS, -1, -1, 0)


def shop(money=19, items=STOCK, levels=LEVELS, jokers=JOKER, seals="", cost=4, limit=5):
    stamp = f"shop|UMG_Balatro_Shop_C_2147091546|10502|356|{money}"
    return f"{stamp.encode().hex()}||{levels}|{jokers}|{seals}|{items}|{cost}|{DECK}|{limit}"


def hand(mask="000", seals="3,1", cards=None, counts=DECK):
    cards = cards or "13,2,0,0,0,0,0;9,3,0,0,0,0,0;4,4,0,0,0,0,0"
    stamp = f"run|UMG_Balatro_Run_C_12|10502|0|19|225|4|4|49|{cards}|72,1,0,0,1.0|{LEVELS}"
    return f"{stamp.encode().hex()}|{mask}|{LEVELS}|{JOKER}|{seals}||0|{counts}|0"


@pytest.fixture
def controller(monkeypatch):
    target = Mock()
    target.is_foreground.return_value = target.is_minimized.return_value = False
    monkeypatch.setattr(lm, "JointPolicy", Mock())
    monkeypatch.setattr(lm, "PointerGesture", Mock(side_effect=AssertionError("unexpected pointer")))
    monkeypatch.setattr(lm, "sleep", lambda _: None)
    monkeypatch.setattr(lm, "monotonic", count(0, .25).__next__)
    client = lm.LiveMarket(live.Live(target, log=lambda _: None))
    writes = []

    def replay(replies):
        replies = iter(replies)

        def request(pid, data, *, mutating, **kwargs):
            assert mutating == (b"Broadcast" in data)
            if data.rstrip().endswith(b"return 'ready'"):
                return {"ok": True, "result": "ready"}
            if mutating:
                writes.append(re.search("local action,[a-z,]+='([a-z_]+)'", data.decode())[1])
            response = next(replies)
            if isinstance(response, Exception):
                raise response
            return {"ok": True, "result": response}

        monkeypatch.setattr(live.bridge_io, "exchange", request)

    return client, writes, replay


def test_generated_stones_from_public_size_only(controller):
    client, writes, _ = controller
    first = lm.decode(hand(seals=""))
    first.campaign.jokers = (lm.Joker(39),)
    s = live._snapshot(first.stamp)
    initial = replace(s, deck_count=60)
    client._account_for_stones(first, initial)
    assert dict(first.counts)[8] == 11
    assert first.raw == hand(seals="")
    # A subsequent discard cannot make the estimate shrink.
    later = lm.decode(hand(seals=""))
    client._account_for_stones(later, replace(s, deck_count=55, discards=3))
    assert dict(later.counts)[8] == 11
    shop_frame = lm.decode(shop())
    shop_frame.campaign.round_index = 3
    client._account_for_stones(shop_frame)
    assert sum(card.buff == 8 for card in shop_frame.campaign.deck) == 11
    # A new run does not inherit the previous deck.
    fresh = lm.decode(hand(seals=""))
    fresh.campaign.round_index = 1
    client._account_for_stones(fresh, replace(s, round_id=10501))
    assert not client.extra_stones and not dict(fresh.counts)[8] and not writes


def test_drink_buy_refresh_stable_readback(controller):
    client, writes, replay = controller
    first = shop()
    sold = STOCK.replace("2,7,0,0,0", "2,7,0,0,1")
    level_up = "1,1,1,1,1,1,2,1,1"
    pending = shop(16, sold)
    paid = shop(16, sold, level_up)
    refreshed = shop(12, STOCK.replace("1,72,1,0,1", "1,56,1,0,0"), level_up, cost=5)
    replay([first, first, "sent", "wait/mask", pending, pending, paid, paid,
            "sent", "wait/offer_update", refreshed, refreshed])
    client.policy.inventory.side_effect = [[(m, 1.)] for m in (
        (lm.market.BUY, 2, -1, 0), (lm.market.REFRESH, -1, -1, 0), PASS, PASS)]
    client.shop(lm.decode(first).stamp)
    assert writes == ["buy", "refresh"]
    last, phase, _ = client.policy.inventory.call_args.args
    assert phase == 1 and last.money == 12 and last.refresh_cost == 5
    assert last.levels[10] == 2 and last.offers[1].item_id == 56


@pytest.mark.parametrize("seal", [True, False])
def test_sale_requires_money_and_correct_slots(controller, seal):
    client, writes, replay = controller
    first = lm.decode(shop(seals="3,5"))
    # For both items the confirmation must remove exactly the chosen item.
    money = 20 if seal else 21
    pending = shop(money, seals="3,5")
    done = shop(money, jokers=JOKER if seal else "", seals="" if seal else "3,5")
    replay(["sent", "sent", pending, pending, done, done])
    assert client._sell(first, 0, seal).raw == done
    assert writes == (["seal", "sell_seal"] if seal else ["joker", "sell"])


def test_no_click_on_sold_eternal_or_insufficient(controller):
    client, writes, replay = controller
    replay([])
    with pytest.raises(TargetRuntimeError):
        client._sell(lm.decode(shop(jokers="72,1,0,0,1.0,1")), 0)
    for money, slot in [(19, 1), (1, 3)]:
        with pytest.raises(TargetRuntimeError):
            client._buy(lm.decode(shop(money)), slot)
    assert not writes


def test_10616_full_shop_rejects_buy_before_send(controller):
    client, writes, replay = controller
    replay([])
    stock = "1,22,1,0,0;1,24,5,0,0;2,8,0,0,0;3,7,0,0,0"
    held = ";".join(f"{j},1,0,0,1,0" for j in [71,56,40,54,62])
    raw = shop(items=stock, jokers=held).replace(b'10502'.hex(), b'10616'.hex())
    frame = lm.decode(raw)
    assert frame.campaign.round_id == 10616
    with pytest.raises(TargetRuntimeError, match="知情者已满"):
        client._buy(frame, 1)
    assert not writes


def test_shop_uses_observed_limit_without_double_counting_bonus():
    raw = shop(jokers="24,5,0,0,1,0", limit=6)
    assert lm.decode(raw).campaign.max_jokers == 6
    assert lm.decode(shop(limit=4)).campaign.max_jokers == 4


@pytest.mark.parametrize("available", [False, True])
def test_reorder_uses_one_supported_transport(controller, monkeypatch, available):
    client, writes, replay = controller
    raw = shop(jokers=JOKER+";54,1,0,8,1.0,0")
    replay([raw, raw])
    client.policy.inventory.side_effect = [[(PASS, 0.)], [((lm.market.SWAP, 1, 0, 0), 1.)]]
    reply = {"ok": True} if available else {"ok": False, "code": "pointer_incompatible"}
    monkeypatch.setattr(lm, "probe_service", lambda target: reply)
    client._drag, client._panel_move = Mock(), Mock()
    client.shop(lm.decode(raw).stamp)
    assert client._drag.call_count == int(available)
    assert client._panel_move.call_count == int(not available)
    assert not writes


def test_panel_drag_requires_complete_receipt(controller):
    client, _, _ = controller
    raw = shop(jokers=JOKER+";54,1,0,8,1.0,0")
    rev = shop(jokers="54,1,0,8,1.0,0;"+JOKER)
    client.live._request = Mock(side_effect=["ready","sent",raw,raw,rev,rev,"ready"])
    assert client._panel_move(lm.decode(raw), 0, 1).raw == rev
    assert sum(bool(c.kwargs.get("write")) for c in client.live._request.call_args_list) == 1
    client.live._request = Mock(side_effect=["ready",TimeoutError()])
    with pytest.raises(TimeoutError):
        client._panel_move(lm.decode(raw), 0, 1)
    assert client.live._request.call_count == 2


@pytest.mark.parametrize("result", ["unknown", None, "X/buy_item", "stop/UMG_Dialog_C",
                                     TargetRuntimeError("input_result_unknown", "timeout")])
def test_buy_never_resends_unknown_or_rejected_event(controller, result):
    client, writes, replay = controller
    replay([result])
    with pytest.raises(TargetRuntimeError):
        client._buy(lm.decode(shop()), 0)
    assert writes == ["buy"]


def test_buy_duplicate_seal_checks_new_slot(controller):
    client, writes, replay = controller
    first = lm.decode(shop(seals="3,5"))
    sold = STOCK.replace("3,5,0,0,0", "3,5,0,0,1")
    stale = shop(17, sold, seals="3,5;3,1")
    expected = shop(17, sold, seals="3,5;3,5")
    replay(["sent", stale, stale, expected, expected])
    assert client._buy(first, 3).raw == expected
    assert writes == ["buy"]


def test_unconfirmed_purchase_only_polls_reads(controller):
    client, writes, replay = controller
    first = lm.decode(shop())
    replay(chain(["sent"], repeat(first.raw)))
    with pytest.raises(TargetRuntimeError, match="无法确认"):
        client._buy(first, 0)
    assert writes == ["buy"]


def test_two_seals_rebuild_observation_and_check_selection(controller):
    client, writes, replay = controller
    first = hand(seals="3,1;3,4")
    picked = hand("101", "3,1;3,4")
    cards = "13,2,1,0,0,4,0;9,3,0,0,0,0,0;4,4,1,0,0,4,0"
    second = hand(seals="3,4", cards=cards, counts="50,2,0,0,0,0,0,0,0")
    after = hand(seals="", cards=cards, counts="50,2,0,0,0,0,0,0,0")
    old = lm.decode(after).stamp
    after = after.replace(old.encode().hex(), old.replace("|19|225|", "|38|225|").encode().hex())
    replay([first, first, "sent", "sent", picked, picked, "sent", "sent",
            "wait/animation", second, second, second, second, second, second, "sent", "sent", after, after])
    client.policy.inventory.side_effect = [[((lm.market.USE, 0, -1, m), 1.)] for m in (5, 0)]
    for raw in (first, second):
        stamp = lm.decode(raw).stamp
        assert client.before_hand(stamp, live._snapshot(stamp))
    assert writes == ["pick", "pick", "seal", "use", "seal", "use"]
    assert client.last.money == 38 and dict(client.last.deck_counts)[1] == 2
    assert [c.buff for c in client.last.hand] == [1, 0, 1]
    with pytest.raises(TargetRuntimeError):
        client.decide(live._snapshot(lm.decode(first).stamp))
    final = live._snapshot(lm.decode(after).stamp)
    client.policy.hands.return_value = [(Mock(action=("play", (0,))), 1.)]
    assert client.decide(final) == ("play", (0,))


def test_selection_mismatch_never_opens_seal(controller):
    client, writes, replay = controller
    raw = hand()
    replay([raw, raw, "sent", hand("010"), hand("010")])
    client.policy.inventory.return_value = [((lm.market.USE, 0, -1, 1), 1.)]
    stamp = lm.decode(raw).stamp
    with pytest.raises(TargetRuntimeError, match="选择不符"):
        client.before_hand(stamp, live._snapshot(stamp))
    assert writes == ["pick"]


def test_unconfirmed_use_is_not_retried(controller):
    client, writes, replay = controller
    raw = hand(seals="3,4")
    replay([raw, raw, raw, raw, "sent", "unknown"])
    client.policy.inventory.return_value = [((lm.market.USE, 0, -1, 0), 1.)]
    stamp = lm.decode(raw).stamp
    with pytest.raises(TargetRuntimeError):
        client.before_hand(stamp, live._snapshot(stamp))
    assert writes == ["seal", "use"]


def test_modal_hit_stops_before_drag(controller, monkeypatch):
    client, writes, replay = controller
    f = lm.decode(shop(jokers=JOKER+";54,1,0,8,1.0,0"))
    replay(["1,72,50,100,80,90;2,54,50,200,80,90"] * 2)
    gesture = Mock()
    gesture.return_value.send.return_value = {"ok": True, "path_count": 1, "modal_count": 1}
    monkeypatch.setattr(lm, "PointerGesture", gesture)
    monkeypatch.setattr(lm, "probe_service", lambda target: {"ok": True})
    with pytest.raises(TargetRuntimeError):
        client.swap(f, 1, 0)
    assert [req.args[0] for req in gesture.call_args_list] == ["hit"]
    assert not writes


# Extend the hand panel mock with actual 10502 slot delegate signatures.
_INVENTORY = """
function methods:GetWidgetFromName(name) return self[name] end
local function text(parent,name,value)
 node(name,parent).text=value
end
events={}
local function click(parent,name,action)
 local button=node(name,parent,'Button')
 button.vis=0
 button.OnClicked={Broadcast=function() table.insert(events,action) end}
end
entries={}
_SP.DelegateEntry={EventIDTable=entries}
_SP.LocalizeUtil={GetLocalizeText=function(key) return key end}
local function bind(c,event,id,args)
 local fn=function() end
 c['Bind'..event]={[args[1]]=id}
 c['On'..event]=fn
 entries[id]={Args=args,Callback=fn,LuaObject=c}
end
g.GameManager={FullDeckCards={}}
for i=1,52 do g.GameManager.FullDeckCards[i]={} end
g.GetCurrentRoundID=function() return 10502 end
g.GetTotalScore=function() return 356 end
g.GetMoney=function() return 19 end
g.GetHandLevels=function() return {nil,nil,nil,1,1,1,1,1,1,1,1,1} end
local js={{JokerID=72,Edition=1,Chips=0,Mult=0,MultMultiplier=1.0,IsEternal=false,SalePrice=2}}
g.GetJokerSlots=function()return js end
g.GetMaxJokerSlots=function()return 5 end
seals={}
g.GetConsumableSlots=function()return seals end
local stock={}
for i,t in ipairs({{2,4},{1,72},{2,7},{3,5}}) do
 stock[i]={item_type=t[1],item_id=t[2],edition=i==2 and 1 or 0,is_sold=i==2,is_eternal=false}
end
a.ShopItems=stock
a.CurMoney=19
g.GetShopItems=function() return stock end
function shop_page()
 panel.name='UMG_Balatro_Shop_C_2147091546'
 panel.kind='UMG_Balatro_Shop_C'
 g.GetBlindState=function()return 2 end
 text(panel,'Text_Title','桌边服务')
 text(node('Joker_CardSlot',panel),'Text_Count','知情者1/5')
 control('Btn_1','更换')
 text(panel.Btn_1,'Text_Currency','4')
 panel.Btn_1.Btn_ClickArea.OnClicked={Broadcast=function()table.insert(events,'refresh')end}
 control('Btn_2','下一回合')
end
stock_widget=node('UMG_Balatro_Shop_Item_C_2147087486',nil,'UMG_Balatro_Shop_Item_C')
text(stock_widget,'Text_HandName','双料拉格')
b.DataSystem.PlanetsTable={[7]={CardName='双料拉格'}}
local purchase=node('Btn_Purchase',stock_widget)
text(purchase,'Text_Info_Able','购买')
text(purchase,'Text_Currency_Able','3')
click(stock_widget,'Btn_ClickArea','buy')
bind(a,'ShopItemClicked',93902,{3,3,stock_widget})
local function bubble(x)
 local wrap=node('Bubble_Card',x)
 local sell=node('Btn_Sell',wrap)
 text(sell,'Text_Info','出售')
 text(sell,'Text_Currency','2')
 click(sell,'Btn_Click','sell')
 return wrap
end
jw=node('UMG_Balatro_JokerCard_C_2147086048',nil,'UMG_Balatro_JokerCard_C')
click(jw,'Btn_Click','joker')
bubble(jw)
a.JokerCard.isHideJoker=true
a.JokerCard.JokerList=js
bind(a.JokerCard,'JokerClicked',93888,{1,jw})
bind(a.JokerCard,'JokerSellClicked',93889,{1,jw})
tw=node('UMG_Balatro_TarotCard_C_102',nil,'UMG_Balatro_TarotCard_C')
click(tw,'Btn_Click','seal')
local use=node('Btn_Use',bubble(tw))
text(use,'Text_Use_Able','使用')
text(use,'Text_Use_Disable','使用')
click(use,'Btn_Click','use')
a.TarotCard={isHideTarot=true}
bind(a.TarotCard,'TarotClicked',95100,{1,tw})
bind(a.TarotCard,'TarotUseClicked',95101,{1,tw})
bind(a.TarotCard,'TarotSellClicked',95102,{1,tw})
function panel_drag()
 shop_page()
 local c=a.JokerCard
 c.Widget=panel.Joker_CardSlot
 c.Widget.Text_Count.text='知情者2/5'
 js[2]={JokerID=54,Edition=1,Chips=0,Mult=8,MultMultiplier=1.0}
 local y=node('slot2',nil,'UMG_Balatro_JokerCard_C')
 click(y,'Btn_Click','unexpected')
 c.JokerCardTable={{EntryWidget=jw},{EntryWidget=y}}
 c.BindJokerClicked[2]=93999
 entries[93999]={LuaObject=c,Callback=c.OnJokerClicked,Args={2,y}}
 c.BindJokerDragStart=45 c.BindJokerDragOver=46
 c.OnJokerDragStarted=function() end c.OnJokerDragEnded=function() end
 entries[45]={LuaObject=c,Callback=c.OnJokerDragStarted}
 entries[46]={LuaObject=c,Callback=c.OnJokerDragEnded}
 c.OnUpdateCards=function() table.insert(events,'update') end
 local p=node('CardPanel_Joker',c.Widget)
 p.GetCardIDByIndex=function(_,i) return 536+i end
 p.GetListItems=function() return {Length=function()return 2 end} end
 p.GetCardDataByID=function(_,id) return c.JokerCardTable[id-535] end
 p.GetIndexFromItem=function(_,v) return v==c.JokerCardTable[1] and 0 or 1 end
 p.OnCardDragStarted={Broadcast=function(_,v)table.insert(events,'from'..v)end}
 p.OnCardDragEnded={Broadcast=function(_,v)table.insert(events,'to'..v)end}
end
"""


@pytest.fixture
def lua():
    runtime = pytest.importorskip("lupa.lua54").LuaRuntime()
    from test_red_vine_live import _LUA
    runtime.execute(_LUA + _INVENTORY)
    return runtime


def send(lua, raw, action, slot=0, price=0):
    source = query.click(raw, action, slot, price)
    return lua.execute(" ".join(source.splitlines()))


def test_panel_move_guards_both_endpoints(lua):
    lua.execute("panel_drag()")
    raw = lua.execute(query.READ)
    assert lua.execute(query.panel_move(raw,1,0)) == "ready"
    source = " ".join(query.panel_move(raw,1,0,send=True).splitlines())
    assert lua.execute(source) == "sent"
    assert lua.eval("table.concat(events,',')") == "from537,to536,update"
    lua.execute("events={} entries[93999].Args[1]=1")
    assert lua.execute(source) == "X/reorder_slot"
    lua.execute("entries[46].Callback=nil")
    assert lua.execute(source) == "X/reorder_binding"
    lua.execute("a.JokerCard.JokerList[1].Edition=2")
    assert lua.execute(source) == "X/market_changed"
    assert lua.eval("#events") == 0
    with pytest.raises(ValueError):
        query.panel_move(raw,0,2,send=True)


def test_lua_realistic_shop_snapshot_and_binding_checks(lua):
    lua.execute("shop_page()")
    raw = lua.execute(query.READ)
    assert raw == shop()
    assert send(lua, raw, "buy", 2, 3) == "sent"
    assert send(lua, raw, "refresh", price=4) == "sent"
    assert send(lua, raw, "refresh", price=5) == "X/refresh"
    assert send(lua, raw, "buy", 2, 2) == "X/buy_price"
    lua.execute("stock_widget.Btn_Purchase.Text_Info_Able.text='领取奖励'")
    assert send(lua, raw, "buy", 2, 3) == "X/buy_label"
    lua.execute("entries[93902].Callback=function()end")
    assert send(lua, raw, "buy", 2, 3) == "X/buy_price"
    lua.execute("a.ShopItems[3].is_sold=true")
    assert send(lua, raw, "buy", 2, 3) == "X/market_changed"
    assert lua.eval("table.concat(events,',')") == "buy,refresh"


def test_lua_capacity_matches_counter_and_is_rechecked_on_click(lua):
    lua.execute("""
    shop_page()
    local js=g.GetJokerSlots()
    for i=2,5 do js[i]=js[1] end
    a.ShopItems[3].item_type=1
    a.ShopItems[3].edition=5
    """)
    assert lua.execute(query.READ) == "wait/capacity"
    lua.execute("panel.Joker_CardSlot.Text_Count.text='知情者 5/5'")
    full = lua.execute(query.READ)
    assert lm.decode(full).campaign.max_jokers == 5
    assert send(lua, full, "buy", 2, 3) == "X/full_jokers"
    lua.execute("g.GetMaxJokerSlots=function() return 6 end")
    assert lua.execute(query.READ) == "wait/capacity"
    lua.execute("panel.Joker_CardSlot.Text_Count.text='知情者5/6'")
    assert send(lua, full, "buy", 2, 3) == "X/market_changed"
    assert lua.eval("#events") == 0


def test_lua_sell_requires_visible_bubble_and_matching_binding(lua):
    lua.execute("shop_page()")
    raw = lua.execute(query.READ)
    assert send(lua, raw, "sell", price=2) == "X/sell_button"
    assert send(lua, raw, "joker", price=2) == "sent"
    lua.execute("a.JokerCard.isHideJoker=false")
    assert send(lua, raw, "sell", price=2) == "sent"
    lua.execute("entries[93889].Args[2]=tw")
    assert send(lua, raw, "sell", price=2) == "X/sell_button"
    assert lua.eval("table.concat(events,',')") == "joker,sell"


def test_lua_use_seal_requires_exact_mask_and_no_blocking_panel(lua):
    lua.execute("seals={{Type=3,Data={ID=1}}} a.ChooseCardList[2]=true")
    raw = lua.execute(query.READ)
    assert lm.decode(raw).mask == "01000"
    assert send(lua, raw, "seal") == "sent"
    lua.execute("a.TarotCard.isHideTarot=false")
    assert send(lua, raw, "sell_seal", price=2) == "X/seal_page"
    lua.execute("tw.Bubble_Card.Btn_Use.Text_Use_Able.vis=1")
    assert send(lua, raw, "use") == "X/seal_label"
    lua.execute("tw.Bubble_Card.Btn_Use.Text_Use_Able.vis=4")
    assert send(lua, raw, "use") == "sent"
    lua.execute("a.ChooseCardList[3]=true")
    assert send(lua, raw, "use") == "X/market_changed"
    lua.execute("a.ChooseCardList[3]=false popup()")
    assert send(lua, raw, "use") == "stop/UMG_Dialog_C"
    assert lua.eval("table.concat(events,',')") == "seal,use"


def test_slot_only_seal_sale_matches_selected_widget_and_item(lua):
    lua.execute("""
      shop_page()
      seals={{Type=3,Data={ID=17}}}
      entries[95102].Args={1}
      local c=a.TarotCard
      c.isHideTarot=false
      c.TarotCardTable={{EntryWidget=tw}}
      c.TarotList=seals
      c.CurTarotIndex=1
      tw.Bubble_Card.Btn_Sell.Text_Currency.text='1'
    """)
    raw = lua.execute(query.READ)
    assert send(lua, raw, "sell_seal", price=1) == "sent"
    for change in ("c.CurTarotIndex=2", "c.CurTarotIndex=1 c.TarotCardTable[1].EntryWidget=jw",
                   "c.TarotCardTable[1].EntryWidget=tw c.TarotList={}"):
        lua.execute("local c=a.TarotCard " + change)
        assert send(lua, raw, "sell_seal", price=1) == "X/seal_action"
    assert lua.eval("table.concat(events,',')") == "sell"


def test_lua_blocks_error_layer_and_wrong_page(lua):
    lua.execute("shop_page() seals={{Type=3,Data={ID=2}}} a.TarotCard.isHideTarot=false")
    raw = lua.execute(query.READ)
    assert send(lua, raw, "use") == "X/seal_page"
    assert send(lua, raw, "sell_seal", price=1) == "X/seal_price"
    assert send(lua, raw, "sell_seal", price=2) == "sent"
    lua.execute("_SP.UIManager.bErrorPanelShow=true")
    assert send(lua, raw, "buy", 2, 3) == "stop/paused"
    assert lua.eval("table.concat(events,',')") == "sell"


def test_fast_animation_keeps_user_speed_or_restores_once(controller):
    client, _, _ = controller
    client.live._request = Mock(side_effect=["1", "sent", "wait/scale", "1", "2",
                                             "2", "sent", "1"])
    client._sync_speed("run", 2)
    assert client.initial_speed == 1
    client._sync_speed("run", 1)
    assert client.initial_speed is None
    writes = [c for c in client.live._request.call_args_list if c.kwargs.get("write")]
    assert len(writes) == 2
    assert "local source=1" in writes[0].args[0] and "local source=2" in writes[1].args[0]
    client.live._request = Mock(return_value="2")
    client._sync_speed("run", 2)
    assert client.initial_speed == 2
    client.live._request.assert_called_once_with(lm.live_query.SCALE)


def test_history_is_public_and_scoped_to_round_and_campaign(controller):
    client, _, _ = controller
    raw=hand(seals="",cards="13,2,1,0,0,4,0;9,3,0,0,0,0,0;4,4,0,0,0,0,0")
    frame=lm.decode(raw)
    client.live._request=Mock(return_value=raw)
    s=live._snapshot(frame.stamp)
    assert not client.before_hand(frame.stamp,s)
    move=Mock(action=("play",(0,)),kind=12,slots=(0,),op="play",points=63)
    client.policy.hands.return_value=[(move,1.)]
    client.decide(s)
    with pytest.raises(TargetRuntimeError,match="过期"):
        client.decide(s)
    obs=client._observation(s,frame)
    assert (obs.played,obs.previous_kind,obs.marked_played)==(((12,1),),12,1)
    assert obs.exposed==(s.hand[0],)
    client.last=obs
    drop=Mock(action=("discard",(1,)),kind=0,slots=(1,),op="discard",points=0)
    client.policy.hands.return_value=[(drop,1.)]
    client.decide(s)
    f=lm.decode(shop())
    f.campaign.round_index=3
    client.policy.inventory.return_value=[(PASS,0.)]
    client._choose(f,0)
    assert f.campaign.played=={12:1}
    assert (client.previous_kind,client.marked_played)==(12,1)
    next_state=replace(s,round_id=10503)
    frame.campaign.round_index=3
    client._account_for_stones(frame,next_state)
    nxt=client._observation(next_state,frame)
    assert (nxt.played,nxt.previous_kind,nxt.marked_played,nxt.exposed)==(((12,1),),0,0,())
    client.reset_run()
    assert not client.played and client.exposed_round is None and client.last is None


def test_recorded_decisions_use_one_evaluation_each(controller):
    client, _, _ = controller
    client.observer = Mock()
    frame = lm.decode(shop())
    client.policy.inventory.return_value = [(PASS, 0.)]
    assert client._choose(frame,0) == PASS
    client.policy.inventory.assert_called_once()
    client.live._request = Mock(return_value=hand(seals=""))
    stamp = lm.decode(hand(seals="")).stamp
    s = live._snapshot(stamp)
    client.before_hand(stamp,s)
    choice = Mock(op="play",points=300,slots=(0,),kind=12,action=("play",(0,)))
    client.policy.hands.return_value = [(choice,1.)]
    assert client.decide(s) == ("play",(0,))
    client.policy.hands.assert_called_once()
