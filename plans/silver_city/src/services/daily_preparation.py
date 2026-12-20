"""Open-world training with a verified reward and exit after each fight."""
from contextlib import ExitStack
from math import dist
from time import monotonic, sleep

from packages.aura_core.scheduler.operation_scope import OperationTimeout
from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import daily_preparation_query as query
from .combat.live import run_solo
from .combat.query import READ_SOLO, parse_frame
from .combat.solo import SoloOptions
from .device_navigation import controlled, feet
from .dungeon_navigation import DungeonTrip, _number
from .dungeon_query import LANDING
from .navigation_planner import FastestPlanner


def _fail(code, message, **details):
    raise TargetRuntimeError("daily_" + code, message, details)


def interaction_goal(planner, origin, marker):
    """Project a standing point on the near side of the object onto the local walk mesh."""
    length = dist(origin[:2], marker[:2])
    if length > 5000 or abs(origin[2] - marker[2]) > 500:
        _fail("range", "互动点超出本关范围。")
    fraction = min(1, 95 / max(length, 1))
    xy = [b + (a - b) * fraction for a, b in zip(origin[:2], marker[:2])]
    column = planner.surfaces([*xy, origin[2]], snap_z_cm=150)
    floors = column.get("candidates", []) if column.get("status") == "ok" else []
    if not floors or any(abs(floor["feet_cm"][2] - floors[0]["feet_cm"][2]) > 5 for floor in floors):
        _fail("floor", "无法确认互动点的步行面。")
    return floors[0]["feet_cm"]


