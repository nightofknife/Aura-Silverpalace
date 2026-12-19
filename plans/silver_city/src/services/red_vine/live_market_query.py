"""Bound UMG transactions for the red vine shop and hand. No settlement controls."""
from . import live_query, navigation_query


_DETAILS = """
if phase~='shop' and phase~='run' then return 'X/market_page' end
if not a.bIsShow or a.IsShowViewHand or a.isShowShopAnimation then return 'wait/animation' end
local rows={hex(stamp),mask}
local shop=phase=='shop'
local levels=g:GetHandLevels()
local lv={}
for i=4,12 do lv[#lv+1]=levels[i] end
rows[#rows+1]=table.concat(lv,',')
local js,ts,items={},{},{}
local jokers=g:GetJokerSlots()
for i,j in ipairs(jokers) do
 js[i]=table.concat({j.JokerID,j.Edition,j.Chips,j.Mult,precise(j.MultMultiplier),j.IsEternal and 1 or 0},',')
end
local seals=g:GetConsumableSlots()
for i,t in ipairs(seals) do
 if not t.Data or not t.Data.ID then return 'X/seal' end
 ts[i]=table.concat({t.Type,t.Data.ID},',')
end
local cost,limit=0,0
if shop then
 if a.CurMoney~=g:GetMoney() or a.bDisabledNext then return 'wait/shop' end
 limit=g:GetMaxJokerSlots()
 local count=panel.Joker_CardSlot.Text_Count
 if not limit or limit<#jokers or not state(count,panel,false)
    or tostring(count:GetText()):gsub('%s+','')~='知情者'..#jokers..'/'..limit
    then return 'wait/capacity' end
 cost=tonumber(tostring(panel.Btn_1.Text_Currency:GetText()))
 if not cost or cost<=0 then return 'X/refresh_price' end
 local stock=g:GetShopItems()
 if #stock~=4 or #a.ShopItems~=4 then return 'wait/offers' end
 for i,it in ipairs(stock) do
   local z=a.ShopItems[i]
   if not z or it.item_id~=z.item_id or it.item_type~=z.item_type or it.is_sold~=z.is_sold
     or it.edition~=z.edition then return 'wait/offer_update' end
   items[i]=table.concat({it.item_type,it.item_id,it.edition,it.is_eternal and 1 or 0,it.is_sold and 1 or 0},',')
 end
end
local counts={0,0,0,0,0,0,0,0,0}
for _,card in ipairs(g.GameManager.FullDeckCards) do
 local k=(card.BuffType or 0)+1
 if not counts[k] then return 'X/deck' end
 counts[k]=counts[k]+1
end
rows[#rows+1]=table.concat(js,';')
rows[#rows+1]=table.concat(ts,';')
rows[#rows+1]=table.concat(items,';')
rows[#rows+1]=cost
rows[#rows+1]=table.concat(counts,',')
rows[#rows+1]=limit
local inventory=table.concat(rows,'|')
"""
READ = live_query._FRAME + _DETAILS + " return inventory"

_HELPERS = """
if hex(inventory)~=expected then return 'X/market_changed' end
local function bound(controller,ids,fn)
 local id=ids and ids[slot]
 local t=id and _SP.DelegateEntry.EventIDTable[id]
 if not t or t.LuaObject~=controller or t.Callback~=fn or t.Args[1]~=slot then return nil end
 return t.Args
end
local function ready(x)
 return x and x:IsVisible() and x:GetIsEnabled() and x:GetRenderOpacity()>0
end
"""

