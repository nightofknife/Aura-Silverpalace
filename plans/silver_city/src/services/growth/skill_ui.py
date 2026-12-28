"""Guarded skill-tree UI actions. Only the checked confirm operation may spend."""
from time import monotonic, sleep

from .. import umg_query
from .reader import MODEL, check
from .ui import CharacterUI, _int, _values


_PAGE = MODEL + umg_query._ROOT + umg_query._EMPTY_POPUP + """
if tostring(uid)~=account or sp.UIManager.bErrorPanelShow then return 'X/account' end
local train=modules.CharacterTraining
local talent=modules.CharacterTalentSkill
local main,detail,popup
for _,p in ipairs(panels) do
 local k=p.kind
 if p.name=='Image_DisableInput' or p.layer=='CanvasPanel_LayerLoading' then return 'wait'
 elseif k=='UMG_CharacterShow_Main_C' and not main then main=p.widget
 elseif k=='UMG_CharacterTalent_UpgradeUI_C' and not detail then detail=p.widget
 elseif op=='finish' and not popup and (k=='UMG_CharacterTalent_Popup_Activate_C'
  or k=='UMG_CharacterTalent_Popup_Upgrade_C') then popup=p.widget
 elseif k=='UMG_BottomPopupPanel_C' and emptyPopup(p) then
 elseif k=='Image' and p.name=='Image_BottomMovieShow' then
 elseif k~='UMG_Common_BottomPlayerInfo_C' and k~='UMG_Common_ToastArea_C'
  and k~='UMG_BattleDynamicUI_NumberPop_C' and k~='UMG_CommonUIController_C'
  and k~='WBP_MainUI_WidgetBlur_C' then return 'X/blocked/'..k end
end
local function visible(x)
 return x and x:IsVisible() and x:GetIsEnabled() and x:GetRenderOpacity()>0
end
local function controller(mod,w)
 local obj=mod and w and mod.ViewModel:GetWidgetLuaObjectByUserWidget(w)
 if obj and obj.WidgetBP==w and obj.bIsShow and obj.bOnControllerFadeInAnimationEndCalled and visible(w)
  then return obj end
end
local function click(b)
 if not visible(b) or b:GetVisibility()~=0 or (b:GetClass():GetName()~='SPButton'
  and b:GetClass():GetName()~='Button') then return 'X/button' end
 b.OnClicked:Broadcast()
 return 'sent'
end
local function text(w) return tostring(w:GetText()) end
local mo=controller(train,main)
local current=mo and train:GetCurrentCharacterData()
if not current then return 'wait' end
local r=chars[current.inst_id]
if not r or r.character_id~=current.character_id then return 'X/current' end
local cid=r.character_id
local tab=train:GetCurrentTrainingTab()
if tab~=mo:GetSelectedTrainingTab() then return 'wait' end
if tab~=1 and tab~=2 then return 'X/tab' end
if tab==1 and detail then return 'wait' end
local selected,tree
if tab==2 then
 if not talent or talent.SubSystems.Data._is_preview_max_level~=false then return 'X/talent_preview' end
 if detail then
  selected=controller(talent,detail)
  if not selected then return 'wait' end
  local title=detail.UMG_Common_Currency_Cell.WBP_Common_Title
  if text(title.Txt_Title)~='角色手法' then return 'X/title' end
 else
  tree=controller(talent,main.Slot_Talent:GetChildAt(0))
  if not tree then return 'wait' end
 end
end
if op=='state' then
 return table.concat({detail and 'detail' or tab==2 and 'tree' or 'identity',cid,
  selected and selected._current_node_id or 0},',')
end
if cid~=wanted then return 'X/role' end
if op=='back' and selected then
 return click(detail.UMG_Common_Currency_Cell.WBP_Common_Btn_CloseGroup.Btn_ClickArea)
end
if op=='tree' or op=='identity' then
 if detail or (op=='tree')~=(tab==1) then return 'X/tab_context' end
 local go=op=='tree' and 2 or 1
 local slot=go==2 and 'Slot_Talent' or 'Slot_Identity'
 local module=go==2 and 'CharacterTalentSkill' or 'CharacterIdentity'
 local list=mo.TabList
 local tabs=train:GetCurrentTrainingTabConfigList()
 if not visible(list) or list:GetListItems()~=#tabs then return 'X/list' end
 local target
 for i,v in ipairs(tabs) do
  if v.Tab==go then
   if target or v.SubModuleName~=module or v.Slot~=slot or v.EntryFunction~=go then return 'X/tab_id' end
   target=list:GetEntryWidgetFromItem(i-1)
  end
 end
 if not visible(target) or target:GetClass():GetName()~='UMG_CharacterShow_TabItem_C' then return 'X/tab_row' end
 return click(target.Button_Click)
end
"""

