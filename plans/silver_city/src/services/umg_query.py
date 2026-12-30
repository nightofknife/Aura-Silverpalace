"""Bounded, single-frame UMG queries sent through the existing game-thread bridge."""
import re

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")


def identifier(name):
    if type(name) is not str or not _NAME.fullmatch(name):
        raise ValueError("Invalid UMG identifier.")
    return name


def path_literal(value, allow_index):
    if type(value) is not str or len(value) > 256 or value.count(".") > 7:
        raise ValueError("Expected a bounded, dotted UMG path.")

    def part(key):
        if allow_index and re.fullmatch(r"0|[1-9][0-9]{0,2}", key):
            return key
        return "'" + identifier(key) + "'"

    return "{" + ",".join(map(part, value.split("."))) + "}"


def command(panel=None, paths=(), *, label=None, click=False, prefix=None):
    if type(click) is not bool or type(paths) is not tuple or len(paths) > 12:
        raise ValueError("Invalid UMG request.")
    if panel is None:
        if paths or label is not None or click or prefix is not None:
            raise ValueError("UMG panel required.")
        return _line(_ROOT + _LIST)
    if prefix is not None and (paths or label is not None or click):
        raise ValueError("Discovery only accepts a name prefix.")
    if (not paths and prefix is None) or (click and label is None):
        raise ValueError("Missing UMG query or button label.")
    args = "local layer,kind,instance=" + ",".join(
        "'" + identifier(key) + "'" for key in (panel.layer, panel.kind, panel.name))
    args += " local paths={" + ",".join(path_literal(p, label is None) for p in paths) + "} "
    script = args + _ROOT + _RESOLVE
    if prefix is not None:
        return _line(script + " local prefix='" + identifier(prefix) + "' " + _DISCOVER)
    if label is None:
        return _line(script + _READ)
    if len(paths) != 1 or type(label) is not str or not label.strip() or len(label.encode()) > 128:
        raise ValueError("Expected one button and a nonempty exact label.")
    script += " local expected='" + label.encode().hex() + "' local verifiedClearHit=false " + _BUTTON
    return _line(script + (" button.OnClicked:Broadcast() return 'dispatched'" if click else " return 'ready'"))


def _line(script):
    return ("E 750 " + " ".join(script.splitlines()) + "\n").encode("ascii")


# Only inspect panels actually attached to the main UI. Cached UUserWidgets may
# still report IsVisible() after removal, and IsInViewport() excludes nested UI.
_ROOT = """
local m=_SP.UIManager:GetMainWidget()
if not m or m:GetName()~='SPGameMainWidget' or not m:IsVisible() then return 'X/root' end
local root=m.WidgetTree.RootWidget
if not root or not root:IsVisible() then return 'X/root' end
local panels={}
local function add(l,p)
 if #panels>=48 then return false end
 panels[#panels+1]={widget=p,layer=l:GetName(),kind=p:GetClass():GetName(),name=p:GetName(),
   z=l.Slot:GetZOrder(),rank=p==l and 0 or p.Slot:GetZOrder()}
 return true
end
for i=0,root:GetChildrenCount()-1 do
 local l=root:GetChildAt(i)
 if l and l:IsVisible() then
  if l:GetName():match('^CanvasPanel_Layer') then
   for j=0,l:GetChildrenCount()-1 do
    local p=l:GetChildAt(j)
    if p and p:IsVisible() and not add(l,p) then return 'X/overflow' end
   end
  elseif not add(l,l) then return 'X/overflow' end
 end
end
local function finish(rows)
 local s=table.concat(rows,'|')
 if #s>5600 then return 'X/overflow' end
 return s
end
"""

_LIST = """
local rows={'panels'}
for _,p in ipairs(panels) do
 rows[#rows+1]=table.concat({p.layer,p.kind,p.name,p.z,p.rank},',')
end
return finish(rows)
"""

_RESOLVE = """
local selected
for _,p in ipairs(panels) do
 if p.layer==layer and p.kind==kind and p.name==instance then
  if selected then return 'X/ambiguous' end
  selected=p
 end
end
if not selected then return 'X/stale' end
"""