_RESOLVE = _HELPERS + """
local button
if action=='refresh' and shop then
 local wrap=panel.Btn_1
 if not label(wrap.Text_Info,'更换') or cost~=price or g:GetMoney()<cost then return 'X/refresh' end
 button=wrap.Btn_ClickArea
 local visible,enabled=state(button,panel,true,true)
 if not visible or not enabled then return 'X/refresh_disabled' end
elseif action=='buy' and shop then
 local t=bound(a,a.BindShopItemClicked,a.OnShopItemClicked)
 local it=a.ShopItems[slot]
 if not t or t[2]~=price or price>g:GetMoney() or not it or it.is_sold then return 'X/buy_price' end
 if it.item_type==1 and #jokers>=limit then return 'X/full_jokers' end
 if it.item_type==3 and #seals>=2 then return 'X/full_seals' end
 local x=t[3]
 local d=b.DataSystem
 local cfg=({d.JokerTable,d.PlanetsTable,d.TarotTable})[it.item_type][it.item_id]
 if not cfg or not ready(x) or x:GetClass():GetName()~='UMG_Balatro_Shop_Item_C'
    or tostring(x.Text_HandName:GetText())~=tostring(_SP.LocalizeUtil.GetLocalizeText(cfg.CardName))
    then return 'X/buy_item' end
 local wrap=x.Btn_Purchase
 if not ready(wrap) or tostring(wrap.Text_Info_Able:GetText())~='购买'
    or tonumber(tostring(wrap.Text_Currency_Able:GetText()))~=price then return 'X/buy_label' end
 button=x.Btn_ClickArea
elseif (action=='joker' or action=='sell') and shop then
 local j=jokers[slot]
 local c=a.JokerCard
 local t=bound(c,c.BindJokerClicked,c.OnJokerClicked)
 if not t or not j or j.IsEternal or j.SalePrice~=price then return 'X/sell_item' end
 local x=t[2]
 if not ready(x) or x:GetClass():GetName()~='UMG_Balatro_JokerCard_C' then return 'X/joker' end
 if action=='joker' then
  if not c.isHideJoker then return 'X/joker_open' end
  button=x.Btn_Click
 else
  local z=bound(c,c.BindJokerSellClicked,c.OnJokerSellClicked)
  local wrap=x.Bubble_Card.Btn_Sell
  if c.isHideJoker or not z or z[2]~=x or not ready(wrap) or not ready(x.Bubble_Card)
     or tostring(wrap.Text_Info:GetText())~='出售' or tonumber(tostring(wrap.Text_Currency:GetText()))~=price
     then return 'X/sell_button' end
  button=wrap.Btn_Click
 end
elseif action=='seal' or action=='use' or action=='sell_seal' then
 local c=a.TarotCard
 local t=bound(c,c.BindTarotClicked,c.OnTarotClicked)
 if not t or not seals[slot] then return 'X/no_seal' end
 local x=t[2]
 if not ready(x) or x:GetClass():GetName()~='UMG_Balatro_TarotCard_C' then return 'X/seal_widget' end
 if action=='seal' then
  if not c.isHideTarot then return 'X/seal_open' end
  button=x.Btn_Click
 else
  local use=action=='use'
  if use==shop then return 'X/seal_page' end
  local z=use and bound(c,c.BindTarotUseClicked,c.OnTarotUseClicked)
  if not use then z=bound(c,c.BindTarotSellClicked,c.OnTarotSellClicked) end
  local wrap=x.Bubble_Card:GetWidgetFromName(use and 'Btn_Use' or 'Btn_Sell')
  local linked=z and z[2]==x
  if z and z[2]==nil then
   local data=c.TarotCardTable and c.TarotCardTable[slot]
   linked=c.CurTarotIndex==slot and data and data.EntryWidget==x
      and c.TarotList and c.TarotList[slot]==seals[slot]
  end
  if c.isHideTarot or not linked or not ready(x.Bubble_Card) or not ready(wrap)
     then return 'X/seal_action' end
  local title
  if use then title=wrap.Text_Use_Able else title=wrap.Text_Info end
  if not ready(title) or tostring(title:GetText())~=(use and '使用' or '出售') then return 'X/seal_label' end
  if not use and tonumber(tostring(wrap.Text_Currency:GetText()))~=price then return 'X/seal_price' end
  button=wrap.Btn_Click
 end
else return 'X/market_action' end
if not button or not button:IsA(UE.UButton:StaticClass()) or not button:IsVisible()
   or not button:GetIsEnabled() or button:GetVisibility()~=0 then return 'X/market_button' end
"""


def _check(observed, action, slot, price):
    if action not in ('refresh', 'buy', 'joker', 'sell', 'seal', 'use', 'sell_seal'):
        raise ValueError('unsupported event')
    if not 0 <= slot < 16 or not 0 <= price <= 500:
        raise ValueError('invalid slot or price')
    args = (f" local action,slot,price='{action}',{int(slot)+1},{int(price)} "
            f"local expected='{observed.encode().hex()}' ")
    return live_query._FRAME + _DETAILS + args + _RESOLVE + navigation_query._BOUNDS


