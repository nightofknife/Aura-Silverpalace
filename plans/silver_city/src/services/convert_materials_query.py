"""Verified PC menu path and single-frame checks for the material conversion tab."""
from . import umg_query
from .growth.reader import MODEL
from .growth.skills import BASE_BOOKS, STORY
from .world_menu import Shortcut

MENU = Shortcut("OpenMenu", 11801, "icon_hud_lukou_caidan", "Escape", "UMG_MainMenu_V2_C")
SOURCE = 14300001
PRODUCTS = tuple(range(11740001, 11740008))
TRACKED = (SOURCE, *PRODUCTS, STORY, *sorted(BASE_BOOKS), 1)


def source_for(item):
    return STORY if item in BASE_BOOKS else SOURCE


# This tab is backed by ItemCompose, not just ExchangeTable. Reject drift in
# either table, extra costs, changed ratios or a remapped destination.
_MODEL = MODEL + """
local function recipe(target)
 local book=target<11740000
 local i=book and target//1000-11400 or target-11740000
 local source=book and 14300002 or 14300001
 local id=book and 124+4*i or 98+4*i
 local eid=book and 10004+4*i or 10000+i
 local e=dt.P_ExchangeTable[eid]
 local j=dt.C_SystemJumpTable[(book and 13310 or 13320)+i]
 local r=dt.P_ItemComposeRecipeTable[id]
 local c=dt.P_ItemComposeCostTable[id]
 if not e or e.ID~=eid or e.NeedItemID~=source or e.NeedItemCount~=1
  or e.DestItemID~=target or e.DestItemCount~=1 or not j or j.JumpTypeID~=31
  or #j.IntArgs~=2 or j.IntArgs[1]~=2 or j.IntArgs[2]~=id
  or not r or r.ID~=id or r.ItemComposeType~=2 or r.ResultItemID~=target or r.MoneyCostCount~=0
  or #r.ComposeCostID~=1 or r.ComposeCostID[1]~=id or not c or c.ID~=id
  or #c.CostItemID~=1 or c.CostItemID[1]~=source or c.CostItemCount~=1 then return end
 return r
end
"""

SNAPSHOT = _MODEL + """
add(uid)
for i=1,13 do
 if i==1 or i==8 then add(bag:GetItemCount(i==1 and 14300001 or 14300002)) end
 local r=recipe(i<=7 and 11740000+i or 11400001+(i-7)*1000)
 if not r then return 'X/recipe' end
 local item=bag.ItemTableReader:GetReadonlyItemInfoById(r.ResultItemID)
 if not item or item.HoldLimit~=99999 then return 'X/limit' end
 add(bag:GetItemCount(r.ResultItemID))
end
add(bag:GetItemCount(1))
return table.concat(out,',')
"""

