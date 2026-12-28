"""Account-bound material composition through visible game UI controls."""
from time import monotonic, sleep

from . import umg_query
from .growth.reader import MODEL, check
from .growth.ui import _int, _values
from .synthesize_materials import MATERIALS, PRODUCTS, Recipe, ingredient, recipe_id
from .world_menu import Shortcut, WorldMenu

MENU = Shortcut("OpenMenu", 11801, "icon_hud_lukou_caidan", "Escape", "UMG_MainMenu_V2_C")
IDS = sorted(MATERIALS | {1})
INVENTORY = MODEL + " local ids={" + ",".join(map(str, IDS)) + "} " + """
add(uid)
for _,id in ipairs(ids) do
 local item=dt.P_ItemTable[id]
 if not item or item.ID~=id or id~=1 and item.HoldLimit~=99999 then return 'X/item' end
 add(id,bag:GetItemCount(id))
end
return table.concat(out,'|')
"""

_PAGE = MODEL + umg_query._ROOT + umg_query._EMPTY_POPUP + umg_query._OBTAIN_EXIT + """
if tostring(uid)~=account or sp.UIManager.bErrorPanelShow then return 'X/session' end
local menu,main,items
for _,p in ipairs(panels) do
 local k=p.kind
 if p.name=='Image_DisableInput' or p.layer=='CanvasPanel_LayerLoading' then return 'wait'
 elseif k=='UMG_MainMenu_V2_C' and not menu then menu=p.widget
 elseif k=='UMG_ItemCompose_C' and not main then main=p.widget
 elseif k=='UMG_Common_ObtainItemsUI_C' and not items and (op=='finish' or op=='dismiss' or op=='closed') then items=p.widget
 elseif k=='UMG_BottomPopupPanel_C' and emptyPopup(p) then
 elseif k~='UMG_Common_BottomPlayerInfo_C' and k~='UMG_Common_ToastArea_C'
  and k~='UMG_BattleDynamicUI_NumberPop_C' and k~='UMG_CommonUIController_C'
  and k~='WBP_MainUI_WidgetBlur_C' then return 'X/blocked/'..k end
end
local function visible(w)
 return w and w:IsVisible() and w:GetIsEnabled() and w:GetRenderOpacity()>0
end
local function controller(mod,w)
 local o=mod and mod.ViewModel:GetWidgetLuaObjectByUserWidget(w)
 if o and o.WidgetBP==w and o.bIsShow and o.bOnControllerFadeInAnimationEndCalled and visible(w) then return o end
end
local function clickable(b)
 return b and b:IsVisible() and b:GetIsEnabled() and b:GetVisibility()==0 and b:IsA(UE.UButton:StaticClass())
end
local function click(b)
 if not clickable(b) then return 'X/button' end
 b.OnClicked:Broadcast()
 return 'sent'
end
if menu and main or not menu and not main then return 'wait' end
if items then
 if op=='closed' then return 'wait' end
 if not main or not after or not visible(items) then return 'X/popup' end
 for id,n in pairs(after) do if bag:GetItemCount(id)~=n then return 'X/receipt' end end
 if op=='finish' then return 'items' end
 return click(obtainExit(items))
end
if op=='dismiss' then return 'X/popup' end
"""

_MENU = _PAGE + """
if not menu then return 'wait' end
local module=modules.MainMenuSubModule
local o=controller(module,menu)
if not o then return 'wait' end
if op=='close' then return click(menu.UMG_Common_Top_OnlyClose.UMG_Common_Btn_CloseGroup.Btn_ClickArea) end
if op=='inspect' then return tostring(o.NowPage) end
if op=='next' and o.NowPage==1 then return click(menu.Btn_NextPage.Btn_ClickArea) end
if o.NowPage~=2 or op~='compose' then return 'X/menu' end
local side=module.ViewModel.ControllerMap[o.CoreFuncListControllerID[3]]
local b=side.BtnList[1]
local jump=sp.SystemFunctionController
if side.MenuBtnInfos[1].JumpID~=13303 or not visible(b) or tostring(b.Text_Name:GetText())~='合成'
 or not jump:IsSystemJumpValid(13303) or not jump:IsSystemJumpUnlock(13303)
 or not jump:IsSystemJumpEnable(13303) then return 'X/entry' end
return click(b.Btn_Click)
"""

