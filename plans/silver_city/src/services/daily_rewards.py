"""Collect earned rewards only. Each dispatch requires a fresh model receipt."""
from time import monotonic, sleep

from packages.aura_core.scheduler.operation_scope import current_operation_scope
from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import bridge_io, dungeon_query, house_dispatch, reward_query as query
from .background_window import SilverCityWindow
from .growth.reader import Reader
from .world_menu import Shortcut, WorldMenu

NAMES = {"daily": "日常", "battle_pass": "通行证", "property_income": "房产投资"}


def selected_groups(daily, battle_pass, property_income, preview):
    flags = daily, battle_pass, property_income
    if any(type(x) is not bool for x in (*flags, preview)) or not any(flags):
        raise TargetRuntimeError("rewards_options", "请至少选择一类奖励，开关必须是布尔值。")
    # Claiming real estate income can itself complete a daily mission.
    return [k for k, enabled in (("property_income", property_income), ("daily", daily),
                                 ("battle_pass", battle_pass)) if enabled]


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
    if group == "property_income" and (before["cooldown"] or report.get("cooldown")):
        return f"冷却中，剩余 {before['cooldown']} 秒" if before["cooldown"] else "冷却中"
    if preview and group == "daily":
        return f"活跃度 {before['points']}，可领 {len(before['missions'])} 项、{len(before['tiers'])} 档"
    if preview and group == "property_income":
        return f"房产 {before['amount']}，情报 {before['intel']}"
    if preview:
        return f"{before['level']} 级，可领 {len(before['events'])} 项纪事、{len(before['slots'])} 份奖励"
    if group == "property_income":
        receipts = [r for r in receipts if r["action"] == group]
    if not receipts:
        return "暂无可领"
    if group == "daily":
        points = sum(r.get("points", 0) for r in receipts)
        tiers = sum(len(r.get("tiers", [])) for r in receipts)
        return f"活跃度 +{points}，已领 {tiers} 档"
    if group == "battle_pass":
        events = sum(len(r.get("events", [])) for r in receipts)
        slots = sum(len(r.get("slots", [])) for r in receipts)
        return f"已领 {events} 项纪事、{slots} 份等级奖励"
    return "已收取房产和情报收益" if receipts[0]["intel_decrease"] > 0 else "已收取房产收益"


