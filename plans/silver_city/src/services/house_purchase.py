"""Optional city real estate purchases. Only use the game's property UI."""
from time import monotonic, sleep

from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import dungeon_query, reward_query


CURRENCIES = {6: "证券", 17: "古董币"}
KINDS = {1: "PrimaryEstate", 2: "NearbyEstate", 3: "Landmark", 4: "IntelEstate", 5: "InteriorEstate"}
REASONS = {
    "owned": "已购", "locked": "未解锁", "state": "暂不可购", "condition": "购置条件未满足",
    "attribute": "属性不足", "funds": "余额不足", "blocked": "游戏暂不允许购买", "ready": "可购买",
    "unsupported": "未支持的币种或类型",
}

# CheckCanBuyHouse alone also succeeds for some owned properties. Read ownership
# separately and compare the price and money type with the static house table.
_MODEL = """
local mods=_SP.ModuleManager.CurrentModule.SubModules
local hm=mods.House
local hv=hm.SubSystems.HouseV2
local dt=_SP.DataManager.DataTableMap
local wallets={}
for currency,item in pairs({[6]=21000000,[17]=21100008}) do
 local money=dt.P_MoneyTable[currency]
 if not money or money.ItemID~=item or money.MoneyType~=currency then return 'X/currency' end
 local count=mods.PlayerDetailDataModule:GetItemCount(item)
 if type(count)~='number' or count<0 or count%1~=0 then return 'X/balance' end
 wallets[currency]=count
end
local function inspectHouse(id)
 local x=hv.HouseData[id]
 local cfg=dt.P_HouseTable[id]
 if not x or not cfg or x.HouseID~=id or cfg.ID~=id or x.HouseType~=cfg.HouseType
  or x.Price~=cfg.Price or x.PriceMoneyType~=cfg.PriceMoneyType then return end
 local owned=hm:IsOwnedHouse(id)
 local unlocked=hm:IsUnlockHouse(id)
 local currency=x.PriceMoneyType
 if type(owned)~='boolean' or type(unlocked)~='boolean' then return end
 if owned then return 'owned' end
 if not unlocked then return 'locked' end
 if x:IsToBePurchased()~=true then return 'state' end
 if not wallets[currency] or x.HouseType<1 or x.HouseType>5 then return 'unsupported' end
 if hm:GetHousePriceMoneyType(id)~=currency then return end
 if hm:GetHousePriceMoneyAmount(id)~=wallets[currency] then return 'sync' end
 if hm:IsSatisfyHouseBuyUnlockCondition(id)~=true then return 'condition' end
 if hm:IsSatisfyHouseBuyProperty(id)~=true then return 'attribute' end
 if x.Price>wallets[currency] then return 'funds' end
 if hm:IsSatisfyHouseBuyPrice(id)~=true or hm:CheckCanBuyHouse(id)~=0 then return 'blocked' end
 return 'ready'
end
"""

READ = dungeon_query._line(_MODEL + """
local out={wallets[6]..','..wallets[17]}
for id,x in pairs(hv.HouseData) do
 local state=inspectHouse(id)
 if state=='sync' then return 'wait' end
 local name=hm:GetHouseBusinessName(id)
 if not state or type(name)~='string' or name=='' or name:find('|',1,true) then return 'X/estate' end
 out[#out+1]=table.concat({id,x.HouseType,x.PriceMoneyType,x.Price,state,name},',')
end
for id in pairs(dt.P_HouseTable) do if not hv.HouseData[id] then return 'X/incomplete' end end
return table.concat(out,'|')
""")


def read(task):
    deadline = monotonic() + 4
    raw = task.request(READ)
    while raw == "wait" and monotonic() < deadline:
        sleep(.15)
        raw = task.request(READ)
    try:
        wallet, *entries = raw.split("|")
        balances = dict(zip(CURRENCIES, map(int, wallet.split(",")), strict=True))
        if not entries or min(balances.values()) < 0:
            raise ValueError
        houses = {}
        for entry in entries:
            key, kind, currency, price, state, name = entry.split(",", 5)
            key, kind, currency, price = map(int, (key, kind, currency, price))
            if (key in houses or not 0 < key < 2**31 or not name or price < 0 or state not in REASONS
                    or state == "ready" and (kind not in KINDS or not 0 < price <= balances.get(currency, -1))):
                raise ValueError
            houses[key] = dict(id=key, kind=kind, currency=currency, price=price, state=state, name=name)
        return dict(balances=balances, houses=houses)
    except ValueError as exc:
        raise TargetRuntimeError("rewards_data", "地产清单或余额不完整，已停止。") from exc