class DailyRun(DungeonTrip):
    def __init__(self, session, group, *, difficulty=1, options=None, progress=None):
        if type(group) is not int or group not in query.TRAINING:
            _fail("stage", "请指定支持的大世界历练关卡。")
        if type(difficulty) is not int or not 1 <= difficulty <= len(query.TIERS):
            _fail("difficulty", "请选择一阶至六阶的历练难度。")
        if options is not None and not isinstance(options, SoloOptions):
            _fail("options", "战斗设置无效。")
        super().__init__(session)
        self.group = group
        self.stage = query.TRAINING[group]
        self.difficulty = difficulty
        self.options = options or SoloOptions()
        self.progress = progress
        self._paid_expiry = None
        self._reset_result()

    def _reset_result(self):
        self.result = dict(group_id=self.group, category=self.stage.category, name=self.stage.name,
                           difficulty=self.difficulty, claimed=False)

    def _notify(self, phase):
        if self.progress:
            self.progress(dict(self._batch, phase=phase, multiplier=self._copies))

    def _levels(self, **params):
        return query.levels(self.group, difficulty=self.difficulty, **params)

    def _go(self, owner, sheet, entry):
        if (entry.group_id != self.group or entry.tab_id != self.stage.tab
                or entry.category != self.stage.category or entry.name != self.stage.name):
            _fail("category", "当前历练目录与指定的分类或关卡不一致。")
        return super()._go(owner, sheet, entry)

    def _request(self, step, data, *, write=False):
        value = super()._request(step, data, write=write)
        messages = {
            "X/assist": "未确认游戏的进攻辅助和辅助化解都已关闭。任务未修改游戏设置。",
            "X/energy": "精力不足，不自动补充精力。",
            "X/pending": "本关已有待领奖励，请先处理之前的奖励。",
            "X/locked": f"关卡入口或{query.TIERS[self.difficulty-1]}难度尚未解锁。",
            "X/award": "待领奖励与本次历练不匹配。",
            "X/interaction": "当前互动对象或提示与目标不符。",
            "X/category": "关卡所属分类与任务不一致。",
        }
        if value in messages:
            _fail(value[2:], messages[value], step=step)
        return value

    def _stand(self, *, wait_for_prompt=False):
        sampler = self.session.motion_sampler(interaction=True, timeout_ms=500)
        for state in sampler.stream(hz=12, duration_ms=2500):
            self._check()
            if not controlled(state):
                continue
            if state["sample"]["generation"] != self.generation:
                _fail("changed", "寻路期间桥接会话已改变。")
            if not wait_for_prompt or state["interaction"]["usable"] is True:
                return state
        if wait_for_prompt:
            _fail("prompt", "寻路结束后未出现可用的互动提示。")
        _fail("control", "无法确认角色已在大世界停稳。")

    def _approach(self, planner, marker, step):
        state = self._stand()
        if state["interaction"]["selection"] == "none":
            goal = interaction_goal(planner, feet(state), marker)
            self._check(verify=True)
            # The base navigation adapter only walks. Older clients have
            # no fast_travel keyword. Disable pin travel when available.
            walking = {"fast_travel": False} if hasattr(self.session, "fast_travel") else {}
            try:
                walk = self.session.navigate(planner, goal, max_transfers=0, record=False,
                                             timeout_ms=30000, **walking)
            except TargetRuntimeError as exc:
                # The planner may reject a final centimetre-scale correction while
                # already inside interaction range. Never recover an input or focus error.
                if exc.code not in ("navigation_no_route", "navigation_missed", "navigation_no_stride",
                                    "navigation_goal_layer"):
                    raise
                self.result[step] = dict(goal_cm=goal, planner_stop=exc.code)
            else:
                if not (walk.get("ok") and walk.get("stationary")):
                    _fail("route", "未到达互动位置。", step=step)
                self.result[step] = dict(goal_cm=goal, error_xy_cm=walk["error_xy_cm"])
            state = self._stand(wait_for_prompt=True)
            if self.result[step].get("planner_stop") == "navigation_goal_layer":
                # A foot can land on the adjacent triangle at a corridor edge.
                # Only accept the actual interaction there, within the original XYZ tolerances.
                actual = feet(state)
                if dist(actual[:2], goal[:2]) > 35 or abs(actual[2] - goal[2]) > 20:
                    _fail("floor", "停留位置与互动点的步行面不符。", step=step)
        prompt = state["interaction"]
        if (prompt.get("selection") != "selected" or prompt.get("source") != "menu"
                or prompt.get("usable") is not True or dist(feet(state)[:2], marker[:2]) > 350):
            _fail("prompt", "没有确认目标附近可用的互动提示。", step=step)
        return prompt["selected_id"]

    def _interact(self, line):
        if self._wait("interaction", line) != "interact":
            _fail("prompt", "当前交互目标不匹配。")
        self._open_menu("f")

    def prepare(self, planner, copies, *, navigation=None):
        # Settlement returns us to the same marker. Recheck the interaction
        # and the full level identity instead of teleporting on every round.
        nav = navigation
        if nav is None:
            self._notify("travel")
            nav = super().run(str(self.group))
        self.result["navigation"] = nav
        if nav["status"] != "landed" or nav["tab_id"] != self.stage.tab or nav["group_id"] != self.group:
            _fail("entrance", "未确认指定的历练入口。")
        self._notify("entrance")
        instance = self._approach(planner, nav["marker_cm"], "to_entrance")
        self._interact(query.entrance(self.group, instance, after_exit=navigation is not None))
        phase, owner, level, balance = self._wait("levels", self._levels()).split("|")
        owner, level = _number(owner), _number(level)
        if level != self.group * 10 + self.difficulty:
            _fail("level", "历练编号与所选难度不符。")
        if phase == "choose":
            self._once("choose", self._levels(owner=owner, action="choose", level=level), "picked")
            deadline = monotonic() + 5
            while phase == "choose" and monotonic() < deadline:
                sleep(.10)
                status = self._wait("tier", self._levels(owner=owner), pending=("X/cost",))
                phase, _, current, balance = status.split("|")
                if _number(current) != level:
                    _fail("level", "选择难度时关卡发生变化。")
        if phase != "ready":
            _fail("level", "未确认所选难度。")
        if _number(balance) < copies * query.PRICE:
            _fail("energy", "当前精力不足以领取指定倍率的奖励。")
        self.result.update(level_id=level, energy_before=int(balance))
        return owner, level

    def _resume_guide(self, level, deadline):
        if self.result.get("guide_confirmed"):
            return False
        until = min(deadline, monotonic() + 3)
        while monotonic() < until:
            tip = self._request("guide_tip", query.guide_tip(level))
            if tip == "none":
                return False
            if tip.startswith("blue|"):
                self._once("guide_confirm", query.guide_tip(level, confirm=tip.split("|")[1]), "confirmed")
                self.result["guide_confirmed"] = "蓝光攻击"
                break
            if tip not in ("unrecognized", "X/blocked", "X/bounds"):
                return False
            sleep(.10)
        else:
            return False
        until = min(deadline, monotonic() + 5)
        while monotonic() < until:
            sleep(.08)
            if self._request("battle", READ_SOLO).startswith("C2|"):
                self._check(verify=True)
                return self._request("active", query.active(level)) == "active"
        return False

    def fight(self, owner, level, copies=1):
        self._once("enter", self._levels(owner=owner, action="enter", level=level, copies=copies), "entered")
        deadline = monotonic() + 30
        while monotonic() < deadline:
            raw = self._request("battle", READ_SOLO)
            if raw.startswith("C2|"):
                frame = parse_frame(raw)
                if frame.level != "SP_OW_Main":
                    _fail("scene", "战斗场景已改变。")
                if frame.enemies:
                    break
            elif raw not in ("stop|outside_fight", "stop|menu", "stop|transition", "stop|loading", "stop|no_control"):
                _fail("battle", "未确认可用的手动战斗状态。", reason=raw)
            sleep(.08)
        else:
            _fail("battle", "等待历练战斗开始超时。")
        if self._wait("active", query.active(level)) != "active":
            _fail("battle", "无法确认正在进行的历练。")
        self._check(verify=True)
        self._notify("battle")
        report = run_solo(self.target, self.options, duration_s=180, log=lambda _: self._check(),
                          resume_guide=lambda deadline: self._resume_guide(level, deadline))
        self.result["combat"] = report
        if report["reason"] not in ("transition", "outside_fight", "menu", "no_control"):
            _fail("combat", "自动战斗中止。", reason=report["reason"])

    def _claim(self, level, expiry, copies):
        def popup(**params):
            return query.reward(self.group, level, expiry, copies, **params)

        def offer(owner=None):
            # The post-battle HP restoration toast can still cover the dialog.
            # Wait on the read-only button probe, never resubmit an uncertain action.
            value = self._wait("offer", popup(owner=owner), pending=("X/blocked",))
            tag, panel, current, balance, price = value.split("|")
            if (tag != "offer" or current not in ("1", "2") or _number(price) != copies * query.PRICE
                    or _number(balance) < int(price) or owner is not None and owner != _number(panel)):
                _fail("offer", "无法核对奖励倍率或精力消耗。")
            return _number(panel), int(current), int(balance)

        owner, current, before = offer()
        if current != copies:
            self._once("multiplier", popup(owner=owner, action="select"), "picked")
            deadline = monotonic() + 4
            while current != copies and monotonic() < deadline:
                sleep(.12)
                _, current, before = offer(owner)
        if current != copies:
            _fail("multiplier", "奖励倍率未切换到指定值。")
        try:
            self._once("claim", popup(owner=owner, action="claim", before=before), "submitted")
        except TargetRuntimeError as exc:
            if exc.code == "input_result_unknown":
                self.result["claim_submitted"] = None
            raise
        self.result.update(claim_submitted=True, multiplier=copies, energy_before_claim=before)
        expected = before - copies * query.PRICE
        response = self._wait("receipt", query.receipt(self.group, level, expiry), pending=(f"balance|{before}",))
        if response != f"balance|{expected}":
            _fail("payment", "已提交领取，精力变化未确认，请勿重复领取。", response=response)
        self.result.update(claimed=True, energy_after=expected, energy_spent=before-expected)

    def collect(self, planner, level, copies):
        # Leaving combat is not sufficient evidence of victory. Require a new
        # offer for this level and keep its expiry as part of the identity.
        pending = self._wait("pending", query.pending(self.group, level), pending=("X/blocked",))
        tag, stamp = pending.split("|")
        if tag != "award":
            _fail("award", "未找到本次历练的待领奖励。")
        expiry = _number(stamp)
        if expiry == self._paid_expiry:
            _fail("award", "仍在显示上一场奖励，已停止，未重复领取。")
        self._notify("reward")
        marker = self.result["navigation"]["marker_cm"]
        instance = self._approach(planner, marker, "to_reward")
        self._interact(query.reward_prompt(self.group, level, expiry, instance))
        self._claim(level, expiry, copies)
        self._paid_expiry = expiry
        self._notify("paid")
        return self.finish(level)

    def finish(self, level):
        page = self._wait("victory", query.victory(self.group, level), pending=("X/blocked",))
        tag, owner, *items = page.split("|")
        if tag != "victory" or not items:
            _fail("victory", "未确认本次历练的结算物品。")
        rewards = []
        for pair in items:
            item, count = pair.split(",")
            rewards.append(dict(item_id=_number(item), count=_number(count)))
        self.result["rewards"] = rewards
        self._once("exit", query.victory(self.group, level, exit_owner=_number(owner)), "exited")
        # An adventure level-up notification may temporarily cover the ordinary HUD.
        if self._wait("world", LANDING, pending=("X/blocked",)) != "world":
            _fail("world", "已领取奖励，尚未确认回到大世界。")
        self._check(verify=True)
        return dict(self.result, status="completed")

    def balance(self):
        report = self._wait("preflight", query.preflight(self.group))
        tag, value = report.split("|")
        if tag != "energy":
            _fail("energy", "无法确认当前精力，本次不进入历练。")
        return _number(value)

    def play(self, copies):
        if type(copies) is not int or copies not in (1, 2):
            _fail("multiplier", "奖励倍率只能为 1 或 2。")
        return self.play_batch(copies, exact=True)["last"]

    def play_batch(self, target, *, exact=False, node="node"):
        """Count only verified rewards. The original single-run API requires an exact multiplier."""
        if type(target) is not int or not 1 <= target <= 2**31-1:
            _fail("target", "目标奖励份数必须为正整数。")
        self._batch = dict(target=target, rounds=0, copies=0, energy_spent=0)
        planner = navigation = last = None
        try:
            with ExitStack() as stack:
                while self._batch["copies"] < target:
                    self._reset_result()
                    self._check(verify=True)
                    try:
                        balance = self.balance()
                    except TargetRuntimeError as exc:
                        if exact or exc.code != "daily_energy":
                            raise
                        return dict(self._batch, last=last, reason="insufficient_energy")
                    if exact and balance < query.PRICE * target:
                        _fail("energy", "精力不足，本次不进入历练。")
                    copies = min(2, target - self._batch["copies"], balance // query.PRICE)
                    if copies < 1:
                        return dict(self._batch, last=last, reason="insufficient_energy")
                    self._copies = copies
                    if planner is None:
                        self._notify("planning")
                        planner = stack.enter_context(FastestPlanner(rollout_workers=0, node=node))
                    owner, level = self.prepare(planner, copies, navigation=navigation)
                    self.fight(owner, level, copies)
                    last = self.collect(planner, level, copies)
                    if (last.get("status") != "completed" or last.get("claimed") is not True
                            or last.get("multiplier") != copies or last.get("energy_spent") != copies * query.PRICE
                            or last.get("level_id") != level or not last.get("rewards")):
                        _fail("receipt", "未核实本次领奖和结算，已停止后续历练。")
                    navigation = last["navigation"]
                    self._batch["rounds"] += 1
                    self._batch["copies"] += copies
                    self._batch["energy_spent"] += last["energy_spent"]
                    self._notify("settled")
                return dict(self._batch, last=last, reason="completed")
        except OperationTimeout:
            raise
        except TargetRuntimeError as exc:
            exc.detail["daily_preparation"] = self.result.copy()
            exc.detail["training_progress"] = self._batch.copy()
            raise
        except (ValueError, OSError, RuntimeError) as exc:
            raise TargetRuntimeError("daily_unavailable", "关卡数据或寻路服务不可用，已停止。",
                                     {"daily_preparation": self.result.copy(), "training_progress": self._batch.copy(),
                                      "cause": str(exc)}) from exc


def training_group(category, stage):
    group = next((gid for gid, item in query.TRAINING.items()
                  if item.category == category and item.name == stage), None)
    if group is None:
        _fail("stage", "请选择当前分类下的历练关卡。")
    return group


def run_daily(session, stage="实战锻炼", multiplier=1, *, category="日常筹备"):
    group = training_group(category, stage)
    session.ensure_ready()
    with session.target.operation():
        return DailyRun(session, group).play(multiplier)


def run_training(session, *, category, stage, difficulty, target, options=None, progress=None, node="node"):
    group = training_group(category, stage)
    session.ensure_ready()
    with session.target.operation():
        run = DailyRun(session, group, difficulty=difficulty, options=options, progress=progress)
        return run.play_batch(target, node=node)
