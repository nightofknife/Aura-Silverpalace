"""Guarded UMG events over the existing local bridge. No direct role or inventory mutation."""
from time import monotonic, sleep

from .. import umg_query
from ..world_menu import CHARACTER, WorldMenu
from .reader import MODEL, check


_PAGE = MODEL + umg_query._ROOT + umg_query._EMPTY_POPUP + """
if tostring(uid)~=account then return 'X/account' end
local train=modules.CharacterTraining
local identity=modules.CharacterIdentity
local main,dialog,popup
for _,p in ipairs(panels) do
 local k=p.kind
 if k=='UMG_CharacterShow_Main_C' and not main then main=p.widget
 elseif k=='UMG_CharacterIdentity_UpgradeUI_C' and not dialog then dialog=p.widget
 elseif finishing and k=='UMG_CharacterIdentity_Popup_Upgrade_C' and not popup then popup=p.widget
 elseif k=='UMG_BottomPopupPanel_C' and emptyPopup(p) then
 elseif k=='Image' and p.name=='Image_BottomMovieShow' then
 elseif k~='UMG_Common_BottomPlayerInfo_C' and k~='UMG_Common_ToastArea_C'
  and k~='UMG_BattleDynamicUI_NumberPop_C' and k~='UMG_CommonUIController_C'
  and k~='WBP_MainUI_WidgetBlur_C' then return 'X/blocked/'..k end
end
if not main then return 'X/open_character_identity' end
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
local function text(w) return tostring(w:GetText()) end
local mo=controller(train,main)
local current=train:GetCurrentCharacterData()
if not mo or not current or identity:GetIsPreviewMaxLevel()~=false then return 'wait' end
local actual=chars[current.inst_id]
if not actual or current.character_id~=actual.character_id then return 'X/character' end
local cid=actual.character_id
local key=actual.inst_id
local opened=dialog and controller(identity,dialog)
local slot=main.Slot_Identity:GetChildAt(0)
if dialog and not opened then return 'wait' end
if not dialog and (not visible(slot) or slot:GetClass():GetName()~='UMG_CharacterIdentity_V2_C'
 or tonumber(text(slot.Text_CharLevel))~=actual.level) then return 'wait' end
"""

_SELECT = """
if dialog then return 'X/dialog' end
if cid==wanted then return 'selected' end
local list=train:GetCharacterDataList()
local view=mo.HeadIconList
local here=train:GetCurrentCharacterIndex()
if #list~=bag:GetCharacterUnlockCount() or view:GetListItems()~=#list or list[here].inst_id~=key
 or not visible(view) then return 'X/list' end
local dest
for i,r in ipairs(list) do if r.character_id==wanted then dest=i end end
if not dest or dest==here then return 'X/missing' end
local entry=view:GetEntryWidgetFromItem(dest-1)
local icon=mo._view_head_icons[dest]
if not visible(entry) then
 if not scrolled then view:SetScrollOffset(dest-1) return 'scroll' end
 return 'wait'
end
if not icon or icon._widget~=entry or icon._inst_id~=list[dest].inst_id or icon.is_selected
 or chars[icon._inst_id].character_id~=wanted then return 'X/selection' end
return click(entry.Btn_Select)
"""

_FINISH = """
if cid~=wanted or actual.level~=lv or actual.exp~=xp or actual.break_level~=stage
 or bag:GetCharacterCurrentMaxLevel(key)~=cap then return 'X/result' end
if popup then
 local o=controller(identity,popup)
 if not o then return 'wait' end
 local c=popup.CharShow_Popup
 if not broke or o.breakLevel~=stage or text(c.CharShow_PopupBg:GetWidgetFromName('TextBlock_Title'))~='突破成功'
  or tonumber(text(popup:GetWidgetFromName('Text_Breakthrough_1')))~=previous
  or tonumber(text(popup:GetWidgetFromName('Text_Breakthrough_2')))~=cap then return 'X/unknown_result' end
 if finish_op=='success' then return click(c:GetWidgetFromName('Btn_Close')) end
 return 'popup'
end
if not dialog then return 'main' end
if finish_op=='close' then return click(dialog.UMG_Common_Top.WBP_Common_Btn_CloseGroup.Btn_ClickArea) end
return 'dialog'
"""