def _next_house(state):
    ready = (x for x in state["houses"].values() if x["state"] == "ready")
    return min(ready, key=lambda x: (x["currency"], x["price"], x["id"]), default=None)


def _guard(state, house):
    key, kind, currency, price = (house[k] for k in ("id", "kind", "currency", "price"))
    balance = state["balances"][currency]
    if (not all(type(x) is int for x in (key, kind, currency, price, balance))
            or house != state["houses"][key] or house["state"] != "ready"
            or currency not in CURRENCIES or kind not in KINDS or not 0 < price <= balance):
        raise ValueError("Invalid house purchase")
    return _MODEL + f" local id,kind,currency,price,balance={key},{kind},{currency},{price},{balance} " + """
local target=hv.HouseData[id]
if inspectHouse(id)~='ready' or target.HouseType~=kind or target.PriceMoneyType~=currency
 or target.Price~=price or wallets[currency]~=balance then return 'X/changed' end
"""


def open_detail(state, house):
    return dungeon_query._line(dungeon_query._WORLD + """
if p then return 'X/page' end
""" + _guard(state, house) + """
hm:OpenHouseDetailByID(id)
return 'sent'
""")


def purchase(state, house, *, confirm=False, click=False):
    page = "property_decision" if confirm else "property_detail"
    src = reward_query._PAGE + f" if page~='{page}' then return 'X/page' end " + _guard(state, house)
    src += f" local e=w.UMG_RS_Details_{KINDS[house['kind']]} " + """
local c=mods.RealtySystem.ViewModel:GetWidgetLuaObjectByUserWidget(w)
if not c or c.WidgetBP~=w or not c.bIsShow or not c.bOnControllerFadeInAnimationEndCalled
 or not e or not e:IsVisible() then return 'wait' end
local title=w.UMG_Common_Top.WBP_Common_Title
if tostring(title.Txt_Title:GetText())~='城市地产' or tostring(title.Txt_System:GetText())~='建筑详情'
 or c.RealtyDetailSystem:GetHouseID(c)~=id or c.CurrencyType~=currency
 or tostring(e.UMG_RS_Show.Text_Name:GetText())~=hm:GetHouseBusinessName(id) then return 'X/target' end
local cost=e.UMG_RS_Item_Price
if not cost or not cost:IsVisible() or tonumber((tostring(cost.Text_Price:GetText()):gsub(',','')))~=price
 then return 'X/price' end
local buy=e.Btn_Purchasable
local verb=kind==5 and '购置' or '资助'
if not buy or not buy:IsVisible() or tostring(buy.Text_Info:GetText())~=verb then return 'X/label' end
local button=buy.Btn_ClickArea
"""
    if confirm:
        src += """
local popup=decision.widget
local dialog=mods.Popup.ViewModel:GetWidgetLuaObjectByUserWidget(popup)
if not dialog or dialog.WidgetBP~=popup or not dialog.bIsShow
 or not dialog.bOnControllerFadeInAnimationEndCalled then return 'wait' end
if dialog.luaObject~=c then return 'X/owner' end
local icon=hm:GetHousePriceRichImgID(id)
if icon~=(currency==6 and 'Currency_RealtySystem' or 'Currency_21100008') then return 'X/currency' end
local label=tostring(cost.Text_Price:GetText())
local prefix='是否花费<img id="'..icon..'"/><Highlight>'..label..'</>'
local suffix='<Highlight>'..hm:GetHouseBusinessName(id)..'</>？'
local content=tostring(popup.TextBlock_Content:GetText())
if content~=prefix..'购买'..suffix and content~=prefix..verb..suffix then return 'X/terms' end
local bar=popup.UMG_Popup_Bottom_Button
if not bar or not bar:IsVisible() or tostring(bar.Btn_1.Text_Info:GetText())~='确认'
 or tostring(bar.Btn_2.Text_Info:GetText())~='取消' then return 'X/confirm' end
selected=decision
button=bar.Btn_1.Btn_ClickArea
"""
    return reward_query.realty_button(src, click=click)


