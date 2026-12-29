"""Run the three coffee modes from the world or the level selector."""
import re
from time import monotonic, sleep

from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import coffee_controls as controls


class CoffeeTask:
    def __init__(self, workshop):
        self.game = workshop
        self.target = workshop.target

    def _stars(self, menu):
        rows = self.game.ui.send("targets", menu).split("/")
        if len(rows) != 7 or any(not re.fullmatch("locked|[01]{3}", row) for row in rows):
            raise TargetRuntimeError("coffee_targets", "无法确认日常营业的关卡目标。")
        return rows

    def _choose(self, menu, stage):
        name = controls.choose_daily(self.game.ui, menu, stage)
        deadline = monotonic() + 4
        while monotonic() < deadline:
            sleep(.25)
            self.game.check_window()
            level, price = self.game.ui.read(menu, "BusinessModel.Text_LevelName", "BusinessModel.Level_Token.Txt_Num")
            if not level or level.text != name or not price or not price.text:
                continue
            # Insufficient balance wraps the amount in the red label style.
            text = re.sub(r"<_H_Red36_A>([0-9]+)</>", r"\1", price.text)
            token = re.fullmatch(r'<img id="Icon_Stamina_IntelCenter"/>([0-9]+)', text)
            if token and 0 < int(token[1]) <= 20:
                self.game.ui.check_button(menu, "BusinessModel.Btn_Level", label="开始制作")
                return int(token[1])
        raise TargetRuntimeError("coffee_stage", "所选关卡或空闲行程消耗无法确认，未开局。")

    def run(self, mode, stage=1, times=1, metric="单量", target=100, settlement="退出", *, single_cost=None,
            refresh_targets=False):
        if single_cost is not None and (mode != "自动刷任务" or times != 1
                                        or type(single_cost) is not int or not 1 <= single_cost <= 20):
            raise ValueError("限额补币只允许单局日常营业")
        if mode not in ("自动打关", "自动刷任务", "峰值营业刷分"):
            raise TargetRuntimeError("coffee_mode", "无效的咖啡工坊模式。")
        if mode == "自动刷任务" and (type(stage) is not int or not 1 <= stage <= 7
                                  or type(times) is not int or times < 0):
            raise TargetRuntimeError("coffee_farm", "关卡须为 1 至 7，次数须为非负整数。")
        peak = mode == "峰值营业刷分"
        goal = controls.PeakGoal(metric, target) if peak else controls.PeakGoal()
        if peak and settlement not in ("退出", "领取"):
            raise TargetRuntimeError("coffee_settlement", "请选择退出或领取。")
        stats = dict(task_mode=mode, state="menu", rounds=0, claims=0, stamina_spent=0, last=None)
        paid = mode == "自动刷任务" or peak and settlement == "领取"
        with self.target.operation(), self.game.ui.session(paid):
            # Coin top-ups have their own menu opener and must never travel.
            if single_cost is None:
                navigation = self.game.prepare_entry()
                if navigation is not None:
                    stats["navigation"] = navigation
            result = self._rounds(stats, stage, times, goal, settlement, single_cost)
            if refresh_targets and single_cost is not None and result["claims"]:
                result["targets"] = self._stars(self.game.ensure_menu("daily"))
            if single_cost is None:
                try:
                    self.game.return_to_world()
                except TargetRuntimeError as exc:
                    # Preserve verified claims if the final transition fails.
                    exc.detail["coffee"] = dict(result, state="return_unconfirmed")
                    raise
                result["state"] = "world"
            return result

    def _rounds(self, stats, stage, times, goal, settlement, single_cost):
        mode = stats["task_mode"]
        peak = mode == "峰值营业刷分"
        while True:
            self.game.check_window()
            menu = self.game.ensure_menu("peak" if peak else "daily")
            cost = None
            if peak:
                stage = 0
                stats.update(metric=goal.metric, target=goal.value)
            else:
                stars = self._stars(menu)
                stats["targets"] = stars
                if mode == "自动打关":
                    stage = next((i for i, row in enumerate(stars, 1) if row not in ("111", "locked")), None)
                    if stage is None:
                        reason = "locked" if "locked" in stars else "all_stars"
                        return dict(stats, reason=reason)
                    settlement = "退出"
                else:
                    if stars[stage - 1] == "locked":
                        return dict(stats, reason="locked", stage=stage)
                    settlement = "领取"
                cost = self._choose(menu, stage)
                if mode == "自动刷任务":
                    if single_cost is not None and cost != single_cost:
                        return dict(stats, reason="cost_changed", stage=stage, cost=cost)
                    balance = int(self.game.ui.send("balance"))
                    if balance < cost:
                        return dict(stats, reason="insufficient_stamina", stage=stage, balance=balance, cost=cost)
            report = self.game.run(start=True, goal=goal, settlement=settlement, stage=stage, cost=cost)
            stats["rounds"] += 1
            stats["claims"] += int(report["claimed"])
            stats["stamina_spent"] += report["stamina_cost"]
            stats["last"] = report
            if peak and goal.reached(report):
                return dict(stats, reason="goal_reached")
            if mode == "自动刷任务":
                if single_cost is not None and not report["claimed"]:
                    return dict(stats, reason="reward_unavailable", stage=stage)
                if report["passed"] and not report["claimed"]:
                    return dict(stats, reason="reward_unavailable", stage=stage)
                if times and stats["claims"] >= times:
                    return dict(stats, reason="count_reached", stage=stage)
            # Re-read the menu after each round. Newly unlocked levels and
            # accumulated targets can differ from the last settlement.