_CHECK = """
if cid~=wanted or actual.level~=lv or actual.exp~=xp or actual.break_level~=stage
 or bag:GetCharacterCurrentMaxLevel(key)~=cap then return 'X/role_changed' end
for id,n in pairs(before) do
 if bag:GetItemCount(id)~=n or n<(cost[id] or 0) then return 'X/inventory_changed' end
end
local caption=upgrade and '提升阅历' or '潜质突破'
if not upgrade and net:GetWorldLevelMax()<gate then return 'X/world' end
if op=='open' then
 if dialog or text(slot.Btn_Enhance.Text_Info)~=caption or not visible(slot.Btn_Enhance)
  or text(slot.Text_CharMaxLevel)~='/'..cap then return 'X/entry' end
 return click(slot.Btn_Enhance.Btn_ClickArea)
end
if not dialog then return 'wait' end
local kind=upgrade and 'UMG_CharacterIdentity_Enhance_C' or 'UMG_CharacterIdentity_Ascend_C'
local page
for _,o in pairs(identity.ViewModel.ControllerMap) do
 if o.WidgetBP and o.WidgetBP:GetClass():GetName()==kind and controller(identity,o.WidgetBP)==o then
  if page then return 'X/ambiguous' end
  page=o
 end
end
if not page or page.curInstID~=key or page:GetCurrentCharacterInstID()~=key then return 'wait' end
local w=page.WidgetBP
local prop=w.CharShow_ConsumeProp
local button=upgrade and w.Btn_LevelUp or w.Btn_Breakthrough
if op=='back' then return click(dialog.UMG_Common_Top.WBP_Common_Btn_CloseGroup.Btn_ClickArea) end
if not visible(prop) then return 'wait' end
if op=='inspect' then return 'ready' end
local list=page.materialItemList
local function number(s) return tonumber((s:gsub(',',''))) end
if upgrade then
 local bar=w.CharShow_RadialBar
 if #list~=4 or page.CostList:GetListItems()~=#list or tonumber(text(bar.Text_CurrentLevel))~=lv
  or text(bar.Text_Exp)~=xp..'/'..bag:GetCharacterMaxExp(key) then return 'X/level' end
 local left,chosen,seen=nil,0,{}
 for i,r in ipairs(list) do
  local id=r.item_id
  if not books[id] or books[id]~=r.exp or seen[id] or r.count<0 or r.count>(cost[id] or 0)
   then return 'X/book' end
  seen[id]=true
  if r.count<(cost[id] or 0) then left=i end
  chosen=chosen+r.count
 end
 if op=='insert' then
  if chosen~=expected or not left then return 'X/selection' end
  local cell=page.CostList:GetEntryWidgetFromItem(left-1)
  local row=list[left]
  if not visible(cell) or text(cell.ItemContent.Txt_Num):gsub(',','')~=row.count..'/'..before[row.item_id]
   then return 'X/cell' end
  return click(cell.Btn_ClickArea)
 end
 if left or not visible(bar.Text_NextLevel) or tonumber(text(bar.Text_NextLevel))~=goal
  or number(text(bar.Text_ExpGained))~=gain then return 'X/preview_level' end
else
 local bar=w.CharShow_Ascend
 if not visible(button) or w.Btn_LimitedText:IsVisible() or page.breakLevel~=stage or lv~=cap
  or text(bar.Text_Level)~=lv..'/'..cap or text(bar.Text_PreUpgrade)~=lv..'/'..goal
  or #list~=material_count or prop.UniFallView_Item:GetListItems()~=#list then return 'X/preview_stage' end
 local seen={}
 for i,r in ipairs(list) do
  local id=r.item_id
  local cell=prop.UniFallView_Item:GetEntryWidgetFromItem(i-1)
  if id==currency or seen[id] or cost[id]~=r.cost_count or before[id]~=r.current_count
   or not visible(cell) or text(cell.ItemContent.Txt_Num):gsub(',','')~=before[id]..'/'..cost[id]
   then return 'X/preview_materials' end
  seen[id]=true
 end
end
local label=text(prop.CharShow_MaterialCost.Text_MaterialConsumption)
if number(label:match('^消耗%s*<img id="T_Item_0004"/>%s*([%d,]+)$') or '')~=cost[currency]
 or not visible(button) or text(button.Text_Info)~=caption then return 'X/preview_cost' end
if op=='preview' then return 'ready' end
if op=='confirm' then return click(button.Btn_ClickArea) end
return 'X/action'
"""


def _int(n):
    check(type(n) is int and 0 <= n < 2**53)
    return str(n)


def _values(mapping):
    return "{" + ",".join(f"[{_int(k)}]={_int(v)}" for k, v in mapping.items()) + "}"


def script(reader, state, step, op, expected=0):
    check(op in ("open", "inspect", "insert", "preview", "back", "confirm"))
    role = step.before
    cat = reader.catalog
    upgrade = step.kind == "upgrade"
    goal = step.after.level if upgrade else step.after.cap
    gain = sum(cat.books.get(k, 0) * n for k, n in step.spend.items())
    tracked = set(step.spend) | (set(cat.books) if upgrade else set())
    before = {k: state.stock[k] for k in tracked}
    args = (role.id, role.level, role.xp, role.stage, role.cap, goal, gain, expected,
            len(step.spend)-1, 0 if upgrade else cat.gates[role.stage])
    return (f"local op='{op}' local upgrade={'true' if upgrade else 'false'} "
            "local wanted,lv,xp,stage,cap,goal,gain,expected,material_count,gate="
            + ",".join(map(_int, args)) + " local before,cost,books="
            + ",".join(map(_values, (before, step.spend, cat.books))) + " " + _CHECK)


