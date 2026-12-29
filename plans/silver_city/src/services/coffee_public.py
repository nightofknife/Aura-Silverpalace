"""Coffee worker over a single PC host. User input never supplies code or widget paths."""
from contextlib import ExitStack, contextmanager
import re

from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import coffee_controls as cc
from .combat.live import _host_pid
from .public_host import PublicHost
from .umg import Panel, UmgClient, _REJECTIONS, _panels, _widget


_FIELDS = {value: op for op, value in cc.FIELDS.items()}
_BUTTONS = {value: op for op, value in cc.BUTTONS.items()}
_READ = frozenset((*cc.FIELDS, "balance", "score", "targets", "panels", "gauge",
                   "check_start_daily", "check_start_peak"))
_WRITE = frozenset((*cc.BUTTONS, "to_daily", "to_peak", "choose_daily", "beans", "extras", "heat",
                    "froth", "pause_peak", "exit_peak", "confirm_peak", "continue_peak", "continue_failed",
                    "claim_daily", "claim_peak"))
_UNDERLAYS = (cc.MAIN, "UMG_CoffeeMake_Achievement_C")


class CoffeeUI(UmgClient):
    """Reuse panel identity, parsing and postconditions, replacing the whole wire protocol."""

    def __init__(self, target):
        super().__init__(target)
        self.host = None
        self.mode = None

    @contextmanager
    def session(self, paid):
        if type(paid) is not bool or self.host is not None:
            raise ValueError("Invalid coffee session")
        self._check()
        with ExitStack() as sessions:
            self._sessions = sessions
            try:
                self._open(_host_pid(), paid)
                yield self
            finally:
                self._issued.clear()
                self.host = self.mode = self._sessions = None

    def _open(self, pid, paid):
        host = self._sessions.enter_context(PublicHost(self._binding[0], pid))
        info = host.info
        if "coffee.act" not in info.get("write_methods", ()) or "coffee.read" not in info.get("read_methods", ()):
            raise TargetRuntimeError("coffee_host_outdated", "请更新到支持咖啡工坊的 AuraHost。")
        if (info.get("write_ready") is not True or info.get("control_ready") is not True
                or info.get("held_actions") != [] or info.get("control_active") is not False):
            raise TargetRuntimeError("coffee_control_busy", "请先结束其他控制任务。")
        self.host, self.mode = host, "paid" if paid else "free"

    def exit_scene(self):
        """Only after a rejected scene read. Keep both PIDs and drop reward permission."""
        self._check()
        pid = self.host.pid
        self._sessions.close()
        self._issued.clear()
        self.host = self.mode = None
        self._open(pid, False)

    def send(self, op, panel=None, **args):
        self._check()
        if self.host is None:
            raise TargetRuntimeError("coffee_closed", "咖啡工坊会话已结束。")
        write = op in _WRITE
        if not write and op not in _READ:
            raise ValueError("Unknown coffee operation")
        if op in ("claim_daily", "claim_peak") and self.mode != "paid":
            raise TargetRuntimeError("coffee_no_reward", "本次运行未启用领奖。")
        if panel is not None:
            if type(panel) is not Panel or panel not in self._issued:
                raise TargetRuntimeError("umg_stale", "请重新确认咖啡工坊界面。")
            match = re.fullmatch(re.escape(panel.kind) + r"_([0-9]+)", panel.name)
            if not match:
                raise TargetRuntimeError("coffee_panel", "无法确认面板编号。")
            args["owner"] = int(match[1])
        if any(type(n) is not int or not 0 <= n <= 2147483647 for n in args.values()):
            raise ValueError("Invalid coffee parameter")
        timeout = 7. if op in ("start_daily", "start_peak") else 4. if op == "heat" else 2.
        reply = self.host.request("coffee.act" if write else "coffee.read",
                                  dict(op=op, mode=self.mode, **args), timeout=timeout)
        self._check()
        value = reply.get("result")
        if reply.get("op") != op or not isinstance(value, str) or not value:
            raise TargetRuntimeError("input_result_unknown" if write else "coffee_read",
                                     "咖啡工坊回执无法确认，已停止。", {"op": op})
        if value in _REJECTIONS:
            raise TargetRuntimeError("umg_" + value[2:], "咖啡工坊控件状态已改变。", {"op": op})
        if value.startswith("X/"):
            raise TargetRuntimeError("coffee_ui", "咖啡工坊界面校验失败，已停止。",
                                     {"op": op, "reason": value})
        return value

    def close_menu(self):
        """Resolve the close button on this exact selector and submit it only once."""
        menu = self.panel(cc.MENU)
        if any("Popup" in p.kind or "Settlement" in p.kind or p.kind in (cc.PAUSE, "UMG_MainUIController_C")
               or (p.kind in _UNDERLAYS and not (p.layer == menu.layer == "CanvasPanel_LayerDefault"
                                                  and p.z == menu.z and p.rank < menu.rank))
               or p.name == "Image_DisableInput" or p.layer in ("CanvasPanel_LayerHigh", "CanvasPanel_LayerLoading")
               for p in self._issued):
            raise TargetRuntimeError("coffee_close", "选关页被遮挡，未关闭咖啡工坊。")
        pages = self.host.read("ui.panels")[1][0]
        matches = [p for p in pages["panels"] if p["kind"] == cc.MENU and p["name"] == menu.name]
        if pages.get("complete") is not True or len(matches) != 1:
            raise TargetRuntimeError("coffee_close", "咖啡工坊选关页已改变，未关闭。")
        owner = matches[0]["oid"]
        paths = [cc.TITLE.split("."), ["UMG_Common_Top", "WBP_Common_Btn_CloseGroup", "Btn_ClickArea"]]
        items = [dict(method="ui.widget", args=dict(panel_oid=owner, path=path)) for path in paths]
        sample, (title, button) = self.host.request("data.batch", dict(items=items), timeout=1)
        if not (0 <= sample["sample_age_ms"] <= 150 and title.get("text") == "咖啡工坊"
                and button.get("button") is True and button.get("name") == "Btn_ClickArea"
                and all(w.get("panel_oid") == owner and w.get("visible") is True and w.get("enabled") is True
                        and w.get("geometry_ready") is True for w in (title, button))):
            raise TargetRuntimeError("coffee_close", "未确认咖啡工坊标题和关闭按钮。")
        self._activate(owner, button)
        return menu

    def _activate(self, owner, button):
        self._check()
        receipt = self.host.request("ui.activate", dict(widget_oid=button["oid"]), timeout=1.8)
        if not (receipt.get("executed") is True and receipt.get("delivered") is True
                and receipt.get("widget_oid") == button["oid"] and receipt.get("page_oid") == owner):
            raise TargetRuntimeError("input_result_unknown", "关闭咖啡工坊的回执不完整，未重复点击。")

    def confirm_exit(self, menu, dialog):
        """Only the selector's leave-café prompt. Never end an active round."""
        self._check()
        if (menu not in self._issued or dialog not in self._issued or dialog.kind != cc.DECISION
                or menu.kind != cc.MENU or dialog.layer != "CanvasPanel_LayerDialogue" or dialog.z <= menu.z):
            raise TargetRuntimeError("coffee_return", "无法确认咖啡工坊退场提示。")
        sample, (pages,) = self.host.read("ui.panels")
        selectors = [p for p in pages["panels"] if p["kind"] == cc.MENU]
        prompts = [p for p in pages["panels"] if "Popup" in p["kind"]]
        if (pages.get("complete") is not True or not 0 <= sample["sample_age_ms"] <= 150
                or len(selectors) != 1 or selectors[0]["name"] != menu.name
                or len(prompts) != 1 or prompts[0]["name"] != dialog.name or prompts[0]["kind"] != cc.DECISION
                or any("Settlement" in p["kind"] or p["kind"] == cc.PAUSE or p["name"] == "Image_DisableInput"
                       for p in pages["panels"])):
            raise TargetRuntimeError("coffee_return", "选关页或退场提示发生变化。")
        owner = prompts[0]["oid"]
        primary = "UMG_Popup_Bottom_Button.Btn_1"
        paths = [cc.TITLE, "UMG_Popup_Top_Decision.TextBlock_Title", "TextBlock_Content",
                 "UMG_Popup_Bottom_Button.Btn_2.Text_Info", primary+".Text_Info", primary+".Btn_ClickArea"]
        owners = [selectors[0]["oid"]] + [owner]*5
        items = [dict(method="ui.widget", args=dict(panel_oid=oid, path=path.split(".")))
                 for oid, path in zip(owners, paths)]
        sample, rows = self.host.request("data.batch", dict(items=items), timeout=1)
        button = rows[-1]
        if (not 0 <= sample["sample_age_ms"] <= 150 or len(rows) != len(paths)
                or any(w.get("panel_oid") != oid or w.get("visible") is not True or w.get("enabled") is not True
                       or w.get("geometry_ready") is not True for w, oid in zip(rows, owners))
                or [r.get("text") for r in rows[:-1]] != ["咖啡工坊", "结束经营", "是否退出咖啡工坊？", "返回", "退出"]
                or button.get("button") is not True or button.get("name") != "Btn_ClickArea" or not button.get("oid")):
            raise TargetRuntimeError("coffee_return", "当前提示并非退出咖啡工坊。")
        self._activate(owner, button)

    def _request(self, panel=None, paths=(), *, label=None, click=False, prefix=None):
        if prefix is not None:
            raise ValueError("Coffee only supports named operations")
        if label is not None:
            if len(paths) != 1:
                raise ValueError("Expected one coffee button")
            op = _BUTTONS.get((panel.kind, paths[0], label))
            if not op or not click and "check_" + op not in _READ:
                raise ValueError("Unsupported coffee button")
            value = self.send(op if click else "check_" + op, panel)
            if click and op in ("start_daily", "start_peak") and value == "loading":
                # The click was dispatched once. Workshop waits for the menu
                # to depart and one active step before sending any more input.
                return
            if value != ("dispatched" if click else "ready"):
                raise TargetRuntimeError("input_result_unknown" if click else "coffee_button",
                                         "未确认咖啡工坊按钮状态，已停止。")
            return
        if click:
            raise ValueError("Missing coffee button label")
        op = "panels" if panel is None else _FIELDS.get((panel.kind, paths))
        if not op:
            raise ValueError("Unknown coffee widget group")
        tag, *rows = self.send(op, panel).split("|")
        try:
            if tag == "panels" and panel is None:
                return _panels(rows)
            if tag == "widgets" and panel is not None and len(rows) == len(paths):
                return tuple(map(_widget, rows))
        except ValueError as exc:
            raise TargetRuntimeError("coffee_read", "咖啡工坊界面数据异常。") from exc
        raise TargetRuntimeError("coffee_read", "无法确认咖啡工坊界面。")
