"""Closed training commands. The game host checks the active panel immediately before each action."""
from contextlib import contextmanager
from dataclasses import dataclass
from time import monotonic, sleep

from ....aura_base.src.platform.contracts import TargetRuntimeError
from .combat.live import _host_pid
from .public_host import PublicHost


@dataclass(frozen=True)
class Command:
    op: str
    args: dict


def cmd(op, **args):
    return Command(op, {k: v for k, v in args.items() if v is not None})


def stage_args(group, level):
    if type(level) is not int or level // 10 != group or not 1 <= level % 10 <= 6:
        raise ValueError("Mismatched training level")
    return dict(group=group, tier=level%10)


class TrainingUI:
    INSPECT = cmd("inspect")
    LANDING = cmd("world")

    def __init__(self, host, mode):
        self.host, self.mode = host, mode
        if mode not in ("navigate", "practice", "paid"):
            raise ValueError("Invalid training mode")
        if "training.act" not in host.info.get("write_methods", ()):
            raise TargetRuntimeError("training_host_outdated", "当前宿主缺少公开历练接口。")

    def request(self, command, write=False):
        if self.mode != "paid" and command.op in ("offer", "offer_check", "claim", "multiplier", "victory", "exit"):
            raise TargetRuntimeError("training_mode", "当前会话不允许领取奖励。")
        method = "training.act" if write else "training.read"
        result = self.host.request(method, dict(op=command.op, mode=self.mode, **command.args), timeout=2.)
        if result.get("op") != command.op or not isinstance(result.get("result"), str):
            raise TargetRuntimeError("input_result_unknown" if write else "dungeon_read",
                                     "历练操作回执不匹配。", dict(op=command.op))
        return result["result"]

    def open_book(self, owner):
        return cmd("open", owner=owner)

    def catalog(self, owner):
        return cmd("catalog", owner=owner)

    def card(self, owner, sheet, entry, step):
        return cmd(step, owner=owner, sheet=sheet, group=entry.group_id)

    def destination(self, entry, *, submit=None):
        return cmd("submit" if submit else "destination", group=entry.group_id, stamp=submit)

    def preflight(self, group):
        return cmd(self.mode+"_preflight", group=group)

    def entrance(self, group, instance, *, after_exit=False):
        return cmd(self.mode+("_again" if after_exit else "_entrance"), group=group, instance=instance)

    def levels(self, group, *, difficulty, owner=None, action=None, level=None, copies=1):
        if level is not None and level != group*10+difficulty:
            raise ValueError("Wrong training tier")
        op = self.mode+"_"+(action or ("tier" if owner is not None else "levels"))
        return cmd(op, group=group, tier=difficulty, owner=owner,
                   copies=copies if action == "enter" and self.mode == "paid" else None)

    def active(self, level):
        return cmd("active", **stage_args(level//10, level))

    def guide_tip(self, level, *, confirm=None):
        return cmd("confirm" if confirm else "guide", **stage_args(level//10, level), tip=confirm)

    def pending(self, group, level):
        return cmd("pending", **stage_args(group, level))

    def reward_prompt(self, group, level, expiry, instance):
        return cmd("reward_prompt", **stage_args(group, level), expiry=expiry, instance=instance)

    def reward(self, group, level, expiry, copies, *, owner=None, action=None, before=None):
        op = {None:"offer_check" if owner else "offer", "select":"multiplier", "claim":"claim"}[action]
        return cmd(op, **stage_args(group, level), expiry=expiry, copies=copies, owner=owner, before=before)

    def receipt(self, group, level, expiry):
        return cmd("receipt", **stage_args(group, level), expiry=expiry)

    def victory(self, group, level, *, exit_owner=None):
        return cmd("exit" if exit_owner else "victory", **stage_args(group, level), owner=exit_owner)

    def decline(self, group, level, expiry, *, owner=None):
        return cmd("decline" if owner else "decline_offer", **stage_args(group, level), expiry=expiry, owner=owner)

    def confirm_decline(self, group, level, expiry, check):
        """Click only the confirmation of the just-declined offer, never the underlying reward."""
        if self.mode != "practice":
            raise TargetRuntimeError("training_mode", "当前会话禁止放弃奖励。")
        deadline = monotonic()+6
        candidate = None
        refreshed = False
        while monotonic() < deadline:
            check()
            pages = self.host.read("ui.panels")[1][0]
            panels = pages.get("panels", [])
            popups = [p for p in panels if p.get("layer") == "CanvasPanel_LayerDialogue"
                      and p.get("kind") != "UMG_Common_ToastArea_C"]
            if (pages.get("complete") is not True or len(popups) != 1
                    or popups[0].get("kind") != "UMG_Popup_Decision_C"
                    or not any(p.get("kind") == "UMG_Dungeon_Popup_New_C" for p in panels)):
                sleep(.08)
                continue
            oid = popups[0]["oid"]
            # The game can replace the provisional dialog during its opening animation.
            # Only resolve controls on the same mounted instance after it settles.
            if oid != candidate:
                candidate = oid
                sleep(.5)
                continue
            primary = ["UMG_Popup_Bottom_Button", "Btn_1"]
            paths = [["TextBlock_Content"], primary+["Text_Info"], primary+["Btn_ClickArea"]]
            items = [dict(method="ui.widget", args=dict(panel_oid=oid, path=p)) for p in paths]
            sample, rows = self.host.request("data.batch", {"items":items}, timeout=1)
            if (sample["sample_age_ms"] > 150 or any(r.get("panel_oid") != oid or not r.get("visible")
                    or not r.get("enabled") or not r.get("geometry_ready") for r in rows)):
                sleep(.08)
                continue
            body, label, button = rows
            if (body.get("text") != "将放弃奖励并退出当前历练，是否确认？" or label.get("text") != "确认"
                    or button.get("button") is not True or button.get("name") != "Btn_ClickArea"
                    or self.request(self.receipt(group, level, expiry)) != "wait"):
                raise TargetRuntimeError("daily_decline", "当前提示并非本次历练的放弃奖励确认。")
            check()
            try:
                receipt = self.host.request("ui.activate", {"widget_oid":button["oid"]}, timeout=1.8)
            except TargetRuntimeError as exc:
                # STALE is a pre-dispatch rejection by HostUi. Resolve the panel
                # once more, including the exact offer, message and button text.
                # An ambiguous delivery must never trigger another activation.
                if (refreshed or exc.code != "public_host_rejected"
                        or exc.detail.get("operation") != "ui.activate" or exc.detail.get("reason") != "STALE"):
                    raise
                refreshed = True
                candidate = None
                continue
            if (receipt.get("widget_oid") != button["oid"] or receipt.get("page_oid") != oid
                    or receipt.get("executed") is not True or receipt.get("delivered") is not True):
                raise TargetRuntimeError("input_result_unknown", "未确认放弃奖励操作，停止且不重试。")
            return body["text"]
        raise TargetRuntimeError("daily_decline", "未看到放弃奖励的二次确认。")


@contextmanager
def open_training(session, mode, host_pid=None):
    """Pin one owner through travel, the entire encounter and the reward decision."""
    session.ensure_ready()
    with session.target.operation():
        with PublicHost(session.target.binding.pid, _host_pid() if host_pid is None else host_pid) as host:
            yield TrainingUI(host, mode)