class CharacterUI:
    def __init__(self, reader):
        self.reader = reader
        check(reader.uid.isdecimal())
        self.page = f"local account='{reader.uid}' " + _PAGE
        self.menu = WorldMenu(reader, CHARACTER)

    def enter(self):
        self.menu.enter()
        self.wait("if dialog then return 'X/dialog' end return 'identity'", "identity")

    def leave(self, *, to_world=False):
        if self.menu.origin is None and not to_world:
            return
        result = self.reader.request(self.page + """
if dialog then return 'X/dialog' end
local top=main.UMG_Common_Top_Character
if not visible(top) or not visible(top.WBP_Common_Btn_CloseGroup) then return 'X/close' end
return click(top.WBP_Common_Btn_CloseGroup.Btn_ClickArea)
""", write=True, transition="world")
        check(result == "sent", "未确认关闭角色界面，请检查游戏状态")
        sleep(.5)
        if self.menu.origin is None:
            self.ensure_world()
        else:
            self.menu.returned()

    def ensure_world(self):
        # Character identity opened from the main menu returns to that menu,
        # whereas the HUD shortcut returns directly to the world.
        if self.menu.location(include_main=True) == "main_menu":
            from ..synthesize_materials_query import ComposeUI
            ComposeUI(self.reader).close_menu()
        check(self.menu.location() == "world", "未确认从角色页返回大世界")

    def wait(self, body, wanted, timeout=5):
        until = monotonic() + timeout
        while True:
            result = self.reader.request(self.page + body)
            if result == wanted:
                return
            check(result == "wait" and monotonic() < until, f"角色界面未就绪 {result}")
            sleep(.12)

    def select(self, cid):
        scrolled = "false"
        until = monotonic() + 5
        while monotonic() < until:
            body = f"local wanted={_int(cid)} local scrolled={scrolled} " + _SELECT
            result = self.reader.request(self.page + body, write=True)
            if result == "selected":
                return
            if result == "sent":
                sleep(.45)
                self.wait(f"if not dialog and cid=={cid} then return 'ready' end return 'wait'", "ready")
                return
            check(result in ("wait", "scroll"), "切换角色失败")
            if result == "scroll":
                scrolled = "true"
            sleep(.35)
        raise ValueError("未找到目标角色")

    def action(self, state, step, op, expected=0):
        body = script(self.reader, state, step, op, expected)
        if op in ("preview", "inspect"):
            self.wait(body, "ready")
        else:
            result = self.reader.request(self.page + body, write=True)
            check(result == "sent", f"未确认按钮操作 {op}，请检查游戏界面")

    def prepare(self, state, step):
        self.select(step.before.id)
        self.action(state, step, "open")
        sleep(.45)
        self.action(state, step, "inspect")
        if step.kind == "upgrade":
            count = sum(step.spend.get(k, 0) for k in self.reader.catalog.books)
            for n in range(count):
                self.action(state, step, "insert", n)
                sleep(.05)
        sleep(.32)
        self.action(state, step, "preview")

    def back(self, state, step):
        self.action(state, step, "back")
        sleep(.35)
        self.wait("return not dialog and 'ready' or 'wait'", "ready")

    def finish(self, step):
        role = step.after
        args = (role.id, role.level, role.xp, role.stage, role.cap, step.before.cap)
        broke = step.kind == "breakthrough"
        page = ("local finishing=true local broke=" + ("true" if broke else "false")
                + " local wanted,lv,xp,stage,cap,previous=" + ",".join(map(_int, args)) + " " + self.page)
        # Each UI event is sent at most once. A different modal is never dismissed.
        deadline = monotonic() + 12
        handled = set()
        sleep(2)
        while monotonic() < deadline:
            status = self.reader.request(page + _FINISH)
            if status == "main":
                return
            if status in ("popup", "dialog") and status not in handled:
                op = "success" if status == "popup" else "close"
                if broke and status == "dialog" and "popup" not in handled:
                    sleep(.2)
                    continue
                check(self.reader.request(page + f"local finish_op='{op}' " + _FINISH, write=True) == "sent",
                      "养成已生效，请检查结果页面")
                handled.add(status)
                sleep(.55)
            else:
                sleep(.15)
        raise ValueError("养成已生效，未确认返回角色详情页")
