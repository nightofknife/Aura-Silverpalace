"""Daily rewards, in the selected group and step order."""
from time import monotonic, sleep

from packages.aura_core.scheduler.operation_scope import current_operation_scope
from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import bridge_io, dungeon_query, house_dispatch, house_purchase, reward_query as query
from .background_window import SilverCityWindow
from .growth.reader import Reader
from .world_menu import Shortcut, ShortcutUnavailable, WorldMenu

NAMES = {"daily": "日常", "battle_pass": "通行证", "property_income": "房产投资"}
PENDING_FIELDS = {"mission": "missions", "tier": "tiers", "events": "events", "levels": "slots"}
GROUP_ORDER = "property_income,daily,battle_pass"
PROPERTY_ORDER = "income,dispatch,buy_property"
DAILY_ORDER = "mission,tier"
PASS_ORDER = "events,levels"
DEFAULT_STEPS = {"property_income": PROPERTY_ORDER.split(","), "daily": DAILY_ORDER.split(","),
                 "battle_pass": PASS_ORDER.split(",")}


def _order(value, expected):
    if isinstance(value, str) and len(value) <= 256:
        keys = [key.strip() for key in value.split(",")]
        if len(keys) == len(expected) and set(keys) == set(expected):
            return keys
    raise ValueError("排序必须包含同一层级的全部项目，不能重复、遗漏或跨类。")


def reward_plan(*, daily=True, battle_pass=True, property_income=True, preview=False,
                income=True, dispatch=True, buy_property=True,
                mission=True, tier=True, events=True, levels=True, group_order=GROUP_ORDER,
                property_order=PROPERTY_ORDER, daily_order=DAILY_ORDER, battle_pass_order=PASS_ORDER):
    groups = {"daily": daily, "battle_pass": battle_pass, "property_income": property_income}
    switches = dict(income=income, dispatch=dispatch, buy_property=buy_property,
                    mission=mission, tier=tier, events=events, levels=levels)
    if any(type(v) is not bool for v in (*groups.values(), *switches.values(), preview)):
        raise ValueError("奖励开关必须是布尔值。")
    orders = dict(property_income=property_order, daily=daily_order, battle_pass=battle_pass_order)
    plan = {}
    for group in _order(group_order, groups):
        keys = _order(orders[group], DEFAULT_STEPS[group])
        steps = [key for key in keys if switches[key]]
        if groups[group] and steps:
            plan[group] = steps
    if not plan:
        raise ValueError("请至少开启一个大类及其子项。")
    return plan


def _task_plan(**options):
    try:
        return reward_plan(**options)
    except ValueError as exc:
        raise TargetRuntimeError("rewards_options", str(exc)) from exc


def _number(s):
    if not s.isascii() or not s.isdecimal() or len(s) > 10 or int(s) >= 2**31:
        raise ValueError
    return int(s)


def _ids(s):
    values = [_number(x) for x in s.split(",")] if s else []
    if 0 in values or sorted(set(values)) != values:
        raise ValueError
    return values