_MAIN = _PAGE + " local sources=" + _values({k: ingredient(k) for k in PRODUCTS}) + " " + """
if not main then return 'wait' end
local o=controller(modules.ItemComposeUI,main)
if not o then return 'wait' end
if op=='close' then return click(main.UMG_Common_Top.WBP_Common_Btn_CloseGroup.Btn_ClickArea) end
if o.ShowTabType~=1 then return 'X/tab' end
local list=main.List_Materials
if not visible(list) or list:GetListItems()~=#o.RecipeList or #o.RecipeList==0 then return 'wait' end
local function recipe(r)
 local row=dt.P_ItemComposeRecipeTable[r.ID]
 if not row or row.ItemComposeType~=1 or row.ID~=r.ID or row.ResultItemID~=r.ResultItemID
  or row.MoneyCostCount~=0 or r.MoneyCostCount~=0 or row.IsDefaultUnlock~=true
  or #row.ComposeCostID~=1 or #r.ComposeCostID~=1 or row.ComposeCostID[1]~=r.ComposeCostID[1] then return end
 local cost=dt.P_ItemComposeCostTable[row.ComposeCostID[1]]
 if cost and cost.ID==row.ID and #cost.CostItemID==1 and cost.CostItemID[1]==sources[r.ResultItemID]
  and cost.CostItemCount==3 then return cost end
end
"""

_RECIPES = _MAIN + " local products=" + _values(dict.fromkeys(sorted(PRODUCTS), 1)) + """
for _,r in ipairs(o.RecipeList) do
 if products[r.ResultItemID] then
  local cost=recipe(r)
  if not cost then return 'X/recipe' end
  out[#out+1]=table.concat({r.ID,r.ResultItemID,cost.CostItemCount,r.MoneyCostCount},',')
 end
end
if #out==0 then return 'X/unavailable' end
return table.concat(out,'|')
"""

_STEP = _MAIN + """
for id,n in pairs(before) do
 if bag:GetItemCount(id)~=n then return 'X/inventory' end
end
local index
for i,r in ipairs(o.RecipeList) do
 if r.ResultItemID==product then
  if index or r.ID~=rid or not recipe(r) or r.CompositeState~=1 then return 'X/recipe' end
  index=i
 end
end
if not index then return 'X/unavailable' end
if o.NowRecipeIndex~=index then
 if op~='select' then return 'wait' end
 local row=list:GetEntryWidgetFromItem(index-1)
 if not visible(row) then
  if scrolled then return 'wait' end
  list:SetScrollOffset(index-1)
  return 'scroll'
 end
 return click(row.Btn_ClickArea)
end
local a=o.CompositeOptionLuaObject
local w=main.UMG_CompositeOptions
if o.NowRecipeData~=o.RecipeList[index] or not a or a.WidgetBP~=w or not visible(w)
 or a.RecipeID~=rid or a.NowRecipeData~=o.NowRecipeData or not a.bOnControllerFadeInAnimationEndCalled
 or a.ShowTabType~=1 or not a.IsCanSynthesized or not a.IsCanClick then return 'wait' end
if a.MaxComposeCount<count or before[sources[product]]<3*count or before[product]+count>99999 then return 'X/count' end
local function valid(items)
 return items and #items==1 and items[1].ItemID==sources[product] and items[1].CostID==rid and items[1].Count==3
end
if not valid(a.ConsumptionList) or not valid(a.MaterialChoiceDisplayObject.DataList) then return 'X/cost' end
local n=a.SynthesisCount
if n<1 or n>a.MaxComposeCount or tostring(w.RichTxt_ComposeNum:GetText()):gsub(',','')~='合成数量：'..n then return 'wait' end
if op=='select' or op=='quantity' then return tostring(n)..','..a.MaxComposeCount end
if n~=expected then return 'X/count_changed' end
local q=w.UMG_Common_ChangeQuantity
if op=='max' and count==a.MaxComposeCount and n<count then return click(q.Button_Max.Btn_ClickArea) end
if op=='add' and n<count then return click(q.Button_Add.Btn_ClickArea) end
if op=='reduce' and n>count then return click(q.Button_Reduce.Btn_ClickArea) end
local b=w.Btn_Compose_NoMoney
local cells=w.UMG_MaterialChoiceDisplay.List_Consumables
local cell=cells:GetEntryWidgetFromItem(0)
if cells:GetListItems()~=1 or not visible(cell)
 or tostring(cell.ItemContent.Txt_Num:GetText()):gsub(',','')~=before[sources[product]]..'/'..(3*n) then return 'X/display' end
if n~=count or not visible(b) or not visible(b.Text_Info) or tostring(b.Text_Info:GetText())~='合成'
 or not clickable(b.Btn_ClickArea) then return 'X/preview' end
if op=='preview' then return 'ready' end
if op=='confirm' then return click(b.Btn_ClickArea) end
return 'X/action'
"""