class RewardTask:
    def __init__(self, target, progress=None, *, reader=None):
        self.target = target
        self.binding = target.binding.pid, target.binding.hwnd
        self.progress = progress or (lambda message: None)
        self.reader = reader
        self.generation = None

    def check(self):
        scope = current_operation_scope()
        if scope:
            scope.checkpoint()
            control = scope.run_control
            if control and (control.paused or control.epoch != scope.input_epoch):
                raise TargetRuntimeError("rewards_paused", "日常奖励收取已暂停。")
        self.target.ensure_valid()
        if self.binding != (self.target.binding.pid, self.target.binding.hwnd):
            raise TargetRuntimeError("rewards_changed", "游戏窗口已改变。")
        if self.target.is_foreground() or self.target.is_minimized():
            raise TargetRuntimeError("rewards_background", "请让游戏窗口失焦且未最小化。")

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

    def wait(self, data, expected):
        end = monotonic() + (25 if data == query.PAGE else 6)
        while True:
            result = self.request(data)
            if result in expected:
                return result
            if monotonic() >= end:
                raise TargetRuntimeError("rewards_timeout", "未找到预期的奖励页面或按钮。",
                                         {"expected": list(expected), "actual": result})
            sleep(.12)

    def read(self, group, *, allow_unloaded=False):
        raw = self.request(query.inspect(group))
        if group == "battle_pass" and raw == "unloaded":
            if allow_unloaded:
                return raw, dict(unloaded=True, pending=None)
            end = monotonic() + 5
            while raw == "unloaded" and monotonic() < end:
                sleep(.15)
                raw = self.request(query.inspect(group))
        try:
            return raw, parse(group, raw)
        except ValueError as exc:
            raise TargetRuntimeError("rewards_data", "无法确认可领取的奖励。") from exc

    def click(self, action, raw, threshold=0):
        expected = {"ready", "cooldown"} if action == "property_income" else {"ready"}
        if self.wait(query.button(action, raw, threshold), expected) == "cooldown":
            return False
        self.request(query.button(action, raw, threshold, click=True), write=True)
        return True

    def open(self, group, raw):
        key = self.request(query.shortcut(group))
        valid = {"daily": {"f2"}, "battle_pass": set("abcdefghijklmnopqrstuvwxyz"), "property_income": {"esc"}}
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
            self.request(query.OPEN_DAILY, write=True)
        elif page == "menu":
            self.click("menu", raw)
        return self.wait(query.PAGE, {group, "events"} if group == "battle_pass" else {group})

    def confirm(self, group, action, before):
        end = monotonic()+6
        while True:
            raw, after = self.read(group)
            change = receipt(action, before, after)
            if change:
                # Realty and intel acknowledgements can arrive on different frames.
                # Keep the first confirmed property delta, never click again for intel.
                if action == "property_income" and before["intel"] and change["intel_decrease"] <= 0:
                    until = min(end, monotonic()+3)
                    while monotonic() < until:
                        sleep(.15)
                        raw, updated = self.read(group)
                        if updated["last_claim"] != after["last_claim"]:
                            raise TargetRuntimeError("rewards_changed", "地产领取时间再次变化，请核对收益。")
                        after = updated
                        change["intel_decrease"] = before["intel"]-after["intel"]
                        if change["intel_decrease"] > 0:
                            break
                return raw, after, dict(action=action, **change)
            if monotonic() >= end:
                raise TargetRuntimeError("input_result_unknown", "领取后状态未确认，已停止，请核对游戏。")
            sleep(.15)

    def collect_dispatch(self, report):
        raw, rows = house_dispatch.read(self)
        original = house_dispatch.finished(report["dispatch"]["before"])
        if rows is None or house_dispatch.finished(rows) != original:
            raise TargetRuntimeError("rewards_changed", "派遣已变化，请重新检查。")
        for action in ("dispatch_claim", "dispatch_repeat"):
            self.wait(house_dispatch.button(action, raw, original), {"ready"})
            self.request(house_dispatch.button(action, raw, original, click=True), write=True)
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
            if self.wait(query.PAGE, {"items", "property_income"}) == "items":
                self.request(query.close("items"), write=True)
                self.wait(query.PAGE, {"property_income"})
            if house_dispatch.finished(rows):
                raise TargetRuntimeError("rewards_changed", "派遣状态已变化，请核对游戏。")

    def collect(self, group, raw, report, *, page=None):
        if page is None:
            page = self.open(group, raw)
        raw, state = self.read(group)
        report["after"] = state
        while state["pending"]:
            if len(report["receipts"]) >= 32:
                raise TargetRuntimeError("rewards_limit", "超过单类领取次数上限，已停止。")
            action, tier = group, 0
            if group == "daily":
                action = "mission" if state["missions"] else "tier"
                if action == "tier":
                    tier = state["tiers"][0]
            elif group == "battle_pass":
                action = "events" if state["events"] else "battle_pass"
                if page != action:
                    self.request(query.pass_tab(action == "events"), write=True)
                    page = self.wait(query.PAGE, {action})
            if not self.click(action, raw, tier):
                report["cooldown"] = True
                break
            raw, state, change = self.confirm(group, action, state)
            report["receipts"].append(change)
            report["after"] = state
            self.progress(f"{NAMES[group]}已确认 {len(report['receipts'])} 次领取")
            sleep(.35)
            if self.wait(query.PAGE, {"items", page}) == "items":
                self.request(query.close("items"), write=True)
                self.wait(query.PAGE, {page})
            if group == "property_income":
                break  # Passive income accrues even while closing the panel.
        if report.get("dispatch", {}).get("due"):
            self.collect_dispatch(report)
        self.wait(query.PAGE, {page})
        self.request(query.close(page), write=True, transition="menu" if group == "property_income" else "world")
        if group == "property_income" and self.wait(query.PAGE, {"menu", "world"}) == "menu":
            self.request(query.close("menu"), write=True, transition="world")
        self.wait(query.PAGE, {"world"})
        self.wait(dungeon_query.LANDING, {"world"})
        self.menu.returned()

    def run(self, groups, preview):
        result = dict(preview=preview, groups={})
        messages = []
        with self.target.operation():
            self.verify()
            if not self.reader:
                self.reader = Reader(self.target)
                self.reader.uid = self.reader.request("return tostring(_SP.NetWork:GetPlayerUID())")
            self.reader.verify()
            if not self.reader.uid.isdecimal() or int(self.reader.uid) == 0:
                raise TargetRuntimeError("rewards_account", "未确认游戏账号。")
            self.wait(dungeon_query.LANDING, {"world"})
            for group in groups:
                name = NAMES[group]
                self.progress(f"正在检查{name}奖励")
                report = result["groups"][group] = dict(receipts=[])
                try:
                    raw, state = self.read(group, allow_unloaded=True)
                    page = None
                    if state.get("unloaded") and not preview:
                        page = self.open(group, raw)
                        raw, state = self.read(group)
                    report["before"] = report["after"] = state
                    due = 0
                    if group == "property_income":
                        _, rows = house_dispatch.read(self)
                        due = len(house_dispatch.finished(rows or {}))
                        report["dispatch"] = dict(before=rows, after=rows, due=due)
                    if not preview and (state["pending"] or page or due):
                        self.collect(group, raw, report, page=page)
                    info = report["summary"] = ("通行证尚未加载，当前可领数量未知" if state.get("unloaded")
                                                else describe(group, report, preview))
                    if group == "property_income":
                        if rows is None:
                            info += "，派遣状态未知"
                        elif preview or not due:
                            info += f"，派遣到期 {due} 处"
                        else:
                            info += f"，已领取并按原阵容续派 {due} 处"
                        report["summary"] = info
                    messages.append(f"{name} {info}")
                except TargetRuntimeError as exc:
                    report["summary"] = "状态未确认" if preview else f"已确认 {len(report['receipts'])} 次，任务中断"
                    if report["receipts"] and report["receipts"][-1]["action"] == "dispatch_claim":
                        report["summary"] = "派遣收益已领取，续派未确认，请核对原阵容"
                    exc.detail.update(daily_rewards=result, group=group)
                    raise
            self.verify()
        result["message"] = " · ".join(messages)
        return result


def run_rewards(config, *, daily=True, battle_pass=True, property_income=True, preview=False, pid=None, progress=None):
    groups = selected_groups(daily, battle_pass, property_income, preview)
    if config.provider != "bridge":
        raise TargetRuntimeError("rewards_config", "日常奖励收取需要白银之城桥接。")
    target = SilverCityWindow.create(config.target)
    if pid is not None and target.binding.pid != pid:
        raise TargetRuntimeError("rewards_changed", "游戏进程已改变，请重新连接。")
    return RewardTask(target, progress).run(groups, preview)