_PAGE = _MODEL + umg_query._ROOT + umg_query._EMPTY_POPUP + umg_query._OBTAIN_EXIT + """
if tostring(uid)~=account then return 'X/account' end
if sp.UIManager.bErrorPanelShow then return 'X/error' end
local menu,main,items,hud
for _,p in ipairs(panels) do
 local k=p.kind
 if p.name=='Image_DisableInput' or p.layer=='CanvasPanel_LayerLoading' then return 'wait'
 elseif k=='UMG_MainMenu_V2_C' and not menu then menu=p.widget
 elseif k=='UMG_ItemCompose_C' and not main then main=p.widget
 elseif k=='UMG_Common_ObtainItemsUI_C' and not items then items=p.widget
 elseif k=='UMG_MainUIController_C' and not hud then hud=true
 elseif k=='UMG_BottomPopupPanel_C' and emptyPopup(p) then
 elseif k=='Image' and p.name=='Image_BottomMovieShow' then
 elseif k~='UMG_Common_BottomPlayerInfo_C' and k~='UMG_Common_ToastArea_C'
  and k~='UMG_BattleDynamicUI_NumberPop_C' and k~='UMG_CommonUIController_C'
  and k~='UMG_TouchWidget_C' and k~='WBP_MainUI_WidgetBlur_C' then return 'X/blocked/'..k end
end
local function visible(x)
 return x and x:IsVisible() and x:GetIsEnabled() and x:GetRenderOpacity()>0
end
local function controller(mod,w)
 local o=mod.ViewModel:GetWidgetLuaObjectByUserWidget(w)
 if o and o.WidgetBP==w and o.bIsShow and o.bOnControllerFadeInAnimationEndCalled and visible(w) then return o end
end
local function click(b)
 if not b or not b:IsVisible() or not b:GetIsEnabled() or b:GetVisibility()~=0
  or (b:GetClass():GetName()~='SPButton' and b:GetClass():GetName()~='Button') then return 'X/button' end
 b.OnClicked:Broadcast()
 return 'sent'
end
local function text(x) return tostring(x:GetText()) end
if before then
 for id,n in pairs(before) do if bag:GetItemCount(id)~=n then return 'X/stock' end end
end
if hud then
 if not main and not menu and not items and op=='state' then return 'world' end
 return 'wait'
end
if menu and main then return 'wait' end
if items then
 if not main or menu or not before then return 'X/modal' end
 if op=='result' then return click(obtainExit(items)) end
 if op=='state' then return 'items' end
 return 'X/modal'
end
if menu then
 local module=modules.MainMenuSubModule
 local o=controller(module,menu)
 if not o or not o.MenuBtnReady then return 'wait' end
 if op=='state' then return 'menu'..o.NowPage end
 if op=='exit' then return click(menu.UMG_Common_Top_OnlyClose.UMG_Common_Btn_CloseGroup.Btn_ClickArea) end
 if op=='next' and o.NowPage==1 then return click(menu.Btn_NextPage.Btn_ClickArea) end
 if op~='open' or o.NowPage~=2 then return 'X/menu' end
 local side=module.ViewModel.ControllerMap[o.CoreFuncListControllerID[3]]
 local b=side.BtnList[1]
 if side.MenuBtnInfos[1].JumpID~=13303 or not visible(b) or text(b.Text_Name)~='合成'
  or dt.C_SystemJumpTable[13303].JumpTypeID~=31 then return 'X/entry' end
 return click(b.Btn_Click)
end
if not main then return 'wait' end
local o=controller(modules.ItemComposeUI,main)
if not o then return 'wait' end
if op=='state' then return 'tab'..o.ShowTabType end
if op=='back' then return click(main.UMG_Common_Top.WBP_Common_Btn_CloseGroup.Btn_ClickArea) end
local tabs=o.TopTabController.WidgetBP.List_Tab
if not visible(tabs) or tabs:GetListItems()~=#o.TabsData or o.TabsData[2].ID~=2
 or o.TabsData[2].Name~=1012200002 then return 'X/tabs' end
if op=='tab' and o.ShowTabType~=2 then return click(tabs:GetEntryWidgetFromItem(1).Btn_ClickArea) end
if o.ShowTabType~=2 or text(main.UMG_Common_Top.WBP_Common_Title.Txt_System)~='材料转化' then return 'wait' end
"""