class ComposeUI:
    def __init__(self, reader):
        self.reader = reader

    def inventory(self):
        uid, *rows = self.reader.request(INVENTORY).split("|")
        check(uid.isascii() and uid.isdecimal() and int(uid) > 0 and self.reader.uid in ("", uid),
              "游戏账号发生变化")
        self.reader.uid = uid
        stock = {}
        for row in rows:
            key, value = map(int, row.split(","))
            check(key not in stock and 0 <= value < 2**53, "库存数量无效")
            stock[key] = value
        check(sorted(stock) == IDS, "库存快照不完整")
        self.reader.verify()
        return stock

    def _request(self, body, op, *, write=False):
        check(self.reader.uid.isascii() and self.reader.uid.isdecimal(), "账号标识无效")
        prefix = f"local account='{self.reader.uid}' local op='{op}' "
        deadline = monotonic() + 8
        while True:
            result = self.reader.request(prefix + body, write=write,
                                         transition="world" if op == "close" and body == _MENU else None)
            if result != "wait" or op == "confirm":
                return result
            check(monotonic() < deadline, f"合成页未就绪 {op}")
            sleep(.15)

    def _click(self, body, op):
        check(self._request(body, op, write=True) == "sent", f"未确认合成页操作 {op}")

    def enter(self):
        self.menu = WorldMenu(self.reader, MENU)
        self.menu.enter()
        check(self.menu.origin is not None, "请从大世界启动")
        if self._request(_MENU, "inspect") == "1":
            self._click(_MENU, "next")
            sleep(.75)
        self._click(_MENU, "compose")

    def leave(self):
        if self._request(_PAGE + "return main and 'main' or 'menu'", "location") == "main":
            self._click(_MAIN, "close")
            sleep(.75)
        self.close_menu()
        self.menu.returned()

    def close_menu(self):
        """Only a verified main menu, with no other active panel, can be closed."""
        check(self._request(_MENU, "inspect") in ("1", "2"), "未确认主菜单页码")
        self._click(_MENU, "close")
        sleep(.55)

    def recipes(self):
        found = {}
        for row in self._request(_RECIPES, "recipes").split("|"):
            r = Recipe(*map(int, row.split(",")))
            check(r.product in PRODUCTS and r.product not in found and (r.units, r.fee) == (3, 0)
                  and r.id == recipe_id(r.product),
                  "合成配方已变化")
            found[r.product] = r
        return found

    @staticmethod
    def _step(recipe, count, before, expected):
        args = ",".join(map(_int, (recipe.id, recipe.product, count, expected)))
        return f"local rid,product,count,expected={args} local before={_values(before)} " + _STEP

    def prepare(self, recipe, count, before):
        body = self._step(recipe, count, before, 0)
        result = self._request(body, "select", write=True)
        if result == "scroll":
            sleep(.35)
            result = self._request("local scrolled=true " + body, "select", write=True)
        if result == "sent":
            sleep(.4)
            result = self._request(body, "quantity")
        n, maximum = map(int, result.split(","))
        while n != count:
            op = "max" if count == maximum else "add" if n < count else "reduce"
            self._click(self._step(recipe, count, before, n), op)
            n = maximum if op == "max" else n + (1 if op == "add" else -1)
            sleep(.08)
        check(self._request(self._step(recipe, count, before, count), "preview") == "ready",
              "未核实合成预览")

    def confirm(self, recipe, count, before):
        self._click(self._step(recipe, count, before, count), "confirm")

    def finish(self, after):
        body = "local after=" + _values(after) + " " + _MAIN
        # Wait for the actual result popup rather than the still-mounted list.
        check(self._request(body + "return 'wait'", "finish") == "items", "未确认合成结果弹窗")
        sleep(.85)
        self._click(body + "return 'X/popup'", "dismiss")
        check(self._request(body + "return 'ready'", "closed") == "ready", "未返回合成列表")
