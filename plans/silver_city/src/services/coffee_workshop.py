"""One coffee round, via the attached UMG tree and background keys only."""
import re
from collections import deque
from time import monotonic, sleep

from packages.aura_core.scheduler.operation_scope import current_operation_scope

from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import coffee_controls as controls
from .coffee_public import CoffeeUI
from .background_window import SilverCityWindow

_NAME, _START, _PEAK = controls.TITLE, controls.DAILY, controls.PEAK
_ACTIVE = (controls.BEANS, controls.EXTRAS, controls.HEAT, controls.FROTH)


def _changed_scene_read(exc):
    return (exc.code == "public_host_rejected" and exc.detail.get("operation") in ("coffee.read", "data.batch")
            and exc.detail.get("reason") == "SCENE_CHANGED")


class Workshop:
    def __init__(self, target, *, before_claim=None, on_claim=None):
        self.target = target
        self.ui = CoffeeUI(target)
        self.before_claim = before_claim
        self.on_claim = on_claim
        self.orders = deque(maxlen=100)
        self.submitted = 0

    @classmethod
    def from_config(cls, resolved):
        if resolved.input.windows.get("background_keyboard") is not True:
            raise TargetRuntimeError("coffee_input", "后台按键未启用。")
        return cls(SilverCityWindow.create(resolved.target))

    def check_window(self):
        scope = current_operation_scope()
        if scope is not None:
            scope.checkpoint()
        self.target.ensure_available()

    def prepare_entry(self):
        self.check_window()
        kinds = {panel.kind for panel in self.ui.panels()}
        if controls.MENU in kinds:
            return None
        if "UMG_MainUIController_C" not in kinds:
            raise TargetRuntimeError("coffee_entry", "请在大世界或咖啡工坊选关页启动。")
        from .coffee_navigation import CoffeeTrip
        return CoffeeTrip(self).enter()

    def return_to_world(self):
        self.check_window()
        try:
            menu = self.ui.close_menu()
        except TargetRuntimeError as exc:
            # Only an explicit rejection of a selector read precedes the click.
            if not _changed_scene_read(exc):
                raise
            self.ui.exit_scene()
            menu = self.ui.close_menu()
        deadline = monotonic() + 60
        confirmed = None
        rebound = False
        stable = 0
        while monotonic() < deadline:
            sleep(.25)
            self.check_window()
            try:
                panels = self.ui.panels()
                ready = any(p.kind == "UMG_MainUIController_C" for p in panels)
                if any(p.layer == "CanvasPanel_LayerLoading" or p.name in ("Image_DisableInput", "Image_BottomMovieShow")
                       for p in panels):
                    stable = 0
                    continue
                prompts = [p for p in panels if "Popup" in p.kind]
                if prompts:
                    stable = 0
                    if (len(prompts) != 1 or prompts[0].kind != controls.DECISION
                            or (confirmed is not None and prompts[0] != confirmed)
                            or (confirmed is None and menu not in panels)):
                        raise TargetRuntimeError("coffee_return", "返回大世界时出现未知弹窗，已停止。")
                    if confirmed is None:
                        self.ui.confirm_exit(menu, prompts[0])
                        confirmed = prompts[0]
                    continue
                if not ready or any(p.kind in (controls.MENU, controls.MAIN, controls.PAUSE)
                                    or "Settlement" in p.kind for p in panels):
                    stable = 0
                    continue
                sample, (scene, player) = self.ui.host.read("scene.get", "player.get")
            except TargetRuntimeError as exc:
                stable = 0
                if not rebound and _changed_scene_read(exc):
                    self.ui.exit_scene()
                    rebound = True
                    continue
                if exc.code not in ("umg_root", "public_sample_incomplete") and not (
                        exc.code == "public_host_rejected" and exc.detail.get("operation") in ("coffee.read", "data.batch")
                        and exc.detail.get("reason") in ("BRIDGE_BUSY", "TIMEOUT", "COFFEE_READ_FAILED")):
                    raise
                continue
            if (0 <= sample["sample_age_ms"] <= 150 and scene.get("map") == "SP_OW_Main"
                    and scene.get("world_state") == 1 and scene.get("paused") is False
                    and player.get("player_controlled") is True and player.get("move_input_ignored") is False
                    and player.get("cursor_visible") is False):
                stable += 1
                if stable >= 2:
                    return
            else:
                stable = 0
        raise TargetRuntimeError("coffee_return", "未确认已恢复大世界控制，未重复点击。")

    def start_round(self, menu, expected_mode=None):
        title, = self.ui.read(menu, _NAME)
        if not title or title.text != "咖啡工坊":
            raise TargetRuntimeError("coffee_menu", "请在咖啡工坊选关页启动。")
        daily, peak, name = self.ui.read(menu, _START, _PEAK, "EndlessMode.Text_LevelName")
        daily_visible = bool(daily and daily.visible and daily.enabled)
        peak_visible = bool(peak and peak.visible and peak.enabled)
        if daily_visible == peak_visible or (peak_visible and (not name or name.text != "峰值营业")):
            raise TargetRuntimeError("coffee_mode", "无法确认当前营业模式。")
        if expected_mode and expected_mode != ("peak" if peak_visible else "daily"):
            raise TargetRuntimeError("coffee_mode", "营业模式已改变。")
        self.check_window()
        # The host keeps the cursor visible through the transition and releases
        # every gauge key itself, including on client cancellation.
        self.ui._request(menu, (_PEAK if peak_visible else _START,), label="开始制作", click=True)

    def _gauge(self, op, view):
        self.check_window()
        result = self.ui.send(op, view)
        if result == "wait":
            return False
        if result != "dispatched":
            raise TargetRuntimeError("coffee_gauge", "未确认咖啡制作按键，停止操作。")
        return True

    def heat(self, view):
        return self._gauge("heat", view)

    def froth(self, view):
        if self._gauge("froth", view):
            sleep(.16)

    def end_peak(self, goal):
        """Use the game's pause menu once, then wait for the actual settlement."""
        # Allow the last order's feedback and any input mask to clear.
        sleep(1.5)
        self.check_window()
        panels = self.ui.panels()
        kinds = {p.kind for p in panels}
        if controls.RESULT in kinds or controls.FAILED in kinds:
            return
        if not {controls.MAIN, controls.BEANS} <= kinds or controls.PAUSE in kinds or any(
                "Popup" in k for k in kinds):
            raise TargetRuntimeError("coffee_exit_screen", "当前页面不允许退出经营。")
        beans = [p for p in panels if p.kind == controls.BEANS]
        if len(beans) != 1 or self.ui.send("pause_peak", beans[0], **goal.params()) != "dispatched":
            raise TargetRuntimeError("coffee_exit_screen", "未确认暂停经营，不重发。")
        expected = controls.PAUSE
        deadline = monotonic() + 12
        while monotonic() < deadline:
            sleep(.08)
            self.check_window()
            panels = self.ui.panels()
            kinds = {p.kind for p in panels}
            if controls.RESULT in kinds or controls.FAILED in kinds:
                return
            if controls.MAIN not in kinds or any("Popup" in k and k != controls.DECISION for k in kinds):
                raise TargetRuntimeError("coffee_exit_blocked", "退出经营时出现未知页面。")
            if expected is None or "Image_DisableInput" in {p.name for p in panels}:
                continue
            if expected == controls.PAUSE and controls.DECISION in kinds:
                raise TargetRuntimeError("coffee_exit_blocked", "出现非本次退出请求的确认框。")
            candidates = [p for p in panels if p.kind == expected]
            if len(candidates) != 1:
                continue
            sleep(.4)
            self.check_window()
            status = controls.leave_peak(self.ui, candidates[0], goal)
            if status == "wait":
                continue
            if status != "dispatched":
                raise TargetRuntimeError("coffee_exit_unknown", "退出经营结果未知，不重发。")
            expected = controls.DECISION if expected == controls.PAUSE else None
        raise TargetRuntimeError("coffee_exit_timeout", "未确认退出经营，已停止，不重发。")

    def finish(self, view):
        sleep(1.6)
        self.check_window()
        if view not in self.ui.panels():
            raise TargetRuntimeError("coffee_result_changed", "结算页面已改变。")
        values = self.ui.send("score")
        stage, score, total, matched, stars, elapsed, reached, mode = map(int, values.split("/"))
        if mode not in (1, 2):
            raise TargetRuntimeError("coffee_mode", "未知营业模式。")
        if view.kind == controls.RESULT and mode == 2:
            prefix = "SPNamedSlot_InGameInfo.0.UMG_CoffeeMake_Settlement_Info"
            points, count = self.ui.read(view, prefix + ".Txt_Num", prefix + "_Left.Txt_Num")
            if not points or not count or (points.text, count.text) != (str(score), str(matched)):
                raise TargetRuntimeError("coffee_score", "峰值营业结算与游戏记录不一致。")
        elif view.kind == controls.RESULT:
            icons = self.ui.read(view, *(f"SPNamedSlot_Subtitle.0.Star_{i}.Img_Collection" for i in (1, 2, 3)))
            if any(w is None for w in icons) or sum(w.visible for w in icons) != stars:
                raise TargetRuntimeError("coffee_stars", "结算星级与游戏记录不一致。")
        return {"state": "settlement", "passed": view.kind == controls.RESULT,
                "mode": "peak" if mode == 2 else "daily", "stage_id": stage, "score": score,
                "stars": stars if mode == 1 else None, "completed": total,
                "matched": matched, "elapsed_ms": elapsed, "target_ms": reached,
                "submitted": self.submitted, "orders": list(self.orders)}

    def _return_to_menu(self, view, label, mode):
        self.check_window()
        self.ui.click(view, "Btn_Dark_1", label=label, expect_panel=controls.MENU, timeout=9)
        self.ensure_menu(mode)

    def ensure_menu(self, mode):
        # The client can reset to daily after a peak round.
        switched = False
        deadline = monotonic() + 6
        while monotonic() < deadline:
            sleep(.25)
            self.check_window()
            menu = self.ui.panel(controls.MENU)
            title, daily, peak = self.ui.read(menu, _NAME, _START + ".Text_Info", "EndlessMode.Text_LevelName")
            if not title or title.text != "咖啡工坊":
                continue
            is_daily = daily and daily.text == "开始制作"
            is_peak = peak and peak.text == "峰值营业"
            if not switched and ((mode == "peak" and is_daily) or (mode == "daily" and is_peak)):
                status = self.ui.send("to_peak" if mode == "peak" else "to_daily", menu)
                if status == "wait":
                    continue
                if status != "dispatched":
                    break
                switched = True
                continue
            if mode == "peak" and is_peak:
                path = _PEAK
            elif mode == "daily" and is_daily:
                path = _START
            else:
                continue
            try:
                self.ui.check_button(menu, path, label="开始制作")
            except TargetRuntimeError as exc:
                # During the tab slide-in the label is visible before the hit area enters the viewport.
                if exc.code in ("umg_bounds", "umg_disabled", "umg_blocked"):
                    continue
                raise
            return menu
        raise TargetRuntimeError("coffee_menu_timeout", "未确认已回到原营业模式，停止操作。")

    def settle(self, view, report, settlement, expected_cost=None):
        peak = report["mode"] == "peak"
        continued = False
        paid = 0
        before = int(self.ui.send("balance"))
        deadline = monotonic() + 16
        while monotonic() < deadline:
            sleep(.2)
            self.check_window()
            panels = self.ui.panels()
            if view not in panels or any("Popup" in p.kind for p in panels):
                raise TargetRuntimeError("coffee_result_changed", "结算页面已改变，停止操作。")
            if any(p.name == "Image_DisableInput" for p in panels):
                continue
            left, reward, tip, cost = self.ui.read(view, "Btn_Dark_1.Text_Info", "Btn_Currency_Light.Text_Info",
                                                   "ClosePrompt.Text_Close", "CurrencyCost.Text_Cost")
            label = left.text if left and left.visible else None
            offered = reward and reward.visible
            if label == "退出" and not offered:
                break
            if paid:
                continue
            if label == "跳过并退出":
                if settlement == "退出":
                    break
                if not report["passed"] or not offered or reward.text != "领取奖励" or not cost or not cost.text:
                    continue
                match = re.fullmatch(r'消耗：<img id="Icon_Stamina_IntelCenter"/><S_White20>([0-9]+)</>', cost.text)
                if not match:
                    raise TargetRuntimeError("coffee_cost", "无法确认领取消耗，未领取。")
                paid = int(match[1])
                if expected_cost is not None and paid != expected_cost:
                    raise TargetRuntimeError("coffee_cost", "结算消耗与所选关卡不符，未领取。")
                if self.before_claim is not None:
                    self.before_claim()
                if controls.claim_reward(self.ui, view, report, paid, before) != "dispatched":
                    raise TargetRuntimeError("coffee_claim_unknown", "领取状态未知，不重发。")
                continue
            if (peak and not continued and not label and not offered
                    and tip and tip.text == "点击空白处继续"):
                if controls.continue_peak(self.ui, view, report["score"], report["matched"]) != "dispatched":
                    raise TargetRuntimeError("coffee_continue_unknown", "未确认结算翻页，不重发。")
                continued = True
        else:
            raise TargetRuntimeError("coffee_settle_timeout", "结算操作超时，停止操作，不重发。")

        after = int(self.ui.send("balance"))
        if paid and before - after != paid:
            raise TargetRuntimeError("coffee_claim_unknown", "空闲行程变动与领取消耗不符，不重发。")
        if paid and self.on_claim is not None:
            # A failed exit must not lose the already verified debit.
            self.on_claim(paid)
        self._return_to_menu(view, label, report["mode"])
        return {**report, "state": "menu", "claimed": bool(paid), "stamina_cost": paid,
                "stamina_before": before, "stamina_after": after}

    def run(self, start=False, goal=controls.PeakGoal(), end_at_goal=True, settlement="退出",
            *, stage=None, cost=None):
        if settlement not in ("退出", "领取"):
            raise TargetRuntimeError("coffee_settlement", "结算方式须为退出或领取。")
        if not isinstance(goal, controls.PeakGoal) or type(end_at_goal) is not bool:
            raise TargetRuntimeError("coffee_limit", "无效的峰值营业目标。")
        with self.target.operation():
            self.orders.clear()
            self.submitted = 0
            if self.ui.host is None:
                with self.ui.session(settlement == "领取"):
                    return self._play(start, goal, end_at_goal, settlement, stage, cost)
            return self._play(start, goal, end_at_goal, settlement, stage, cost)

    def _play(self, start, goal, end_at_goal, settlement, stage, cost):
        self.check_window()
        panels = self.ui.panels()
        required = None if stage is None else ("peak" if stage == 0 else "daily")
        if required and not any(p.kind == controls.MENU for p in panels):
            raise TargetRuntimeError("coffee_entry", "本轮必须从咖啡工坊选关页启动。")
        existing = next((p for p in panels if p.kind in (controls.RESULT, controls.FAILED)), None)
        if existing and any(p.kind == controls.MAIN for p in panels):
            # A previous round may already have had a claim sent. Never retry it.
            return self.finish(existing)
        menu = next((p for p in panels if p.kind == controls.MENU), None)
        if menu:
            if not start:
                raise TargetRuntimeError("coffee_entry", "从选关页启动需要 start=true。")
            self.start_round(menu, required)
        elif not any(p.kind == controls.MAIN for p in panels):
            raise TargetRuntimeError("coffee_entry", "当前不在咖啡工坊。")

        end = float("inf") if required == "peak" else monotonic() + 840
        deadline = monotonic() + 18
        ticket = None
        sent = None
        handoff_panel = None
        draining = False
        loading = menu is not None
        first_cards = loading
        while monotonic() < end:
            self.check_window()
            try:
                panels = self.ui.panels()
            except TargetRuntimeError as exc:
                # The first map load can outlast the host's cursor guard.
                # Poll only a missing UI root, never repeat an input.
                transient = (exc.code == "umg_root" or
                             (exc.code == "public_host_rejected" and
                              exc.detail.get("reason") == "COFFEE_READ_FAILED"))
                if not (loading and transient and monotonic() < deadline):
                    raise
                sleep(.1)
                continue
            kinds = {p.kind for p in panels}
            if controls.MAIN in kinds and controls.MENU not in kinds:
                loading = False
            result = next((p for p in panels if p.kind in (controls.RESULT, controls.FAILED)), None)
            if result and controls.MAIN in kinds:
                report = self.finish(result)
                if required and (report["mode"] != required or
                                 (stage and report["stage_id"] != 33671000 + stage)):
                    raise TargetRuntimeError("coffee_stage_changed", "结算关卡和选择不符，停止操作。")
                if required == "peak" and not goal.reached(report):
                    settlement = "退出"
                return self.settle(result, report, settlement, cost)
            if controls.PAUSE in kinds or any("Popup" in p.kind or p.layer == "CanvasPanel_LayerHigh" for p in panels):
                raise TargetRuntimeError("coffee_blocked", "检测到弹窗，停止输入。")
            if draining:
                # The game keeps offering new orders until its extended timer ends.
                # Once the goal is confirmed, do nothing but watch for settlement.
                sleep(.8)
                continue
            active = [p for p in panels if p.kind in _ACTIVE]
            # A completed order's last panel fades out after the next bean
            # selector becomes usable. Only overlap across distinct orders.
            handoff = (len(active) == 2 and controls.BEANS in kinds and bool(self.orders)
                       and ticket is None and active[0].kind != active[1].kind)
            if handoff:
                active = [p for p in active if p.kind == controls.BEANS]
            if monotonic() >= deadline:
                raise TargetRuntimeError("coffee_stalled", "未确认下一步，不重发。", {"submitted": self.submitted})
            if (len(active) != 1 or controls.MAIN not in kinds or controls.MENU in kinds
                    or any(p.name == "Image_DisableInput" or p.layer == "CanvasPanel_LayerLoading" for p in panels)):
                sleep(.04)
                continue
            view = active[0]
            if sent == view.kind:
                sleep(.045)
                continue
            if view.kind == controls.HEAT:
                if self.heat(view):
                    sent = view.kind
                    deadline = monotonic() + 16
            elif view.kind == controls.FROTH:
                sent = view.kind
                self.froth(view)
                sent = None
            else:
                if view.kind == controls.EXTRAS and not ticket:
                    raise TargetRuntimeError("coffee_partial", "配料阶段缺少已确认的订单。")
                if first_cards and view.kind == controls.BEANS:
                    # On a cold start, cards are mounted before their click
                    # handlers are bound. Give them one entrance animation.
                    first_cards = False
                    sleep(.3)
                    self.check_window()
                if handoff:
                    # The first rendered frame can still bind the previous
                    # order's cup buttons. Give the new cards time to bind,
                    # without waiting for the entire outgoing animation.
                    if handoff_panel != view:
                        handoff_panel = view
                        sleep(.13)
                        self.check_window()
                    selected = controls.select(self.ui, view, goal=goal, previous=self.orders[-1][0])
                else:
                    selected = controls.select(self.ui, view, ticket[0] if ticket else 0, goal)
                if selected == "limit":
                    if end_at_goal:
                        self.end_peak(goal)
                        end = monotonic() + 18
                    draining = True
                    continue
                if selected:
                    sent = view.kind
                    deadline = monotonic() + 16
                    if view.kind == controls.BEANS:
                        handoff_panel = None
                        ticket = selected
                    else:
                        if selected != ticket:
                            raise TargetRuntimeError("coffee_changed", "订单已改变。")
                        self.orders.append(list(selected))
                        self.submitted += 1
                        ticket = None
            sleep(.025)
        raise TargetRuntimeError("coffee_timeout", "单局超时，已停止。")