_CONVERT = """
local r=recipe(wanted)
local source=wanted<11740000 and 14300002 or 14300001
if not r or not before or goal<1 or goal>before[source] or before[wanted]+goal>99999 then return 'X/recipe' end
local list=main.List_Materials
if not visible(list) or list:GetListItems()~=#o.RecipeList then return 'wait' end
local index
for i,row in ipairs(o.RecipeList) do
 if row.ResultItemID==wanted then
  if index or row.ID~=r.ID or row.ItemComposeType~=2 or row.MoneyCostCount~=0
   or #row.ComposeCostID~=1 or row.ComposeCostID[1]~=r.ID then return 'X/selection' end
  index=i
 end
end
if not index then return 'X/unavailable' end
if o.NowRecipeIndex~=index then
 if op~='select' then return 'wait' end
 local entry=list:GetEntryWidgetFromItem(index-1)
 if not visible(entry) then
  if scrolled then return 'wait' end
  list:SetScrollOffset(index-1)
  return 'scroll'
 end
 if entry:GetClass():GetName()~='UMG_Common_Item_Large_C' then return 'X/entry' end
 return click(entry.Btn_ClickArea)
end
if op=='select' then return 'selected' end
local a=o.CompositeOptionLuaObject
local w=main.UMG_CompositeOptions
local title=bag.ItemTableReader:GetReadonlyItemInfoById(wanted)
if not visible(w) or not a or a.WidgetBP~=w or a.ShowTabType~=2 or a.RecipeID~=r.ID
 or o.NowRecipeData~=o.RecipeList[index] or a.NowRecipeData~=o.NowRecipeData
 or text(main.UMG_Material_Display.RhTxt_Name)~=tostring(sp.LocalizeUtil.GetLocalizeText(title.Name))
 or not a.IsCanSynthesized or not a.IsCanClick then return 'wait' end
local n=a.SynthesisCount
local d=a.MaterialChoiceDisplayObject
local function valid(rows)
 return #rows==1 and rows[1].ItemID==source and rows[1].CostID==r.ID and rows[1].Count==1
end
if not valid(a.ConsumptionList) or not valid(d.DataList) or d.WidgetBP~=w.UMG_MaterialChoiceDisplay
 or d.WidgetBP.List_Consumables:GetListItems()~=1 or a.MaxComposeCount<goal
 or n<1 or n>a.MaxComposeCount then return 'X/materials' end
local cell=d.WidgetBP.List_Consumables:GetEntryWidgetFromItem(0)
local b=w.Btn_Compose_NoMoney
if not visible(cell) or text(cell.ItemContent.Txt_Num):gsub(',','')~=before[source]..'/'..n
 or text(w.RichTxt_ComposeNum):gsub(',','')~='合成数量：'..n
 or not visible(b) or text(b.Text_Info)~='合成' then return 'wait' end
if op=='quantity' then return tostring(n) end
if n~=expected then return 'X/changed' end
local slider=w.UMG_Common_ChangeQuantity
if op=='adjust' and n~=goal then
 local key=n<goal and slider.Button_Add or slider.Button_Reduce
 if not visible(key) then return 'X/slider' end
 return click(key.Btn_ClickArea)
end
if n~=goal then return 'X/quantity' end
"""


def script(uid, op, stock=None, item=0, goal=0, expected=0):
    if not uid.isascii() or not uid.isdecimal() or op not in (
        "state", "exit", "next", "open", "tab", "back", "result",
        "select", "quantity", "adjust", "preview", "confirm",
    ):
        raise ValueError("转化操作或账号无效")
    prefix = f"local account='{uid}' local op='{op}' "
    if stock is not None:
        if set(stock) != set(TRACKED) or any(type(n) is not int or not 0 <= n < 2**53 for n in stock.values()):
            raise ValueError("库存不完整")
        prefix += "local before={" + ",".join(f"[{k}]={stock[k]}" for k in TRACKED) + "} "
    if op in ("select", "quantity", "adjust", "preview", "confirm"):
        if (type(item) is not int or item not in (*PRODUCTS, *BASE_BOOKS) or type(goal) is not int or not 1 <= goal <= 99999
                or type(expected) is not int or not 0 <= expected <= 99999 or stock is None):
            raise ValueError("转化参数无效")
        body = prefix + f"local wanted,goal,expected={item},{goal},{expected} " + _PAGE + _CONVERT
        # A preview request must never carry the event that spends materials.
        if op == "confirm":
            return body + " return click(b.Btn_ClickArea)"
        return body + (" return 'ready'" if op == "preview" else " return 'X/operation'")
    return prefix + _PAGE + " return 'X/page'"