_NODE = """
local td=bag.SubSystems.TalentData
local live=td._talent_data[r.inst_id]
local map=td._character_template_map[cid].SkillNodeTemplateMap
local spec=map[node]
local skill=live and live.SkillNodeMap[node]
if not live or live.ID~=r.inst_id or live.CharacterID~=cid or not skill or skill.ID~=node
 or not spec or spec.SkillID~=sid or spec.SkillInitLevel+skill.Level~=level or skill.ExtraLevel~=bonus
 or r.level~=lv or r.break_level~=stage then return 'X/skill_changed' end
local name=tostring(sp.LocalizeUtil.GetLocalizeText(dt.C_SkillGrowthUITable[sid].Name))
if hex(name)~=expected_name then return 'X/skill_name' end
if op=='finish' then
 if not selected or selected._current_node_id~=node then return 'wait' end
 if not popup then return 'wait' end
 local pc=controller(talent,popup)
 if not pc then return 'wait' end
 if pc._inst_id~=r.inst_id or pc._node_id~=node then return 'X/skill_result' end
 local panel
 if node==5 then
  panel=popup.UMG_CharacterShow_Popup
  if popup:GetClass():GetName()~='UMG_CharacterTalent_Popup_Activate_C' or level~=1 or not visible(panel)
   or text(panel.CharShow_PopupBg:GetWidgetFromName('TextBlock_Title'))~='成功掌握'
   or text(popup:GetWidgetFromName('Text_Name'))~=name then return 'X/skill_result' end
 else
  panel=popup.CharShow_Popup
  if popup:GetClass():GetName()~='UMG_CharacterTalent_Popup_Upgrade_C' or not visible(panel)
   or text(panel.CharShow_PopupBg:GetWidgetFromName('TextBlock_Title'))~='升级成功'
   or pc._level_before~=level-1 or pc._level_after~=level
   or text(popup:GetWidgetFromName('Text_Reinforcement_1'))~='Lv.'..(level-1)
   or text(popup:GetWidgetFromName('Text_Reinforcement_2'))~='Lv.'..level then return 'X/skill_result' end
 end
 return click(panel:GetWidgetFromName('Btn_Close'))
end
if op=='choose' then
 local chain=selected and selected._view_training_chains[node]
 local row=tree and tree._view_skill_nodes[node] or chain and chain._view_skill_node
 if not row or row:GetNodeID()~=node or row._view_node:GetNodeID()~=node
  or not visible(row._widget) or row._widget.CharTal_SkillItem~=row._view_node._widget
  or not visible(row._view_node._widget) or tree and text(row._widget.Text_SkillName)~=name
  then return 'X/node' end
 return click(row._view_node._widget.Btn_Click)
end
if not selected or selected._current_node_id~=node then return 'wait' end
local info=detail.CharTal_Content.CharTal_Info
local base=info.CharTal_BasicInfo
local chain=selected._view_training_chains[node]
if not chain or chain._view_skill_node:GetNodeID()~=node or not visible(base)
 or text(base.Text_Name)~=name then return 'wait' end
local actual=text(base.Text_Level)
if node==5 then
 if level~=0 or actual~='未掌握' then return 'X/passive' end
elseif actual~='Lv.'..level and actual~='Lv.'..(level+bonus) then return 'X/level' end
local rank=skill.Level+1
if rank>spec.MaxLevel or r.level<spec.BaseData.UnlockLevel or (spec.BreakLevelLimitMap[rank] or 0)>stage
 then return 'X/skill_gate' end
local button=info.Btn_LevelUp
local prop=info.CharShow_ConsumeProp
if info.Btn_LimitedText:IsVisible() or not visible(button) or not visible(prop)
 or text(button.Text_Info)~=(node==5 and '掌握' or '升级') then return 'X/unavailable' end
local list=prop.UniFallView_Item
local materials=selected._view_training_materials
if not visible(list) or list:GetListItems()~=count or not materials then return 'wait' end
--[[ The controller retains detached rows from a previous, more expensive
     node. Only entries bound to the live list belong to this preview. ]]
for i,v in pairs(materials) do
 if v._widget and (type(i)~='number' or i<1 or i>count) then return 'X/extra_material' end
end
local seen={}
for i=1,count do
 local v=materials[i]
 if not v or v._index~=i or not v._widget then return 'wait' end
 local m=v._material_data
 if not m or seen[m.id] or m.id==1 or cost[m.id]~=m.cost_count or not visible(v._widget)
  or list:GetEntryWidgetFromItem(i-1)~=v._widget or m.current_count~=before[m.id]
  or text(v._widget.ItemContent.Txt_Num):gsub(',','')~=before[m.id]..'/'..cost[m.id]
  then return 'X/materials' end
 seen[m.id]=true
end
for id,n in pairs(cost) do
 if (id~=1 and not seen[id]) or before[id]<n or bag:GetItemCount(id)~=before[id] then return 'X/balance' end
end
local price=text(prop.CharShow_MaterialCost.Text_MaterialConsumption):gsub(',','')
if price~='<img id="T_Item_0004"/>'..cost[1] then return 'X/price' end
if op=='preview' then return 'ready' end
"""


