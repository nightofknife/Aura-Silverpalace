"""Open-world training with a verified reward and exit after each fight."""
from contextlib import ExitStack
from math import atan2, cos, dist, radians, sin
from time import monotonic, sleep

from packages.aura_core.scheduler.operation_scope import OperationTimeout
from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import case_review_query as review, daily_preparation_query as query
from .combat import run_combat, run_solo
from .combat.observation import FULL, _decode, _observe, assists_off
from .combat.public_attack import require_combat_actions
from .training_public import cmd, open_training
from .combat.query import READ_SOLO, parse_frame
from .combat.solo import SoloOptions
from .device_navigation import controlled, feet
from .dungeon_navigation import DungeonTrip, _number
from .navigation_planner import FastestPlanner


def _fail(code, message, **details):
    raise TargetRuntimeError("daily_" + code, message, details)


def _selected_instance(state, marker, step):
    prompt = state["interaction"]
    if (prompt.get("selection") != "selected" or prompt.get("source") != "menu"
            or prompt.get("usable") is not True or dist(feet(state)[:2], marker[:2]) > 350):
        _fail("prompt", "没有确认目标附近可用的互动提示。", step=step)
    return prompt["selected_id"]


def interaction_goal(planner, origin, marker, *, stand_off_cm=95):
    """Project a standing point on the near side of the object onto the local walk mesh."""
    length = dist(origin[:2], marker[:2])
    if length > 5000 or abs(origin[2] - marker[2]) > 500:
        _fail("range", "互动点超出本关范围。")
    # A collision cutout around the hourglass can extend past 138 cm.
    # Only retry a missing mesh column. Ambiguous floors must still stop.
    candidates = (138, 160, 170) if stand_off_cm == 138 else (stand_off_cm,)
    for offset in candidates:
        fraction = min(1, offset / max(length, 1))
        xy = [b + (a - b) * fraction for a, b in zip(origin[:2], marker[:2])]
        column = planner.surfaces([*xy, origin[2]], snap_z_cm=150)
        if column.get("status") == "outside_coverage" and offset < length:
            continue
        floors = column.get("candidates", []) if column.get("status") == "ok" else []
        if not floors or any(abs(floor["feet_cm"][2] - floors[0]["feet_cm"][2]) > 5 for floor in floors):
            break
        goal = floors[0]["feet_cm"]
        if offset != stand_off_cm and abs(goal[2] - origin[2]) > 70:
            break
        return goal
    _fail("floor", "无法确认互动点的步行面。")


def _mesh_entry(planner, origin, goal):
    """Find a level re-entry less than one capsule radius from the actual feet."""
    length = dist(origin[:2], goal[:2])
    if length < 200:
        return None
    for step in (15, 30):
        xy = [a + (b - a) * step / length for a, b in zip(origin[:2], goal[:2])]
        col = planner.surfaces([*xy, origin[2]], snap_z_cm=150)
        if col.get("status") == "outside_coverage":
            continue
        floors = col.get("candidates", [])
        if col.get("status") != "ok" or len(floors) != 1:
            return None
        point = floors[0]["feet_cm"]
        if dist(point[:2], xy) <= 1 and abs(point[2] - origin[2]) <= 5:
            return point
        return None
    return None