_WIDGET_HELPERS = """
local function find(x,path)
 for _,key in ipairs(path) do
  if not x then return nil end
  if type(key)=='number' then
   if not x.GetChildrenCount or key>=x:GetChildrenCount() then return nil end
   x=x:GetChildAt(key)
  else
   if not x.GetWidgetFromName then return nil end
   x=x:GetWidgetFromName(key)
  end
 end
 return x
end
local function state(x,owner,hit,transparentHit)
 local enabled=true
 local inside=false
 for i=1,64 do
  if not x or not x:IsVisible() then return false,false end
  if x:GetRenderOpacity()<=0 and not (i==1 and hit and transparentHit) then return false,false end
  if hit and (x:GetVisibility()==3 or (i==1 and x:GetVisibility()~=0)) then return false,false end
  if not x:GetIsEnabled() then enabled=false end
  if x==owner then inside=true end
  if x==m then return inside,enabled end
  local a=x:GetParent()
  if a and a:GetClass():GetName()=='WidgetSwitcher' and a:GetActiveWidget()~=x then return false,false end
  if not a then
   local tree=x:GetOuter()
   if not tree or tree:GetClass():GetName()~='WidgetTree' or tree.RootWidget~=x then return false,false end
   a=tree:GetOuter()
  end
  x=a
 end
 return false,false
end
local world=_SP.GetWorld()
local slate=UE.USlateBlueprintLibrary
local function rect(x)
 local g=x:GetCachedGeometry()
 local size=slate.GetLocalSize(g)
 local a=slate.LocalToViewport(world,g,UE.FVector2D(0,0))
 local b=slate.LocalToViewport(world,g,size)
 return a.X,a.Y,b.X-a.X,b.Y-a.Y
end
local function hex(s)
 return (s:gsub('.',function(c)return string.format('%02x',string.byte(c))end))
end
"""

_RESOLVE += _WIDGET_HELPERS


_WALK_VISIBLE = """
local seen,count={},0
local function visit(x,depth)
 if not x or seen[x] or not x:IsVisible() then return true end
 count=count+1
 if count>1000 or depth>64 then return false end
 seen[x]=true
 if not inspect(x) then return false end
 if x.WidgetTree and not visit(x.WidgetTree.RootWidget,depth+1) then return false end
 if x.GetChildrenCount then
  for i=0,x:GetChildrenCount()-1 do
   if not visit(x:GetChildAt(i),depth+1) then return false end
  end
 end
 return true
end
"""

MONTH_CARD = "UMG_MonthCard_ClaimPopup_MallUI_C"
MONTH_CARD_LAYER = "CanvasPanel_LayerHigh"


def month_card_prompt(instance):
    """The reveal and dismiss prompts share one button. Read only the visible prompt."""
    args = f"local layer,kind,instance='{MONTH_CARD_LAYER}','{MONTH_CARD}','{identifier(instance)}' "
    labels = f"local claim,close='{'点击领取'.encode().hex()}','{'点击空白区域关闭'.encode().hex()}' "
    return _line(args + _ROOT + _RESOLVE + labels + _MONTH_CARD_PROMPT)


_MONTH_CARD_PROMPT = """
local phase
local function inspect(x)
 if x.GetText and state(x,selected.widget,false) then
  local label=hex((tostring(x:GetText()):gsub('<[^>]*>',''):gsub('%s','')))
  if label==claim or label==close then
   if phase then return false end
   phase=label==claim and 'claim' or 'close'
  end
 end
 return true
end
""" + _WALK_VISIBLE + """
if not visit(selected.widget,0) then return 'X/ambiguous' end
return phase or 'waiting'
"""

# UMG named slots can cross widget trees. Reconstruct a path using the
# owning tree, and only return candidates which resolve to the same object.
_DISCOVER = """
local rows={'paths'}
local function pathOf(x,depth)
 if x==selected.widget then return '' end
 if depth>=8 then return nil end
 local tree=x:GetOuter()
 if tree and tree:GetClass():GetName()=='WidgetTree' then
  local owner=tree:GetOuter()
  local key=x:GetName()
  if owner and owner.GetWidgetFromName and owner:GetWidgetFromName(key)==x then
   local s=pathOf(owner,depth+1)
   if s then return s=='' and key or s..'.'..key end
  end
 end
 local parent=x:GetParent()
 if parent then
  local s=pathOf(parent,depth+1)
  if s and s~='' then
   local index=parent:GetChildIndex(x)
   if index>=0 and index<1000 then return s..'.'..index end
  end
 end
end
local function inspect(x)
 if x:GetName():sub(1,#prefix)==prefix and x~=selected.widget then
  local path=pathOf(x,0)
  if path and #path<=256 and state(x,selected.widget,false) then
   local parts={}
   for key in path:gmatch('[^.]+') do parts[#parts+1]=tonumber(key) or key end
   if find(selected.widget,parts)==x then
    rows[#rows+1]=path..','..x:GetClass():GetName()
    if #rows>65 then return false end
   end
  end
 end
 return true
end
""" + _WALK_VISIBLE + """
if not visit(selected.widget,0) then return 'X/overflow' end
return finish(rows)
"""