def parse(group, raw):
    if group == "daily":
        points, tasks, tiers, collected, claimed = raw.split("|")
        points, tasks, tiers = _number(points), _ids(tasks), _ids(tiers)
        collected, claimed = _ids(collected), _ids(claimed)
        if set(tasks) & set(collected) or set(tiers) & set(claimed) or any(n > points for n in tiers+claimed):
            raise ValueError
        return dict(points=points, missions=tasks, tiers=tiers, collected=collected, claimed=claimed,
                    pending=len(tasks)+len(tiers))
    if group == "battle_pass":
        period, level, exp, events, slots, collected, claimed = raw.split("|")
        events, slots, collected, claimed = map(_ids, (events, slots, collected, claimed))
        level = _number(level)
        if set(events) & set(collected) or set(slots) & set(claimed) or any(i//10 > level for i in slots):
            raise ValueError
        return dict(period=_number(period), level=level, exp=_number(exp), events=events, slots=slots,
                    collected=collected, claimed=claimed, pending=len(events)+len(slots))
    if group == "property_income":
        amount, intel, last, cooldown = map(_number, raw.split("|"))
        return dict(amount=amount, intel=intel, last_claim=last, cooldown=cooldown,
                    pending=int(amount > 0 and not cooldown))
    raise ValueError


def receipt(action, before, after):
    """Return only confirmed deltas. A reset or a missing track is never a receipt."""
    if action == "property_income":
        if after["last_claim"] > before["last_claim"] and after["amount"] < before["amount"]:
            return dict(decrease=before["amount"]-after["amount"], intel_decrease=before["intel"]-after["intel"])
        return None
    if not (set(before["collected"]) <= set(after["collected"]) and set(before["claimed"]) <= set(after["claimed"])):
        return None
    if action in ("events", "battle_pass"):
        if before["period"] != after["period"] or after["level"] < before["level"]:
            return None
        key, field = ("events", "collected") if action == "events" else ("slots", "claimed")
        done = sorted(set(before[key]) & set(after[field]))
        return {key: done, "level": after["level"], "exp": after["exp"]} if done else None
    if action == "mission":
        done = sorted(set(before["missions"]) & set(after["collected"]))
        if done and after["points"] > before["points"]:
            return dict(missions=done, points=after["points"]-before["points"])
    if action == "tier" and after["points"] == before["points"]:
        done = sorted(set(before["tiers"]) & set(after["claimed"]))
        if before["tiers"][0] in done:
            return dict(tiers=done)
    return None


def describe(group, report, preview):
    before, receipts = report["before"], report["receipts"]
    if before.get("unloaded"):
        return "通行证尚未加载，当前可领数量未知"
    if group == "property_income":
        if before["cooldown"]:
            return f"冷却中，剩余 {before['cooldown']} 秒"
        if report.get("cooldown"):
            return "冷却中"
        if preview:
            return f"房产 {before['amount']}，情报 {before['intel']}"
        income = next((r for r in receipts if r["action"] == group), None)
        if not income:
            return "暂无可领"
        return "已收取房产和情报收益" if income["intel_decrease"] > 0 else "已收取房产收益"
    steps = report["steps"]
    if preview:
        units = {"mission": "项", "tier": "档", "events": "项纪事", "levels": "份奖励"}
        prefix = f"活跃度 {before['points']}" if group == "daily" else f"{before['level']} 级"
        return prefix + "，" + "、".join(f"可领 {len(before[PENDING_FIELDS[k]])} {units[k]}" for k in steps)
    if not receipts:
        return "暂无可领"
    if group == "daily":
        points = sum(r.get("points", 0) for r in receipts)
        tiers = sum(len(r.get("tiers", [])) for r in receipts)
        parts = {"mission": f"活跃度 +{points}", "tier": f"已领 {tiers} 档"}
        return "，".join(parts[key] for key in steps)
    events = sum(len(r.get("events", [])) for r in receipts)
    slots = sum(len(r.get("slots", [])) for r in receipts)
    parts = {"events": f"{events} 项纪事", "levels": f"{slots} 份等级奖励"}
    return "已领 " + "、".join(parts[key] for key in steps)


class _UnloadedPass(TargetRuntimeError):
    """A known pass period still has no data after opening its own page."""


class RewardTask:
    def __init__(self, target, progress=None, *, reader=None, before_purchase=None, after_purchase=None):
        self.target = target
        self.binding = target.binding.pid, target.binding.hwnd
        self.progress = progress or (lambda message: None)
        self.reader = reader
        self.generation = None
        self.before_purchase = before_purchase
        self.after_purchase = after_purchase
        self._submitted = False

    def check(self):
        scope = current_operation_scope()
        if scope:
            scope.checkpoint()
            control = scope.run_control
            if control and (control.paused or control.epoch != scope.input_epoch):
                raise TargetRuntimeError("rewards_paused", "日常奖励收取已暂停。")
        self.target.ensure_available()
        if self.binding != (self.target.binding.pid, self.target.binding.hwnd):
            raise TargetRuntimeError("rewards_changed", "游戏窗口已改变。")

    def verify(self):
        self.check()
        pid = self.binding[0]
        r = bridge_io.exchange(pid, b"STATUS\n", operation="status", kind="rewards", timeout_ms=800, mutating=False)
        if (r.get("ok") is not True or r.get("pid") != pid or type(r.get("generation")) is not int
                or (r.get("payload") or {}).get("id") != "silver_city"
                or self.generation is not None and r["generation"] != self.generation):
            raise TargetRuntimeError("rewards_bridge", "无法确认原游戏会话，已停止。")
        self.generation = r["generation"]

    def request(self, data, *, write=False, transition=None):
        if write:
            self.verify()
        self.check()
        pid = self.binding[0]
        if self.reader:
            script = data.decode("utf8").split(" ", 2)[2]
            if write:
                from .menu_cursor import protected
                script = protected(script)
            data = dungeon_query._line(f"if tostring(_SP.NetWork:GetPlayerUID())~='{self.reader.uid}' "
                                       "then return 'X/account' end " + script)
        r = bridge_io.exchange(pid, data, operation="daily_rewards", kind="rewards", timeout_ms=1400, mutating=write)
        result = r.get("result")
        if (r.get("ok") is not True or not isinstance(result, str) or r.get("pid", pid) != pid
                or r.get("generation", self.generation) != self.generation):
            raise TargetRuntimeError("input_result_unknown" if write else "rewards_read",
                                     "未能确认奖励操作结果，已停止。", {"reason": r.get("reason")})
        if result.startswith("X/") or write and result != "sent":
            raise TargetRuntimeError("rewards_rejected", "奖励状态或页面不匹配，已停止。", {"reason": result})
        if write and transition:
            from .menu_cursor import settle
            settle(self.reader, transition)
        return result

    def wait(self, data, expected, *, pass_control=False):
        end = monotonic() + (25 if data == query.PAGE else 6)
        consecutive = 0
        previous = None
        while True:
            try:
                result = self.request(data)
            except TargetRuntimeError as exc:
                # The pass title switches before the new controls finish sliding in.
                # Only poll read-only probes. A rejected write is never re-sent.
                if not (pass_control and exc.code == "rewards_rejected" and exc.detail.get("reason") == "X/bounds"):
                    raise
                result = "X/bounds"
            if result != previous:
                consecutive = 0
            consecutive = consecutive + 1 if result in expected else 0
            previous = result
            if consecutive >= (2 if pass_control or data == query.READY_DAILY else 1):
                return result
            if monotonic() >= end:
                raise TargetRuntimeError("rewards_timeout", "未找到预期的奖励页面或按钮。",
                                         {"expected": list(expected), "actual": result})
            sleep(.12)

    def read(self, group, *, allow_unloaded=False):
        probe = query.inspect(group)
        raw = self.request(probe)
        if group == "battle_pass" and raw == "unloaded":
            if allow_unloaded:
                return raw, dict(unloaded=True, pending=None)
            end = monotonic() + 10
            while raw == "unloaded" and monotonic() < end:
                sleep(.15)
                raw = self.request(probe)
            if raw == "unloaded":
                raise _UnloadedPass("rewards_data", "侦探行令尚未加载，无法确认可领取的奖励。")
        try:
            return raw, parse(group, raw)
        except ValueError as exc:
            raise TargetRuntimeError("rewards_data", "无法确认可领取的奖励。") from exc

    def press(self, build, *args, pass_control=False, allow_cooldown=False, **kwargs):
        """Poll only the probe. Revalidate and send exactly once in the click frame."""
        expected = {"ready", "cooldown"} if allow_cooldown else {"ready"}
        probe = build(*args, click=False, **kwargs)
        if self.wait(probe, expected, pass_control=pass_control) == "cooldown":
            return False
        command = build(*args, click=True, **kwargs)
        if build is not query.pass_tab and not (build is query.button and args[:1] == ("menu",)):
            # Includes the *first* purchase click: it may already spend.
            self._submitted = True
        self.request(command, write=True)
        return True

    def click(self, action, raw, threshold=0):
        return self.press(query.button, action, raw, threshold, allow_cooldown=action == "property_income",
                          pass_control=action in ("events", "battle_pass"))

    def open(self, group, raw):
        valid = {"daily": {"f2"}, "battle_pass": set("abcdefghijklmnopqrstuvwxyz"), "property_income": {"esc"}}
        probe = query.shortcut(group)
        key = self.request(probe)
        if key == "wait":
            key = self.wait(probe, valid[group])
        if key not in valid[group]:
            raise TargetRuntimeError("rewards_key", "无法确认奖励入口快捷键。")
        shortcut = {
            "daily": Shortcut("OpenDungeon", 10103, "icon_hud_fuben", "F2", "UMG_DetectiveGuideUI_MainPanel_V2_C"),
            "battle_pass": Shortcut("BattlePass", 24001, "icon_hud_battlepass", key.upper(), "UMG_BigMonthCard_C"),
            "property_income": Shortcut("OpenMenu", 11801, "icon_hud_lukou_caidan", "Escape", "UMG_MainMenu_V2_C"),
        }[group]
        self.menu = WorldMenu(self.reader, shortcut)
        self.menu.enter()
        page = self.wait(query.PAGE, {"daily", "guide"} if group == "daily" else
                         {"menu", group} if group == "property_income" else {"events", group})
        if page == "guide":
            if self.wait(query.READY_DAILY, {"ready", "daily"}) == "ready":
                self.request(query.OPEN_DAILY, write=True)
        elif page == "menu":
            self.click("menu", raw)
        return self.wait(query.PAGE, {group, "events"} if group == "battle_pass" else {group},
                         pass_control=group == "battle_pass")

    def _receipt_snapshot(self, group, deadline):
        # After a realty payout the server timestamp and the local counters
        # can briefly disagree. Keep the original pre-click snapshot intact.
        while True:
            try:
                return self.read(group)
            except TargetRuntimeError as exc:
                if not (group == "property_income" and exc.code == "rewards_rejected"
                        and exc.detail.get("reason") == "X/model"):
                    raise
                if monotonic() >= deadline:
                    raise TargetRuntimeError("input_result_unknown", "房产收益已提交，回执数据未恢复，请核对游戏。",
                                             {"reason": "X/model"}) from exc
                sleep(.15)

    def confirm(self, group, action, before):
        end = monotonic() + (10 if group == "property_income" else 6)
        while True:
            raw, after = self._receipt_snapshot(group, end)
            change = receipt(action, before, after)
            if change:
                break
            if monotonic() >= end:
                raise TargetRuntimeError("input_result_unknown", "领取后状态未确认，已停止，请核对游戏。")
            sleep(.15)

        # Intel can settle later. Preserve the first confirmed realty delta.
        if action == "property_income" and before["intel"] and change["intel_decrease"] <= 0:
            claimed_at = after["last_claim"]
            until = min(end, monotonic() + 3)
            while change["intel_decrease"] <= 0 and monotonic() < until:
                sleep(.15)
                raw, after = self._receipt_snapshot(group, end)
                if after["last_claim"] != claimed_at:
                    raise TargetRuntimeError("rewards_changed", "地产领取时间再次变化，请核对收益。")
                change["intel_decrease"] = before["intel"] - after["intel"]
        return raw, after, dict(action=action, **change)

    def collect_dispatch(self, report, original):
        raw, rows = house_dispatch.read(self)
        if rows is None or house_dispatch.finished(rows) != original:
            raise TargetRuntimeError("rewards_changed", "派遣已变化，请重新检查。")
        for action in ("dispatch_claim", "dispatch_repeat"):
            self.press(house_dispatch.button, action, raw, original)
            end = monotonic() + 6
            while True:
                raw, rows = house_dispatch.read(self)
                report["dispatch"]["after"] = rows
                if rows is not None:
                    if action == "dispatch_claim" and not original.keys() & rows.keys():
                        break
                    if action == "dispatch_repeat" and house_dispatch.renewed(original, rows):
                        break
                if monotonic() >= end:
                    raise TargetRuntimeError("input_result_unknown", "派遣操作结果未确认，请核对游戏。")
                sleep(.15)
            report["receipts"].append(dict(action=action, houses=sorted(original)))
            self.progress(f"派遣已{'领取' if action == 'dispatch_claim' else '续派'} {len(original)} 处")
            sleep(.35)
            self.wait(query.PAGE, {"settlement" if action == "dispatch_claim" else "property_income"})
            if house_dispatch.finished(rows):
                raise TargetRuntimeError("rewards_changed", "派遣状态已变化，请核对游戏。")

    def regular_steps(self, group, report, preview):
        """Exhaust one selected step at a time. Do not revisit earlier steps."""
        raw, state = self.read(group, allow_unloaded=True)
        report["before"] = report["after"] = state
        steps = report["steps"]
        unloaded = state.get("unloaded")
        if preview or (not unloaded and not any(state[PENDING_FIELDS[step]] for step in steps)):
            return
        page = self.open(group, raw)
        try:
            raw, state = self.read(group)
        except _UnloadedPass:
            # No claim was attempted on this page. Only its verified close
            # control may return us to the world. A failed close stays fatal.
            self.close(group, page)
            raise
        report["after"] = state
        if unloaded:
            report["before"] = state
        for step in steps:
            action = "battle_pass" if step == "levels" else step
            field = PENDING_FIELDS[step]
            while state[field]:
                if len(report["receipts"]) >= 32:
                    raise TargetRuntimeError("rewards_limit", "超过单类领取次数上限，已停止。")
                if group == "battle_pass" and page != action:
                    self.press(query.pass_tab, action == "events", pass_control=True)
                    page = self.wait(query.PAGE, {action})
                raw, state = self.claim(group, page, action, raw, report)
        self.close(group, page)

    def claim(self, group, page, action, raw, report):
        state = report["after"]
        tier = state["tiers"][0] if action == "tier" else 0
        if not self.click(action, raw, tier):
            report["cooldown"] = True
            return raw, state
        raw, after, change = self.confirm(group, action, state)
        report["receipts"].append(change)
        report["after"] = after
        self.progress(f"{NAMES[group]}已确认 {len(report['receipts'])} 次领取")
        sleep(.35)
        if self.wait(query.PAGE, {"items", page}) == "items":
            self.request(query.close("items"), write=True)
            self.wait(query.PAGE, {page})
        return raw, after

    def close(self, group, page):
        self.wait(query.PAGE, {page})
        self.request(query.close(page), write=True, transition="menu" if group == "property_income" else "world")
        if group == "property_income" and self.wait(query.PAGE, {"menu", "world"}) == "menu":
            self.request(query.close("menu"), write=True, transition="world")
        self.wait(query.PAGE, {"world"})
        self.wait(dungeon_query.LANDING, {"world"})
        self.menu.returned()

    def property_steps(self, report, preview):
        group = "property_income"
        page = None
        parts = []
        for step in report["steps"]:
            if step == "buy_property":
                # Purchases enter building details from the world, including
                # when placed between two actions that use the realty menu.
                if page:
                    self.close(group, page)
                    page = None
                self.progress("正在检查地产和余额")
                purchase = report["purchase"] = dict(receipts=[])
                house_purchase.run(self, purchase, preview, before=self.before_purchase,
                                   confirmed=self.after_purchase)
                parts.append(purchase["summary"])
            elif step == "dispatch":
                _, rows = house_dispatch.read(self)
                original = house_dispatch.finished(rows or {})
                due = len(original)
                report["dispatch"] = dict(before=rows, after=rows, due=due)
                if rows is None:
                    parts.append("派遣状态未知")
                elif preview or not due:
                    parts.append(f"派遣到期 {due} 处")
                else:
                    page = page or self.open(group, self.read(group)[0])
                    self.collect_dispatch(report, original)
                    parts.append(f"已领取并按原阵容续派 {due} 处")
            elif step == "income":
                raw, state = self.read(group)
                report["before"] = report["after"] = state
                if not preview and state["pending"]:
                    page = page or self.open(group, raw)
                    raw, state = self.read(group)
                    report["after"] = state
                    if state["pending"]:
                        self.claim(group, page, group, raw, report)
                    elif state["cooldown"]:
                        report["cooldown"] = True
                parts.append(describe(group, report, preview))
            report["summary"] = "。".join(parts)
        if page:
            self.close(group, page)

    def run(self, groups, preview, *, buy_property=False, **steps):
        """Group-only callers (including growth supply) never implicitly spend."""
        if (not groups or len(set(groups)) != len(groups) or any(group not in NAMES for group in groups)
                or (buy_property and "property_income" not in groups)):
            raise TargetRuntimeError("rewards_options", "请选择有效的奖励分类。")
        plan = _task_plan(**{key: key in groups for key in NAMES}, preview=preview,
                          buy_property=buy_property, **steps)
        return self.run_plan({key: plan[key] for key in groups if key in plan}, preview)

    def _failure(self, cause, result, uid):
        error = cause if isinstance(cause, TargetRuntimeError) else TargetRuntimeError("rewards_navigation", str(cause))
        if (not isinstance(cause, (ShortcutUnavailable, _UnloadedPass)) or self._submitted
                or any(r["receipts"] or r.get("purchase", {}).get("receipts") for r in result["groups"].values())):
            return error
        from .growth.resources import _world
        try:
            self.verify()
            self.reader.verify()
            _world(self.reader)
            sleep(.15)
            _world(self.reader)
            self.verify()
            self.reader.verify()
        except (ValueError, TargetRuntimeError) as verification:
            if isinstance(verification, TargetRuntimeError):
                return verification
            return TargetRuntimeError("rewards_navigation", str(verification))
        if self.reader.uid != uid:
            return TargetRuntimeError("rewards_account", "游戏账号已改变。")
        return TargetRuntimeError("rewards_deferred", str(cause), dict(submitted=False, returned_to_world=True))

    def run_plan(self, plan, preview):
        result = dict(preview=preview, groups={})
        self._submitted = False
        with self.target.operation():
            self.verify()
            if not self.reader:
                self.reader = Reader(self.target)
                self.reader.uid = self.reader.request("return tostring(_SP.NetWork:GetPlayerUID())")
            self.reader.verify()
            if not self.reader.uid.isdecimal() or int(self.reader.uid) == 0:
                raise TargetRuntimeError("rewards_account", "未确认游戏账号。")
            uid = self.reader.uid
            self.wait(dungeon_query.LANDING, {"world"})
            for group, steps in plan.items():
                name = NAMES[group]
                self.progress(f"正在检查{name}奖励")
                report = result["groups"][group] = dict(steps=steps, receipts=[])
                try:
                    if group == "property_income":
                        self.property_steps(report, preview)
                    else:
                        self.regular_steps(group, report, preview)
                        report["summary"] = describe(group, report, preview)
                    self.verify()
                except (TargetRuntimeError, ValueError) as cause:
                    exc = self._failure(cause, result, uid)
                    if exc.code == "rewards_deferred":
                        message = "入口或数据尚未就绪，未提交领取或购买，已确认回到大世界"
                    elif "purchase" in report and "summary" not in report["purchase"]:
                        purchase = report["purchase"]
                        message = purchase["summary"] = ("地产检查未完成" if preview else
                                                        f"已确认购买 {len(purchase['receipts'])} 处，请核对游戏")
                    elif report["receipts"] and report["receipts"][-1]["action"] == "dispatch_claim":
                        message = "派遣收益已领取，续派未确认，请核对原阵容"
                    else:
                        message = "状态未确认" if preview else f"已确认 {len(report['receipts'])} 次，任务中断"
                    report["summary"] = "。".join(filter(None, (report.get("summary"), message)))
                    exc.detail.update(daily_rewards=result, group=group)
                    if exc is cause:
                        raise
                    raise exc from cause
        result["message"] = " · ".join(f"{NAMES[k]} {v['summary']}" for k, v in result["groups"].items())
        return result


def run_rewards(config, *, preview=False, pid=None, progress=None, **options):
    plan = _task_plan(preview=preview, **options)
    if config.provider != "bridge":
        raise TargetRuntimeError("rewards_config", "日常奖励收取需要白银之城桥接。")
    target = SilverCityWindow.create(config.target)
    if pid is not None and target.binding.pid != pid:
        raise TargetRuntimeError("rewards_changed", "游戏进程已改变，请重新连接。")
    return RewardTask(target, progress).run_plan(plan, preview)
