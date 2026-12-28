"""Game-side UI checks for 内幕交换. Each dispatch rechecks the same account and panel."""
from . import dungeon_query, pin_unlock_query, umg_query
from .growth.reader import MODEL


WORLD = dungeon_query._WORLD + """
if p then return 'X/guide' end
""" + pin_unlock_query._PLAYER + MODEL + """
if tostring(uid)~=account then return 'X/account' end
if not enter then return 'world' end
local nav=sp.SystemFunctionController
local jump,kind=nav:GetSystemJumpConfig(13404)
if jump.ID~=13404 or jump.JumpTypeID~=23 or kind.SystemFunctionGroup~='CommonShopUI'
 or #jump.IntArgs~=1 or jump.IntArgs[1]~=302 or dt.P_ShopTable[302].ID~=302
 or loc(dt.C_ShopUITable[302].NameID)~='内幕交换' or not nav:IsSystemJumpValid(13404)
 or not nav:IsSystemJumpUnlock(13404) or not nav:IsSystemJumpEnable(13404)
 then return 'X/shop_locked' end
nav:ExecuteSystemJump(13404)
return 'sent'
"""


PAGE = MODEL + umg_query._ROOT + umg_query._EMPTY_POPUP + umg_query._OBTAIN_EXIT + """
if tostring(uid)~=account or sp.UIManager.bErrorPanelShow then return 'X/account' end
local main,dialog,items
for _,p in ipairs(panels) do
 local k=p.kind
 if p.name=='Image_DisableInput' or p.layer=='CanvasPanel_LayerLoading' then return 'wait'
 elseif k=='UMG_GeneralShopUI_Main_V2_C' and not main then main=p.widget
 elseif (k=='UMG_PurchasePopup_Consumable_C' or k=='UMG_PurchasePopup_Basic_C') and not dialog then dialog=p.widget
 elseif k=='UMG_Common_ObtainItemsUI_C' and not items then items=p.widget
 elseif k=='UMG_MainUIController_C' then return 'wait'
 elseif k=='UMG_BottomPopupPanel_C' and emptyPopup(p) then
 elseif k~='UMG_Common_BottomPlayerInfo_C' and k~='UMG_Common_ToastArea_C'
  and k~='UMG_BattleDynamicUI_NumberPop_C' and k~='UMG_CommonUIController_C'
  and k~='UMG_TouchWidget_C' and k~='WBP_MainUI_WidgetBlur_C' then return 'X/blocked/'..k end
end
local function visible(w) return w and w:IsVisible() and w:GetIsEnabled() and w:GetRenderOpacity()>0 end
local function controller(mod,w)
 local c=mod and mod.ViewModel:GetWidgetLuaObjectByUserWidget(w)
 if c and c.WidgetBP==w and c.bIsShow and c.bOnControllerFadeInAnimationEndCalled and visible(w) then return c end
end
local checkedConfirm
local function click(b)
 if not b or (b~=checkedConfirm and not visible(b)) or b:GetVisibility()~=0
  or (b:GetClass():GetName()~='SPButton' and b:GetClass():GetName()~='Button') then return 'X/button' end
 b.OnClicked:Broadcast()
 return 'sent'
end
local function text(w) return tostring(w:GetText()) end
local function number(w) return tonumber((text(w):gsub(',',''))) end
local a=main and controller(modules.CommonShopUIModule,main)
if not a then return 'wait' end
local top=main.UMG_Common_Top
local sys=a.GeneralShopUISys
local s=modules.ShopModule:GetShopMainSystem()
local shop=s.CurrentShopInfo
if not shop or not s.ShopValidMap[302] then return 'wait' end
if shop.ShopID~=302 or sys.CurShopId~=302 or a.ShopMainSystem~=s or sys.ShopSys~=s
 or (owner and owner~=a.ControllerID) or text(top.WBP_Common_Title.Txt_System)~='内幕交换'
 or sys.CurShopMoneyType[302][1]~=21100008 or #sys.CurShopMoneyType[302]~=1 then return 'X/shop' end
if before then
 for id,n in pairs(before) do if bag:GetItemCount(id)~=n then return 'X/balance' end end
end
if op=='snapshot' then
 local rows={}
 for id,_ in pairs(targets) do rows[#rows+1]='I,'..id..','..bag:GetItemCount(id) end
 local groups={}
 for _,g in ipairs(dt.P_ShopTable[302].GoodsGroupArray) do groups[g]=true end
 for id,v in pairs(shop.CommodityInfos) do
  if targets[v.ItemID] then
   local r=dt.P_ShopGoodsTable[id]
   local data=sys.ShopItemListData[302][id]
   if not data or not r or not groups[v.Group] or r.Group~=v.Group or v.CommodityID~=id or r.ID~=id
    or v.CostID~=21100008 or r.CostID~=v.CostID or r.CostNum~=v.CostNum or r.ItemID~=v.ItemID
    or r.ItemNum~=v.ItemNum or r.LimitNum~=v.StoreMaxNum or data.CostID~=v.CostID
    or data.CommodityID~=id or data.ItemID~=v.ItemID or data.Cost_Money~=v.CostNum or data.DiscountVal~=0
    then return 'X/goods' end
   local n=v.StoreNum
   if r.LimitNum==-1 and data.IsLimitCount==false then n=-1
   elseif not data.IsLimitCount or data.StoreNum~=n or data.StoreMaxNum~=r.LimitNum then return 'wait' end
   if sys:IsCommodityLocked(id)==false then
    rows[#rows+1]=table.concat({'G',id,v.ItemID,v.ItemNum,v.CostID,v.CostNum,n,r.LimitNum},',')
   end
  end
 end
 return table.concat(rows,'|')
end
if items then
 if dialog then return 'wait' end
 if op=='finish' and before then
  return click(obtainExit(items))
 end
 if op=='result' then return 'items' end
 return 'X/items'
end
if op=='ready' or op=='result' then return dialog and 'wait' or tostring(a.ControllerID) end
if op=='close' and not dialog then return click(top.WBP_Common_Btn_CloseGroup.Btn_ClickArea) end
if not goods then return 'X/page' end
local r=dt.P_ShopGoodsTable[goods]
local v=shop.CommodityInfos[goods]
local data=sys.ShopItemListData[302][goods]
if not r or r.ItemID~=item or r.ItemNum~=pack or r.CostNum~=price or r.CostID~=21100008
 or not v or v.CommodityID~=goods or v.ItemID~=item or v.ItemNum~=pack or v.CostNum~=price or v.CostID~=21100008
 or not data or data.ItemID~=item or data.CostID~=21100008 or data.CommodityID~=goods or data.Cost_Money~=price
 or data.DiscountVal~=0 or sys:IsCommodityLocked(goods)~=false or before[21100008]<price*copies
 or (stock~=-1 and (data.StoreNum~=stock or v.StoreNum~=stock or stock<copies))
 or (stock==-1 and (r.LimitNum~=-1 or data.IsLimitCount~=false)) then return 'X/offer' end
local tab
for i,key in ipairs(sys.ShopPageSort) do
 local cfg=sys.C_ShopTabTable[key]
 if cfg.ShopID==302 then
  for _,group in ipairs(cfg.GoodsGroupArray) do
   if group==v.Group then if tab then return 'X/tab' end tab=i end
  end
 end
end
if not tab then return 'X/group' end
if sys.ShopPageSort[tab]~=sys.CurShopPageId then
 if dialog or op~='open' then return 'X/tab' end
 local row=main.UniFallView_TabTop:GetEntryWidgetFromItem(tab-1)
 if visible(row) and row:GetClass():GetName()=='UMG_StoreUI_Tab_Top_C' and click(row.Btn_Click)=='sent'
  then return 'tab' end
 return 'X/tab'
end
if op=='open' and not dialog then
 local list=main.UniFallView_ScrollBar
 local ids=sys:GetCurPageItemListDataSort()
 if list:GetListItems()~=#ids or not visible(list) then return 'wait' end
 for i,id in ipairs(ids) do
  if id==goods then
   local cell=list:GetEntryWidgetFromItem(i-1)
   if not visible(cell) then list:SetScrollOffset(i-1) return 'scroll' end
   if cell:GetClass():GetName()~='UMG_StoreUI_Exchange_Item_C' or text(cell.Text_Name)~=data.Name
    or number(cell.Text_Price)~=price then return 'X/row' end
   return click(cell.Btn_Click)
  end
 end
 return 'X/missing'
end
local o=dialog and controller(modules.GoodsClickPopupUIModule,dialog)
if not o then return 'wait' end
local u=o.GoodsClickPopupCommonSys
local info=u.CurWholeItemInfo
local frame=dialog:GetWidgetFromName('Frame')
local bar=frame:GetWidgetFromName('Common_ChangeQuantity')
local ex=frame:GetWidgetFromName('PurchasePopup_ExchangeCount')
local buttons=dialog.UMG_Popup_Bottom_Button
local n=o.CurPurchaseCount
if a.CurItemListChildId~=goods or sys.PopItemId~=goods or info.BindLuaObject~=sys or info.GoodsID~=goods
 or info.CurrencyItemID~=21100008 or info.ItemID~=item or info.ItemInfo.ItemID~=item or info.Price~=price
 or info.Name~=data.Name or info.Tag_Discount~=0 or u.OpenDisplayPrice~=price or not o.ActivePurchase
 or text(frame:GetWidgetFromName('ItemPopup_Title'):GetWidgetFromName('Text_Title'))~=data.Name
 or (stock~=-1 and info.RemainingCount~=stock) or o.PurchaseCostNum~=price
 or o.CurQuantityMaxCount<copies or before[item]+copies*pack>info.ItemInfo.HoldLimit then return 'X/detail' end
if n~=expected or u.CurBuyCount~=n or u.CurTotalCost~=n*price or number(ex.Text_Price)~=n*price
 or text(ex.Text_Num)~='兑换数量：<_H_Title30>'..n..'</>' then return 'wait' end
if op=='add' and n<copies and visible(bar) then return click(bar.Button_Add.Btn_ClickArea) end
if n~=copies or not visible(buttons.Btn_1) or text(buttons.Btn_1.Text_Info)~='确认'
 or text(buttons.Btn_2.Text_Info)~='取消' or o.bConfirmBtnDisableNotHit~=false then return 'X/quantity' end
--[[ The light button draws its caption separately from the transparent SPButton. ]]
local primary=buttons.Btn_1
local hit=primary.Btn_ClickArea
if not visible(primary.Text_Info) or not hit or not hit:IsVisible() or not hit:GetIsEnabled()
 or hit:GetVisibility()~=0 or hit~=primary:GetWidgetFromName('Btn_ClickArea')
 or hit:GetClass():GetName()~='SPButton' then return 'X/confirm_area' end
if hit:GetRenderOpacity()==0 then
 local slate=UE.USlateBlueprintLibrary
 local size=slate.GetLocalSize(hit:GetCachedGeometry())
 local frameSize=slate.GetLocalSize(primary:GetCachedGeometry())
 if primary:GetClass():GetName()~='UMG_Common_Btn_Primary_Light_C'
  or size.X<=0 or size.Y<=0 or math.abs(size.X-frameSize.X)>1 or math.abs(size.Y-frameSize.Y)>1
  then return 'X/confirm_size' end
end
checkedConfirm=hit
if op=='preview' then return 'ready' end
if op=='cancel' then return click(buttons.Btn_2.Btn_ClickArea) end
"""

# The irreversible event is absent even from the text of preview requests.
CONFIRM = """
if op=='confirm' then return click(buttons.Btn_1.Btn_ClickArea) end
return 'X/action'
"""