def _buy(task, state, house, before=None):
    task.wait(dungeon_query.LANDING, {"world"})
    task.request(open_detail(state, house), write=True)
    task.wait(reward_query.PAGE, {"property_detail"})
    # The first button can already spend currency. Persist the quote first.
    if before is not None:
        before(dict(action="buy_property", id=house["id"], name=house["name"], currency=house["currency"],
                    price=house["price"], balance=state["balances"][house["currency"]]))
    task.press(purchase, state, house)

    # Some buildings may settle immediately. Never press the purchase button
    # again, even if only one of ownership and payment has been updated.
    key, currency = house["id"], house["currency"]
    expected = state["balances"].copy()
    expected[currency] -= house["price"]
    confirmed = False
    deadline = monotonic() + 10
    while monotonic() < deadline:
        sleep(.2)
        page = task.request(reward_query.PAGE)
        if page == "property_decision" and not confirmed:
            task.press(purchase, state, house, confirm=True)
            confirmed = True
            deadline = monotonic() + 10
            continue
        after = read(task)
        if (after["houses"].get(key, {}).get("state") == "owned"
                and after["balances"] == expected and state["houses"].keys() <= after["houses"].keys()):
            return after
    raise TargetRuntimeError("input_result_unknown", f"{house['name']} 的产权或扣款未确认，已停止，请核对游戏。")


def _counts(state):
    houses = state["houses"]
    owned = sum(x["state"] == "owned" for x in houses.values())
    pending = sum(x["state"] == "ready" for x in houses.values())
    return dict(owned=owned, unowned=len(houses)-owned, pending=pending, balances=state["balances"])


def run(task, report, preview, *, before=None, confirmed=None):
    state = read(task)
    report["before"] = report["after"] = _counts(state)
    bought = set()
    while not preview and (house := _next_house(state)):
        key = house["id"]
        if key in bought:
            raise TargetRuntimeError("rewards_changed", "已购地产再次显示可买，请核对产权。")
        task.progress(f"正在购买{house['name']}，售价 {house['price']:,} {CURRENCIES[house['currency']]}")
        state = _buy(task, state, house, before)
        bought.add(key)
        report["receipts"].append(dict(action="buy_property", id=key, name=house["name"],
                                       currency=house["currency"], price=house["price"]))
        report["after"] = _counts(state)
        if confirmed is not None:
            confirmed(dict(report["receipts"][-1], balance=state["balances"][house["currency"]]))
        task.progress(f"已确认购买{house['name']}，共 {len(bought)} 处")
        if task.wait(reward_query.PAGE, {"property_detail", "world"}) == "property_detail":
            task.request(reward_query.close("property_detail"), write=True, transition="world")
        task.wait(dungeon_query.LANDING, {"world"})
        # A purchase can unlock other lots. Recompute after the transition.
        state = read(task)
        if not all(state["houses"].get(i, {}).get("state") == "owned" for i in bought):
            raise TargetRuntimeError("rewards_changed", "返回大世界后产权发生变化，请核对游戏。")
    counts = report["after"] = _counts(state)
    report["properties"] = [
        dict(**x, reason=REASONS[x["state"]], unit=CURRENCIES.get(x["currency"], "未知币种"))
        for x in sorted(state["houses"].values(), key=lambda x: (x["state"] == "owned",
                         x["state"] == "locked", x["state"] != "ready", x["kind"] != 3, x["id"]))
    ]
    balances = state["balances"]
    result = f"已购 {counts['owned']} 处，未购 {counts['unowned']} 处，可买 {counts['pending']} 处"
    if not preview:
        result = f"本次购买 {len(bought)} 处，" + result
    report["summary"] = f"{result}。余额 {balances[6]:,} 证券、{balances[17]:,} 古董币"