_READ = """
local rows={'widgets'}
for _,path in ipairs(paths) do
 local x=find(selected.widget,path)
 if not x then rows[#rows+1]='-'
 else
  local visible,enabled=state(x,selected.widget,false)
  local left,top,w,h=0,0,0,0
  local text='-'
  if visible then
   left,top,w,h=rect(x)
   if x.GetText then
    local s=tostring(x:GetText())
    if #s>512 then return 'X/overflow' end
    text=hex(s)
   end
  end
  rows[#rows+1]=string.format('%s,%d,%d,%.2f,%.2f,%.2f,%.2f,%s',
   x:GetClass():GetName(),visible and 1 or 0,enabled and 1 or 0,left,top,w,h,text)
 end
end
return finish(rows)
"""

_BUTTON_LABEL = """
local wrap=find(selected.widget,paths[1])
if not wrap then return 'X/missing' end
local button=wrap:GetWidgetFromName('Btn_ClickArea')
local text=wrap:GetWidgetFromName('Text_Info')
if not button or not text or not button:IsA(UE.UButton:StaticClass()) then return 'X/not_button' end
local peak=kind=='UMG_IntelligenceCenter_LevelSelect_C' and #paths[1]==2
 and paths[1][1]=='EndlessMode' and paths[1][2]=='Btn_Challenge'
 and wrap:GetClass():GetName()=='UMG_Common_Btn_Primary_Light_C'
local visible,enabled=state(button,wrap,true,peak or verifiedClearHit)
if not visible or not enabled or not state(text,wrap,false) or not state(wrap,selected.widget,false)
 then return 'X/disabled' end
if hex(tostring(text:GetText()))~=expected then return 'X/label' end
"""

_BUTTON_BOUNDS_AND_LAYERS = """
local x,y,w,h=rect(button)
local v=UE.UWidgetLayoutLibrary.GetViewportSize(world)
if not (w>0 and h>0 and x>=0 and y>=0 and x+w<=v.X and y+h<=v.Y) then return 'X/bounds' end
if _SP.UIManager.bErrorPanelShow then return 'X/blocked' end
for _,p in ipairs(panels) do
 if p~=selected and (p.z>selected.z or (p.z==selected.z and p.rank>=selected.rank)) then
  if p.kind=='UMG_Common_ToastArea_C' and p.layer=='CanvasPanel_LayerDialogue' then
   for _,k in ipairs({'NamedSlot_Toast','NamedSlot_GuideToast'}) do
    local slot=p.widget:GetWidgetFromName(k)
    if not slot then return 'X/blocked' end
    local _,_,sw,sh=rect(slot)
    if sw>0 and sh>0 and slot:IsVisible() then return 'X/blocked' end
   end
  elseif p.kind~='UMG_Common_BottomPlayerInfo_C' or p.layer~='CanvasPanel_LayerSpecialTop' then
   return 'X/blocked'
  end
 end
end
"""

_BUTTON = _BUTTON_LABEL + _BUTTON_BOUNDS_AND_LAYERS

# Some screens keep this high layer mounted permanently. Only the known
# empty tree is transparent. Ordinary button requests retain the strict rule.
_OBTAIN_EXIT = """
local function obtainExit(w)
 if not w or w:GetClass():GetName()~='UMG_Common_ObtainItemsUI_C' or not w:IsVisible() then return end
 local frame=w:GetWidgetFromName('UMG_Common_ObtainItemsUI_Frame')
 if not frame or not frame:IsVisible() then return end
 return frame:GetWidgetFromName('Btn_Exit')
end
"""

_EMPTY_POPUP = """
local function emptyPopup(p)
 if p.layer~='CanvasPanel_LayerHigh' then return false end
 local r=p.widget.WidgetTree.RootWidget
 if not r or r:GetName()~='SB_Root' or r:GetChildrenCount()~=1 then return false end
 local ov=r:GetChildAt(0)
 return ov and ov:GetName()=='Overlay' and ov:GetChildrenCount()==0
end
"""
_BOUNDS_ALLOW_EMPTY_POPUP = _BUTTON_BOUNDS_AND_LAYERS.replace(
    "elseif p.kind~='UMG_Common_BottomPlayerInfo_C'", """
  elseif p.kind=='UMG_BottomPopupPanel_C' then
   if not emptyPopup(p) then return 'X/popup' end
  elseif p.kind~='UMG_Common_BottomPlayerInfo_C'""")
