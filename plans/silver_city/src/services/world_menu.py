"""PC world HUD shortcuts. All reads and clicks use the bound game bridge."""
from dataclasses import dataclass
import re
from time import monotonic, sleep

from . import dungeon_query, pin_unlock_query, umg_query
from .growth.reader import ReadUnavailable


@dataclass(frozen=True)
class Shortcut:
    action: str
    jump: int
    icon: str
    key: str
    panel: str


CHARACTER = Shortcut("CharacterGallery", 11201, "icon_hud_lukou_juese", "C", "UMG_CharacterShow_Main_C")


class ShortcutUnavailable(ValueError):
    """The HUD never became ready. No destination event was sent."""


# This is only a transition probe. Authorization to click is checked separately
# against the full page and the original account on the same frame as the event.
_LOCATION = umg_query._ROOT + """
local hud,target,main_menu
for _,p in ipairs(panels) do
 if p.name=='Image_DisableInput' or p.layer=='CanvasPanel_LayerLoading' then return 'wait' end
 if p.kind==destination then target=true end
 if p.kind=='UMG_MainMenu_V2_C' then main_menu=true end
 if p.kind=='UMG_MainUIController_C' then hud=true end
end
if include_main and main_menu and not hud and not target then return 'main_menu' end
if hud and not target and not main_menu then return 'world' end
if target and not hud then return 'destination' end
return 'wait'
"""

_HUD = dungeon_query._WORLD + """
if p then return 'X/guide' end
""" + pin_unlock_query._PLAYER + """
local hud=page.hud.widget
local holder=hud:GetWidgetFromName('A6_NavBar')
if not visible(holder) or holder:GetChildrenCount()~=1 then return 'wait' end
local nav=holder:GetChildAt(0)
if nav:GetClass():GetName()~='UMG_ActivityButtonList_2K_C' then return 'X/navbar' end
local o=controller(modules.CommonUISubModule,nav)
if not o then return 'wait' end
local list=nav.UniFallView_Expand
if not list or not nav.Btn_Toggle then return 'X/navbar' end
local expanded=list:IsVisible()
local function click(b)
 if not visible(b) or b:GetVisibility()~=0 or b:GetClass():GetName()~='Button' then return 'X/button' end
 b.OnClicked:Broadcast()
 return 'sent'
end
if op=='status' then return expanded and 'expanded' or 'collapsed' end
if op=='inspect' and not expanded then return 'collapsed' end
if op=='expand' or op=='collapse' then
 if expanded==(op=='expand') then return 'unchanged' end
 if not visible(nav.Btn_Toggle) then return 'X/toggle' end
 return click(nav.Btn_Toggle:GetWidgetFromName('Button'))
end
if op=='expand_open' and not expanded then
 if not visible(nav.Btn_Toggle) then return 'X/toggle' end
 local result=click(nav.Btn_Toggle:GetWidgetFromName('Button'))
 if result~='sent' then return result end
end
if not visible(list) then return 'wait' end
local entries=o.FoldEnableButtons
if not entries or #entries==0 or list:GetListItems()~=#entries then return 'wait' end
local index
for i,entry in ipairs(entries) do
 if entry.JumpID==jump then
  if index or entry.IconName~=icon or entry.OperationText~='<RickTextImage_Input Key="'..action..'"/>'
   then return 'X/shortcut' end
  index=i
 end
end
if not index then return 'X/unavailable' end
local input=modules.InputSystem
local bindings=input.SubSystems.InputSystem.ActionNameToLogicKeyByInputStateMap[input:GetCurrentInputState()]
local code=UE.ELogicKey['LK_Key_'..key]
if not bindings or not code or bindings[action]~=code then return 'X/binding' end
local row=list:GetEntryWidgetFromItem(index-1)
if not visible(row) then return 'wait' end
if row:GetClass():GetName()~='UMG_Activity_Button_2K_C' then return 'X/prompt' end
local label=row.UMG_InputPrompt and row.UMG_InputPrompt.Txt_Key
if not label or tostring(label:GetText())~='<img id="'..key..'"/>' then
 if op=='inspect' or op=='expand_open' then return 'prompt_pending' end
 return 'X/prompt'
end
if (op=='inspect' or op=='expand_open') and (not visible(row.Button) or row.Button:GetVisibility()~=0)
 then return 'wait' end
if op=='inspect' then return 'ready' end
if op=='open' or op=='expand_open' then return click(row.Button) end
return 'X/operation'
"""


