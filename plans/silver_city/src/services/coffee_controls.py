"""Named operations and receipt checks for the coffee public API."""
from dataclasses import dataclass

from ....aura_base.src.platform.contracts import TargetRuntimeError

MENU = "UMG_IntelligenceCenter_LevelSelect_C"
MAIN = "UMG_CoffeeMake_Main_C"
BEANS = "UMG_CoffeeMake_Round_Select_1_C"
EXTRAS = "UMG_CoffeeMake_Round_Select_2_C"
HEAT = "UMG_CoffeeMake_QTE_1_New_C"
FROTH = "UMG_CoffeeMake_QTE_3_New_C"
RESULT = "UMG_IntelCenter_CompleteSettlement_V2_C"
FAILED = "UMG_IntelCenter_InterruptSettlement_V2_C"


@dataclass(frozen=True)
class PeakGoal:
    metric: str = "单量"
    value: int = 100

    def __post_init__(self):
        if self.metric not in ("单量", "分数") or type(self.value) is not int or not 1 <= self.value <= 2147483647:
            raise TargetRuntimeError("coffee_limit", "峰值营业需要正整数目标和有效的目标类型。")

    def reached(self, report):
        return report["score" if self.metric == "分数" else "matched"] >= self.value

    def params(self):
        return dict(metric=1 if self.metric == "分数" else 0, goal=self.value)


PAUSE = "UMG_ConfirmAndPauseUI_Main_C"
DECISION = "UMG_Popup_Decision_C"


def select(ui, view, expected=0, goal=PeakGoal(), *, previous=0):
    if view.kind not in (BEANS, EXTRAS) or type(expected) is not int or expected < 0:
        raise ValueError("Invalid coffee selection")
    if type(previous) is not int or previous < 0 or (previous and view.kind != BEANS):
        raise ValueError("Invalid previous order")
    if (view.kind == BEANS and expected) or (view.kind == EXTRAS and not expected):
        raise ValueError("Invalid order for this step")
    if view.kind == BEANS:
        value = ui.send("beans", view, previous=previous, **goal.params())
    else:
        value = ui.send("extras", view, expected=expected)
    if value == "limit":
        return "limit"
    if value == "wait":
        return None
    ticket, order, bean, cup, extras = value.split("/")
    return (int(ticket), int(order), int(bean), int(cup), tuple(map(int, extras.split(","))) if extras else ())


def leave_peak(ui, view, goal):
    op = {PAUSE: "exit_peak", DECISION: "confirm_peak"}[view.kind]
    return ui.send(op, view, **goal.params())


def continue_peak(ui, view, score, matched):
    op = {RESULT: "continue_peak", FAILED: "continue_failed"}[view.kind]
    return ui.send(op, view, score=score, matched=matched)


def choose_daily(ui, view, stage):
    if view.kind != MENU or type(stage) is not int or not 1 <= stage <= 7:
        raise TargetRuntimeError("coffee_stage", "请选择第 1 至 7 关。")
    return ui.send("choose_daily", view, stage=stage)


def claim_reward(ui, view, report, price, before):
    if view.kind != RESULT or not report["passed"]:
        raise TargetRuntimeError("coffee_no_reward", "营业未完成，不能领取。")
    mode = {"peak": 2, "daily": 1}[report["mode"]]
    if (type(price) is not int or price < 1 or price > (100 if mode == 2 else 20)
            or (mode == 2 and price % 2) or type(before) is not int or before < price):
        raise TargetRuntimeError("coffee_cost", "领取消耗超出范围或空闲行程不足，未领取。")
    return ui.send("claim_daily" if mode == 1 else "claim_peak", view, stage_id=report["stage_id"],
                   score=report["score"], matched=report["matched"], price=price, before=before)


# The client maps paths to fixed operation names. No paths go over the wire.
TITLE = "UMG_Common_Top.WBP_Common_Title.Txt_System"
DAILY = "BusinessModel.Btn_Level"
PEAK = "EndlessMode.Btn_Challenge"
_SCORE_PATH = "SPNamedSlot_InGameInfo.0.UMG_CoffeeMake_Settlement_Info"
_OFFER = ("Btn_Dark_1.Text_Info", "Btn_Currency_Light.Text_Info", "ClosePrompt.Text_Close", "CurrencyCost.Text_Cost")
FIELDS = {
    "menu": (MENU, (TITLE, DAILY + ".Text_Info", "EndlessMode.Text_LevelName")),
    "title": (MENU, (TITLE,)),
    "buttons": (MENU, (DAILY, PEAK, "EndlessMode.Text_LevelName")),
    "level": (MENU, ("BusinessModel.Text_LevelName", "BusinessModel.Level_Token.Txt_Num")),
    "daily_result": (RESULT, tuple(f"SPNamedSlot_Subtitle.0.Star_{i}.Img_Collection" for i in (1, 2, 3))),
    "peak_result": (RESULT, (_SCORE_PATH + ".Txt_Num", _SCORE_PATH + "_Left.Txt_Num")),
    "offer": (RESULT, _OFFER),
    "failed_offer": (FAILED, _OFFER),
}

BUTTONS = {
    "start_daily": (MENU, DAILY, "开始制作"),
    "start_peak": (MENU, PEAK, "开始制作"),
    "skip": (RESULT, "Btn_Dark_1", "跳过并退出"),
    "exit": (RESULT, "Btn_Dark_1", "退出"),
    "exit_failed": (FAILED, "Btn_Dark_1", "退出"),
}