class DailyRun(DungeonTrip):
    def __init__(self, session, group, *, difficulty=1, options=None, progress=None, ui=None, trace=None,
                 reserve_energy=0):
        if type(group) is not int or group not in query.TRAINING:
            _fail("stage", "请指定支持的大世界历练关卡。")
        self.highest = difficulty == "highest_unlocked" and ui is not None
        if type(reserve_energy) is not int or reserve_energy < 0:
            _fail("energy", "保留精力必须为非负整数。")
        self.reserve_energy = reserve_energy
        if self.highest:
            difficulty = 1  # Replaced on the live selector, before any tier selection or payment.
        if type(difficulty) is not int or not 1 <= difficulty <= len(query.TIERS):
            _fail("difficulty", "请选择一阶至六阶的历练难度。")
        if options is not None and not isinstance(options, SoloOptions):
            _fail("options", "战斗设置无效。")
        super().__init__(session, ui=ui)
        self.stage_ui = ui or query
        self.practice = ui is not None and ui.mode == "practice"
        self.trace = trace
        if ui:
            require_combat_actions(ui.host, options or SoloOptions())
        self.group = group
        self.stage = query.TRAINING[group]
        self.difficulty = difficulty
        self.options = options or SoloOptions()
        self.progress = progress
        self._paid_expiry = None
        self._reset_result()

    def _reset_result(self):
        self.result = dict(group_id=self.group, category=self.stage.category, name=self.stage.name,
                           difficulty=self.difficulty, claimed=False, challenge_submitted=False)

    def _notify(self, phase):
        if self.progress:
            # A payment can be confirmed before the results screen or exit is verified.
            self.progress(dict(self._batch, phase=phase, multiplier=self._copies,
                               round=self._batch["rounds"] + (phase != "settled"),
                               energy_after=self.result.get("energy_after"),
                               round_energy_spent=self.result.get("energy_spent", 0)))

    def _levels(self, **params):
        return self.stage_ui.levels(self.group, difficulty=self.difficulty, **params)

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

    def _stand(self, *, wait_for_prompt=False, duration_ms=4000):
        sampler = self._sampler()
        controlled_frame = False
        state = {}
        for state in sampler.stream(hz=24, duration_ms=duration_ms):
            self._check()
            if (state.get("sample") or {}).get("generation") not in (None, self.generation):
                _fail("changed", "寻路期间桥接会话已改变。")
            if not controlled(state):
                continue
            controlled_frame = True
            if self.ui:
                value = self._request("prompt", cmd("prompt"))
                prompt = state["interaction"]
                if value == "none":
                    prompt.update(selection="none", usable=False)
                elif value.startswith("selected|"):
                    prompt.update(selection="selected", source="menu", usable=True,
                                  selected_id=_number(value.split("|")[1]))
                elif value == "ambiguous":
                    _fail("prompt", "互动点有多个选项，未发送互动键。")
                else:
                    continue
            if not wait_for_prompt or state["interaction"]["usable"] is True:
                return state
        if wait_for_prompt and controlled_frame:
            _fail("prompt", "寻路结束后未出现可用的互动提示。", reason="prompt_timeout")
        _fail("control", "无法确认角色已在大世界停稳。",
              sample_error=(state.get("sample") or {}).get("error"), stationary=state.get("stationary"),
              evidence=(state.get("interaction") or {}).get("evidence"), control=state.get("control"))

    def _resume_world_gait(self, planner, state, marker):
        """A post-combat speed cap can stay latched until the first ordinary movement."""
        support = state["support"]
        cap = support.get("max_speed_cm_s")
        origin = feet(state)
        latched = (support.get("gait") is None and type(cap) in (int, float)
                   and cap == support.get("max_walk_speed_cm_s") and 500 < cap <= 900)
        edge = cap == 500 and planner.locate(origin).get("status") == "outside_coverage"
        if not latched and not edge:
            return state
        # Use only the first clear, level stretch of the navigation route. This
        # never reclassifies a combat speed as a calibrated walker speed.
        goal = interaction_goal(planner, origin, marker, stand_off_cm=138)
        anchor = _mesh_entry(planner, origin, goal) if edge else origin
        if anchor is None:
            return state
        route = planner.plan(anchor, goal, capabilities=[], max_transfers=0)
        if route.get("status") != "ok" or len(route.get("segments", [])) != 1:
            return state
        corners = route["segments"][0].get("corners_cm", [])
        start = next((p for p in corners if dist(p[:2], anchor[:2]) > 3), None)
        if not start or dist(start[:2], origin[:2]) < 180 or abs(start[2]-origin[2]) > 35:
            return state
        if edge:
            # The initial route must point through the verified re-entry,
            # not bend away along an adjacent wall or level.
            scale = dist(anchor[:2], origin[:2]) / dist(start[:2], origin[:2])
            if dist([a + (b-a)*scale for a, b in zip(origin[:2], start[:2])], anchor[:2]) > 3:
                return state
        host = self.ui.host
        items = [dict(method=name, args={}) for name in ("scene.get", "player.get", "camera.get")]
        items.append(dict(method="collision.nearby", args=dict(radius_cm=180, max_dz_cm=120, limit=64)))
        sample, (scene, pl, camera, box) = host.request("data.batch", {"items":items})
        if (sample["sample_age_ms"] > 100 or scene["in_combat"] or scene["world_state"] != 1 or scene["paused"]
                or pl["cursor_visible"] or pl["move_input_ignored"] or not pl["grounded"]
                or dist(pl["feet_cm"], origin) > 3 or pl["max_speed_cm_s"] != cap
                or not box.get("complete") or box.get("matched") != 0 or box.get("rows") != []):
            return state
        angle = atan2(start[1]-origin[1], start[0]-origin[0]) - radians(camera["rotation_deg"][1])
        self._check()
        lease = host.request("control.start", dict(move_mode="continuous_move", right=.4*sin(angle),
                             forward=.4*cos(angle), pitch=0., yaw=0., lease_ms=150))
        try:
            if lease.get("move_mode") != "continuous_move" or lease.get("active") is not True:
                _fail("gait", "未确认战后移动。")
            sleep(.05)
        finally:
            stopped = host.request("control.stop", {"control_id":lease["control_id"]})
            if stopped.get("released") is not True or stopped.get("active") is not False:
                _fail("gait", "未确认战后移动释放。")
        sleep(.2)
        current = self._stand()
        self.result["post_combat_speed"] = dict(before=cap, after=current["support"]["max_speed_cm_s"])
        return current

    def _approach(self, planner, marker, step):
        state = self._stand()
        if self.ui and step == "to_reward" and state["interaction"]["selection"] == "none":
            state = self._resume_world_gait(planner, state, marker)
        if state["interaction"]["selection"] == "none":
            # The public collision stream includes the hourglass itself. Leave room
            # for the capsule and braking margin while still entering prompt range.
            goal = interaction_goal(planner, feet(state), marker, stand_off_cm=138 if self.ui else 95)
            self._check(verify=True)
            # The base navigation adapter only walks. Older clients have
            # no fast_travel keyword. Disable pin travel when available.
            walking = {"fast_travel": False} if hasattr(self.session, "fast_travel") else {}
            if self.ui:
                walking.update(public_host_pid=self.ui.host.pid, fast_travel=False)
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
            try:
                state = self._stand(wait_for_prompt=True)
            except TargetRuntimeError as exc:
                if (not self.practice or step != "to_reward" or exc.code != "daily_prompt"
                        or exc.detail.get("reason") != "prompt_timeout"
                        or self.result[step].get("planner_stop") != "navigation_missed"):
                    raise
                # Only a short, verified correction before any UI action.
                # Never repeat an interaction or an unconfirmed input.
                state = self._stand()
                if state["interaction"]["selection"] == "none":
                    actual = feet(state)
                    level = self.result["level_id"]
                    expiry = self.result["pending_expiry"]
                    if (dist(actual[:2], goal[:2]) > 75 or abs(actual[2]-goal[2]) > 20
                            or self._request("pending", self.stage_ui.pending(self.group, level)) != f"award|{expiry}"):
                        raise
                    self._check(verify=True)
                    corrected = self.session.navigate(planner, goal, max_transfers=0, record=False,
                                                      timeout_ms=6000, **walking)
                    if not (corrected.get("ok") and corrected.get("stationary")):
                        _fail("route", "互动点附近的短距离纠偏未完成。", step=step)
                    self.result[step]["corrected_xy_cm"] = corrected["error_xy_cm"]
                    state = self._stand(wait_for_prompt=True)
            if self.result[step].get("planner_stop") == "navigation_goal_layer":
                # A foot can land on the adjacent triangle at a corridor edge.
                # Only accept the actual interaction there, within the original XYZ tolerances.
                actual = feet(state)
                if dist(actual[:2], goal[:2]) > 35 or abs(actual[2] - goal[2]) > 20:
                    _fail("floor", "停留位置与互动点的步行面不符。", step=step)
        return _selected_instance(state, marker, step)

    def _interact(self, line):
        again = self.ui and line.op == "paid_again"
        try:
            answer = self._wait("interaction", line, pending=("X/blocked",) if again else ())
        except TargetRuntimeError as exc:
            if (not again or exc.code != "dungeon_timeout" or exc.detail.get("reason") != "wait"
                    or exc.detail.get("step") != "interaction"):
                raise
            # The reward prompt can be replaced with a new instance while the old ID
            # still reads "wait". Resolve and verify it once, before any F input.
            state = self._stand(wait_for_prompt=True)
            marker = self.result["navigation"]["marker_cm"]
            instance = _selected_instance(state, marker, "to_entrance")
            if instance == line.args["instance"] or abs(feet(state)[2] - marker[2]) > 150:
                raise
            line = self.stage_ui.entrance(self.group, instance, after_exit=True)
            answer = self._wait("interaction", line)
        if answer != "interact":
            _fail("prompt", "当前交互目标不匹配。")
        if self.ui:
            op = "reward_f" if line.op == "reward_prompt" else self.ui.mode+"_entrance_f"
            self._once("interact", cmd(op, **line.args), "released")
        else:
            self._open_menu("f")

    def _nearby_state(self, marker, *, after_exit):
        """Give the entrance prompt time to replace the reward prompt after verified exit."""
        # The main HUD can precede the first controllable frame by more than four seconds.
        state = self._stand(duration_ms=25000) if after_exit else self._stand()
        if (after_exit and state["interaction"]["selection"] == "none" and dist(feet(state)[:2], marker[:2]) <= 180
                and abs(feet(state)[2] - marker[2]) <= 150):
            try:
                state = self._stand(wait_for_prompt=True)
            except TargetRuntimeError as exc:
                if exc.code != "daily_prompt" or exc.detail.get("reason") != "prompt_timeout":
                    raise
                state = self._stand()
        here = feet(state)
        gap = dist(here[:2], marker[:2])
        if (gap > 450 or abs(here[2] - marker[2]) > 150
                or (gap <= 180 and state["interaction"]["usable"] is not True)):
            return None
        return state

    def prepare(self, planner, copies, *, navigation=None):
        # Settlement returns us to the same marker. Recheck the interaction
        # and the full level identity instead of teleporting on every round.
        nav = navigation
        state = None
        if nav is not None and (nav["status"] != "landed" or nav["tab_id"] != self.stage.tab
                                or nav["group_id"] != self.group):
            _fail("entrance", "前一场历练的入口与本关不符。")
        marker = nav["marker_cm"] if nav is not None else getattr(self, "entrance_marker", None)
        if marker is not None and self.ui:
            state = self._nearby_state(marker, after_exit=navigation is not None)
            if state is None:
                # Use the regular validated route once. Never walk to stale coordinates
                # on another floor, or ask the planner to walk to the current feet.
                nav = None
            elif nav is None:
                nav = dict(status="landed", tab_id=self.stage.tab, group_id=self.group,
                           marker_cm=marker, actual_cm=feet(state), nearby=True)
        if nav is None:
            self._notify("travel")
            nav = super().run(str(self.group))
        self.result["navigation"] = nav
        if nav["status"] != "landed" or nav["tab_id"] != self.stage.tab or nav["group_id"] != self.group:
            _fail("entrance", "未确认指定的历练入口。")
        self._notify("entrance")
        if navigation is not None and state is not None and state["interaction"]["usable"] is True:
            instance = _selected_instance(state, nav["marker_cm"], "to_entrance")
        else:
            instance = self._approach(planner, nav["marker_cm"], "to_entrance")
        self._interact(self.stage_ui.entrance(self.group, instance, after_exit=navigation is not None))
        return self._select_level(copies)

    def _select_level(self, copies):
        expected_owner = None
        if self.practice or self.highest:
            tag, panel, number = self._wait("highest", cmd("highest", group=self.group)).split("|")
            if tag != "highest" or not 1 <= _number(number) <= len(query.TIERS):
                _fail("difficulty", "无法确认本关最高开放难度。")
            self.difficulty = _number(number)
            self.result["difficulty"] = self.difficulty
            expected_owner = _number(panel)
        phase, owner, level, balance = self._wait("levels", self._levels(owner=expected_owner)).split("|")
        owner, level = _number(owner), _number(level)
        if level != self.group * 10 + self.difficulty or expected_owner not in (None, owner):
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
        if not self.practice and _number(balance) < copies * query.PRICE + self.reserve_energy:
            _fail("energy", "当前精力不足以领取指定倍率的奖励。")
        self.result.update(level_id=level, energy_before=int(balance))
        return owner, level

    def _resume_guide(self, level, deadline):
        if self.result.get("guide_confirmed"):
            return False
        until = min(deadline, monotonic() + 3)
        while monotonic() < until:
            tip = self._request("guide_tip", self.stage_ui.guide_tip(level))
            if tip == "none":
                return False
            if tip.startswith("blue|"):
                self._once("guide_confirm", self.stage_ui.guide_tip(level, confirm=tip.split("|")[1]), "confirmed")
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
            if self.ui:
                if self._battle_ready():
                    return self._request("active", self.stage_ui.active(level)) == "active"
            elif self._request("battle", READ_SOLO).startswith("C2|"):
                self._check(verify=True)
                return self._request("active", self.stage_ui.active(level)) == "active"
        return False

    def _battle_ready(self):
        self._check()
        meta, rows = _observe(self.ui.host)
        if len(rows) != len(FULL) or not rows[0].get("in_combat") or rows[1].get("cursor_visible"):
            return False
        if rows[0].get("map") != "SP_OW_Main":
            _fail("scene", "战斗场景已改变。")
        state = rows[5].get("game_state")
        if not assists_off(state):
            _fail("assist", "未确认游戏内两项辅助均已关闭。")
        frame = _decode(rows)
        return bool(frame and frame.enemies and 0 <= meta.get("sample_age_ms", 99) <= 50)

    def fight(self, owner, level, copies=1):
        # Distinguish a confirmed pre-entry stop from an uncertain submit or an active fight.
        self.result["challenge_submitted"] = None
        self._once("enter", self._levels(owner=owner, action="enter", level=level, copies=copies), "entered")
        self.result["challenge_submitted"] = True
        deadline = monotonic() + 30
        while monotonic() < deadline:
            if self.ui:
                if self._battle_ready():
                    break
                sleep(.04)
                continue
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
        if self._wait("active", self.stage_ui.active(level)) != "active":
            _fail("battle", "无法确认正在进行的历练。")
        self._check(verify=True)
        self._notify("battle")
        def resume(deadline):
            return self._resume_guide(level, deadline)

        if self.ui:
            report = run_combat(self.target, self.options, host=self.ui.host, check=self._check,
                                expected_epoch=self.generation, duration_s=300, log_path=self.trace,
                                resume_guide=resume)
            if report.get("released") is not True or report["reason"] != "outside_fight":
                _fail("combat", "战斗未正常退出或控制权未归还。", combat=report)
        else:
            report = run_solo(self.target, self.options, duration_s=180, log=lambda _: self._check(),
                              resume_guide=resume)
        self.result["combat"] = report
        if report["reason"] not in ("transition", "outside_fight", "menu", "no_control"):
            _fail("combat", "自动战斗中止。", reason=report["reason"])

    def _claim(self, level, expiry, copies):
        def popup(**params):
            return self.stage_ui.reward(self.group, level, expiry, copies, **params)

        def offer(owner=None):
            # The post-battle HP restoration toast can still cover the dialog.
            # Wait on the read-only button probe, never resubmit an uncertain action.
            value = self._wait("offer", popup(owner=owner), pending=("X/blocked",))
            tag, panel, current, balance, price = value.split("|")
            if (tag != "offer" or current not in ("1", "2") or _number(price) != copies * query.PRICE
                    or _number(balance) < int(price) + self.reserve_energy or owner is not None and owner != _number(panel)):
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
        response = self._wait("receipt", self.stage_ui.receipt(self.group, level, expiry), pending=(f"balance|{before}",))
        if response != f"balance|{expected}":
            _fail("payment", "已提交领取，精力变化未确认，请勿重复领取。", response=response)
        self.result.update(claimed=True, energy_after=expected, energy_spent=before-expected)

    def _open_reward(self, planner, level):
        # Leaving combat is not sufficient evidence of victory. Require a new
        # offer for this level and keep its expiry as part of the identity.
        pending = self._wait("pending", self.stage_ui.pending(self.group, level), pending=("X/blocked",))
        tag, stamp = pending.split("|")
        if tag != "award":
            _fail("award", "未找到本次历练的待领奖励。")
        expiry = _number(stamp)
        self.result["pending_expiry"] = expiry
        if expiry == self._paid_expiry:
            _fail("award", "仍在显示上一场奖励，已停止，未重复领取。")
        self._notify("reward")
        marker = self.result["navigation"]["marker_cm"]
        instance = self._approach(planner, marker, "to_reward")
        self._interact(self.stage_ui.reward_prompt(self.group, level, expiry, instance))
        return expiry

    def collect(self, planner, level, copies):
        if self.practice:
            _fail("mode", "实测模式不能进入领取流程。")
        expiry = self._open_reward(planner, level)
        self._claim(level, expiry, copies)
        self._paid_expiry = expiry
        self._notify("paid")
        return self.finish(level)

    def decline(self, level, expiry):
        if not self.practice:
            _fail("mode", "放弃奖励仅用于明确指定的实测。")
        tag, owner, balance, caption = self._wait("decline_offer", self.stage_ui.decline(
            self.group, level, expiry), pending=("X/blocked",)).split("|")
        if tag != "decline" or caption not in ("放弃奖励", "不领取", "放弃领取"):
            _fail("decline", "未确认放弃奖励按钮。")
        self.result.update(reward_button=caption, energy_at_offer=int(balance), pending_expiry=expiry)
        self._once("decline", self.stage_ui.decline(self.group, level, expiry, owner=_number(owner)), "declined")
        self.result["decline_submitted"] = True
        self._notify("declined")
        return self._verify_decline(level, expiry)

    def _verify_decline(self, level, expiry):
        self.result["decision"] = self.ui.confirm_decline(self.group, level, expiry, self._check)
        kind, current = self._wait("decline_receipt", self.stage_ui.receipt(
            self.group, level, expiry)).split("|")
        if kind != "balance" or int(current) < self.result["energy_at_offer"]:
            _fail("decline", "未确认待领奖励已清除且未扣精力。")
        self.result.update(energy_after=int(current), energy_spent=0, declined=True)
        if self._wait("world", self.guide.LANDING, pending=("X/blocked",)) != "world":
            _fail("world", "尚未确认返回大世界。")
        self._check(verify=True)
        return dict(self.result, status="declined")

    def trial(self, planner):
        if not self.practice:
            _fail("mode", "需要独立的实测会话。")
        self._batch = dict(rounds=0, copies=0, target=0, energy_spent=0)
        self._copies = 0
        self._check(verify=True)
        self.balance()
        owner, level = self.prepare(planner, 1)
        self.fight(owner, level)
        expiry = self._open_reward(planner, level)
        return self.decline(level, expiry)

    def finish(self, level):
        page = self._wait("victory", self.stage_ui.victory(self.group, level), pending=("X/blocked",))
        tag, owner, *items = page.split("|")
        if tag != "victory" or not items:
            _fail("victory", "未确认本次历练的结算物品。")
        rewards = []
        for pair in items:
            item, count = pair.split(",")
            rewards.append(dict(item_id=_number(item), count=_number(count)))
        self.result["rewards"] = rewards
        self._once("exit", self.stage_ui.victory(self.group, level, exit_owner=_number(owner)), "exited")
        # An adventure level-up notification may temporarily cover the ordinary HUD.
        if self._wait("world", self.guide.LANDING, pending=("X/blocked",)) != "world":
            _fail("world", "已领取奖励，尚未确认回到大世界。")
        self._check(verify=True)
        return dict(self.result, status="completed")

    def balance(self):
        settled = getattr(self, "_batch", {}).get("rounds", 0) > 0
        report = self._wait("preflight", self.stage_ui.preflight(self.group),
                            pending=("X/blocked",) if settled else ())
        tag, value = report.split("|")
        if tag != "energy":
            _fail("energy", "无法确认当前精力，本次不进入历练。")
        return 0 if self.practice and value == "0" else _number(value)

    def play(self, copies):
        if type(copies) is not int or copies not in (1, 2):
            _fail("multiplier", "奖励倍率只能为 1 或 2。")
        return self.play_batch(copies, exact=True)["last"]

    def play_batch(self, target, *, exact=False, node="node", multiplier=2, on_settled=None):
        """Reuse one entrance. A receipt callback may stop before the next fight by returning False."""
        if type(target) is not int or not 1 <= target <= 2**31-1:
            _fail("target", "目标奖励份数必须为正整数。")
        if type(multiplier) is not int or multiplier not in (1, 2) or (exact and target > multiplier):
            _fail("multiplier", "奖励倍率只能为 1 或 2，且必须满足单场领取份数。")
        if on_settled is not None and not callable(on_settled):
            _fail("options", "历练结算回调无效。")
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
                    balance = max(0, balance - self.reserve_energy)
                    if exact and balance < query.PRICE * target:
                        _fail("energy", "精力不足，本次不进入历练。")
                    copies = min(multiplier, target - self._batch["copies"], balance // query.PRICE)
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
                    try:
                        proceed = on_settled(last) if on_settled is not None else None
                    except ValueError as exc:
                        _fail("receipt", "已领取历练奖励，逐场复核未完成，已停止后续历练。", cause=str(exc))
                    self._batch["rounds"] += 1
                    self._batch["copies"] += copies
                    self._batch["energy_spent"] += last["energy_spent"]
                    self._notify("settled")
                    if proceed is False and self._batch["copies"] < target:
                        return dict(self._batch, last=last, reason="replan")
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
    with open_training(session, "paid") as ui:
        return DailyRun(session, group, ui=ui).play(multiplier)


def run_training(session, *, category, stage, difficulty, target, options=None, progress=None, node="node",
                 reserve_energy=0, entrance_marker=None, multiplier=2, on_settled=None):
    if category == review.CATEGORY:
        if multiplier != 2 or on_settled is not None:
            _fail("options", "自定义倍率和逐场背包复核仅适用于普通历练。")
        from .case_review import run_review
        return run_review(session, stage, difficulty, target, options=options, progress=progress,
                          reserve_energy=reserve_energy)
    group = training_group(category, stage)
    with open_training(session, "paid") as ui:
        run = DailyRun(session, group, difficulty=difficulty, options=options, progress=progress, ui=ui,
                       reserve_energy=reserve_energy)
        run.entrance_marker = entrance_marker
        return run.play_batch(target, node=node, multiplier=multiplier, on_settled=on_settled)


def run_practice(session, group, *, planner, host_pid=None, progress=None, trace=None, options=None):
    """Fight the highest unlocked tier and explicitly decline its reward at the marker."""
    with open_training(session, "practice", host_pid) as ui:
        run = DailyRun(session, group, options=options, progress=progress, ui=ui, trace=trace)
        try:
            return run.trial(planner)
        except TargetRuntimeError as exc:
            exc.detail["daily_preparation"] = dict(run.result)
            raise