def node_script(state, step, op):
    role, node = step.before, step.node
    check(step.kind == "skill" and 1 <= node <= 5 and op in ("choose", "preview", "confirm", "finish"))
    check(len(role.skill_levels) == 5 and step.after.skill_levels[node-1] == role.skill_levels[node-1]+1)
    before = {} if op == "finish" else {k: state.stock[k] for k in step.spend}
    if op == "finish":
        role = step.after
    args = (node, step.skill_id, role.skill_levels[node-1], role.skill_bonus[node-1], role.level,
            role.stage, len(step.spend)-1)
    body = ("local node,sid,level,bonus,lv,stage,count=" + ",".join(map(_int, args))
            + f" local expected_name='{step.skill_name.encode().hex()}' local before,cost="
            + _values(before) + "," + _values(step.spend) + " " + _NODE)
    return body + ("return click(button.Btn_ClickArea)" if op == "confirm" else "return 'X/action'")


class SkillUI(CharacterUI):
    def _query(self, op, cid=0, body="", write=False):
        query = f"local account='{self.reader.uid}' local op='{op}' local wanted={_int(cid)} " + _PAGE + body
        result = self.reader.request(query, write=write)
        if write and not (op == "finish" and result == "wait"):
            check(result == "sent", f"未确认手法操作 {op}，未重发")
        return result

    def location(self, expected=None, node=None):
        deadline = monotonic() + 10
        while monotonic() < deadline:
            raw = self._query("state")
            if raw != "wait":
                page, cid, selected = raw.split(",")
                if (not expected or expected == page) and (node is None or int(selected) == node):
                    return page, int(cid), int(selected)
            sleep(.12)
        raise ValueError(f"角色手法页面未就绪 {expected or ''}")

    def enter(self):
        self.menu.enter()
        self.location()

    def identity(self):
        page, cid, _ = self.location()
        if page == "detail":
            self._query("back", cid, write=True)
            self.location("tree")
            page = "tree"
        if page == "tree":
            self._query("identity", cid, write=True)
            self.location("identity")
        self.wait("if dialog then return 'X/dialog' end return 'identity'", "identity")

    def leave(self, *, to_world=False):
        if to_world or self.menu.origin is not None:
            self.identity()
            super().leave(to_world=to_world)

    def prepare(self, state, step):
        if step.kind != "skill":
            self.identity()
            return super().prepare(state, step)
        cid = step.before.id
        page, active, node = self.location()
        if active != cid or page == "identity":
            self.identity()
            self.select(cid)
            self._query("tree", cid, write=True)
            self.location("tree")
            page = "tree"
        if page != "detail" or node != step.node:
            self._query("choose", cid, node_script(state, step, "choose"), write=True)
            self.location("detail", step.node)
            sleep(.35)
        deadline = monotonic()+6
        while self._query("preview", cid, node_script(state, step, "preview")) != "ready":
            check(monotonic() < deadline, "未确认手法升级预览")
            sleep(.15)

    def action(self, state, step, op, expected=0):
        if step.kind != "skill":
            return super().action(state, step, op, expected)
        check(op == "confirm")
        self._query(op, step.before.id, node_script(state, step, op), write=True)

    def back(self, state, step):
        if step.kind != "skill":
            return super().back(state, step)
        self._query("back", step.before.id, write=True)
        self.location("tree")

    def finish(self, step):
        if step.kind != "skill":
            return super().finish(step)
        sleep(1.5)
        deadline = monotonic()+8
        body = node_script(None, step, "finish")
        while True:
            result = self._query("finish", step.after.id, body, write=True)
            if result == "sent":
                sleep(.7)
                break
            check(monotonic() < deadline, "技能等级已变化，未确认结果窗口")
            sleep(.15)
        self.location("detail", step.node)