class WorldMenu:
    """Open one known destination and restore the HUD after its own close event."""

    def __init__(self, reader, shortcut):
        if not reader.uid.isdecimal() or not all(re.fullmatch("[A-Za-z0-9_]+", value) for value in
                                                (shortcut.action, shortcut.icon, shortcut.key, shortcut.panel)):
            raise ValueError("大世界入口参数无效")
        if type(shortcut.jump) is not int or shortcut.jump <= 0:
            raise ValueError("入口编号无效")
        self.reader = reader
        self.prefix = (f"if tostring(_SP.NetWork:GetPlayerUID())~='{reader.uid}' then return 'X/account' end "
                       f"local destination='{shortcut.panel}' local action='{shortcut.action}' "
                       f"local jump={shortcut.jump} local icon='{shortcut.icon}' local key='{shortcut.key}' ")
        self.origin = None

    def _probe(self, query):
        try:
            return self.reader.request(self.prefix + query)
        except ReadUnavailable:
            # A missing read can settle. Never catch a write or identity error.
            return "wait"

    def _wait(self, query, expected, timeout=10, *, before_open=False):
        deadline = monotonic() + timeout
        while True:
            status = self._probe(query)
            if status in expected:
                return status
            if status == "combat":
                raise ValueError("战斗中无法使用大世界入口")
            if monotonic() >= deadline:
                if before_open and status == "wait":
                    raise ShortcutUnavailable("大世界菜单尚未就绪，未点击目标")
                raise ValueError(f"未确认大世界或目标界面，已停止操作（{status}）")
            sleep(.15)

    def _send(self, op):
        deadline = monotonic() + 8
        backoff = iter((.35, 1., 2.))
        while True:
            result = self.reader.request(self.prefix + f"local op='{op}' " + _HUD, write=True,
                                         transition="menu" if op in ("open", "expand_open") else None)
            if op != "expand_open" or result not in ("wait", "prompt_pending"):
                break
            # Neither result can follow a destination click. An unfocused
            # HUD can refold even while the virtualized row is populating.
            delay = next(backoff, None)
            retry_at = monotonic() + delay if delay is not None else deadline
            while True:
                sleep(.12)
                state = self._probe("local op='inspect' " + _HUD)
                now = monotonic()
                if state == "combat":
                    raise ValueError("战斗中无法使用大世界入口")
                if state not in ("ready", "collapsed", "wait", "prompt_pending"):
                    raise ValueError(f"无法确认大世界快捷入口（{state}）")
                if now >= deadline or (state == "collapsed" and delay is None):
                    raise ShortcutUnavailable(f"大世界快捷入口尚未就绪，未点击目标（{state}）")
                if state == "ready" and delay is None:
                    # Last expansion succeeded. Only the fully checked row
                    # may be clicked now. 'open' cannot toggle the HUD.
                    return self._send("open")
                if state == "ready" or (state == "collapsed" and now >= retry_at):
                    break
        if result != "sent" and not (op in ("expand", "collapse") and result == "unchanged"):
            raise ValueError(f"大世界入口发生变化，未重试（{result}）")
        sleep(.4)

    def _status(self, *, before_open=False):
        return self._wait("local op='status' " + _HUD, ("expanded", "collapsed"), before_open=before_open)

    def location(self, *, include_main=False):
        if include_main:
            return self._wait("local include_main=true " + _LOCATION, ("world", "destination", "main_menu"))
        return self._wait("local include_main=false " + _LOCATION, ("world", "destination"))

    def enter(self):
        if self.location() == "destination":
            return
        self.origin = self._status(before_open=True)
        # Even an initially open HUD can fold before the next game frame.
        self._send("expand_open")
        self._wait(_LOCATION, ("destination",))

    def returned(self):
        self._wait(_LOCATION, ("world",))
        if self._status() != self.origin:
            self._send("expand" if self.origin == "expanded" else "collapse")
            self._wait("local op='status' " + _HUD, (self.origin,))