def ready(observed, action, slot, price):
    checks = _check(observed, action, slot, price)
    for reason in ('sell_button', 'seal_action', 'seal_label', 'market_button', 'bounds'):
        checks = checks.replace(f"'X/{reason}'", f"'wait/{reason}'")
    return checks + " return 'ready'"


def click(observed, action, slot, price):
    return _check(observed, action, slot, price) + live_query._SEND


def panel_move(observed, src, dst, *, send=False):
    """One adjacent drag via the shop's own CardPanel delegates."""
    if (type(src) is not int or type(dst) is not int or min(src, dst) < 0
            or max(src, dst) >= 16 or abs(src - dst) != 1):
        raise ValueError("Expected two adjacent card slots")
    args = (f" local expected='{observed.encode().hex()}' "
            f"local src,dst={src+1},{dst+1} ")
    guard = live_query._FRAME + _DETAILS + args + _HELPERS + """
local c=a.JokerCard
if not shop or not c or not c.isHideJoker or c.Widget~=panel.Joker_CardSlot
   or not jokers[src] or not jokers[dst] then return 'X/reorder_page' end
local p=c.Widget.CardPanel_Joker
local events=_SP.DelegateEntry.EventIDTable
local start,finish=events[c.BindJokerDragStart],events[c.BindJokerDragOver]
if not p or not p.OnCardDragStarted or not p.OnCardDragEnded or not c.OnUpdateCards
   or not start or not finish or start.LuaObject~=c or finish.LuaObject~=c
   or start.Callback~=c.OnJokerDragStarted or finish.Callback~=c.OnJokerDragEnded
   then return 'X/reorder_binding' end
if not ready(p) or #c.JokerCardTable~=#jokers or #c.JokerList~=#jokers
   or p:GetListItems():Length()~=#jokers then return 'wait/layout' end
local ids={}
for i,j in ipairs(jokers) do
 local id=p:GetCardIDByIndex(i-1)
 local data=c.JokerCardTable[i]
 local entry=events[c.BindJokerClicked[i]]
 if not id or id<0 or not data or p:GetCardDataByID(id)~=data or p:GetIndexFromItem(data)~=i-1
    or c.JokerList[i].JokerID~=j.JokerID or c.JokerList[i].Edition~=j.Edition
    or not entry or entry.LuaObject~=c or entry.Callback~=c.OnJokerClicked
    or entry.Args[1]~=i or entry.Args[2]~=data.EntryWidget then return 'X/reorder_slot' end
 ids[i]=id
 if i==src or i==dst then
  local card=data.EntryWidget
  if not ready(card) or card:GetClass():GetName()~='UMG_Balatro_JokerCard_C'
     then return 'wait/layout' end
  local button=card.Btn_Click
  if not ready(button) or button:GetVisibility()~=0 then return 'wait/layout' end
""" + navigation_query._BOUNDS + """
 end
end
"""
    if not send:
        return guard + " return 'ready'"
    return guard + """
p.OnCardDragStarted:Broadcast(ids[src])
p.OnCardDragEnded:Broadcast(ids[dst])
c:OnUpdateCards()
return 'sent'
"""


def positions(observed):
    """Locate live slot buttons via the controller's current click bindings."""
    return (live_query._FRAME + _DETAILS + f" local expected='{observed.encode().hex()}' "
            + _HELPERS + """
if not shop or not a.JokerCard.isHideJoker then return 'X/open' end
local points={}
for i,j in ipairs(jokers) do

 local t=_SP.DelegateEntry.EventIDTable[a.JokerCard.BindJokerClicked[i]]
 if not t or t.LuaObject~=a.JokerCard or t.Callback~=a.JokerCard.OnJokerClicked or t.Args[1]~=i then return 'X/order' end
 local x=t.Args[2]
 if not ready(x) or x:GetClass():GetName()~='UMG_Balatro_JokerCard_C' then return 'X/widget' end
 local button=x.Btn_Click
 if not ready(button) or button:GetVisibility()~=0 then return 'X/inactive' end
 local x0,y0,width,height=rect(button)
 points[i]=table.concat({i,j.JokerID,x0,y0,width,height},',')
end
return table.concat(points,';')
""")
