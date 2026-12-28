"""Batch paid Case Reviews through the same combat engine as world training."""
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from time import monotonic, sleep

from packages.aura_core.scheduler.operation_scope import OperationTimeout
from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import case_review_query as case
from .case_review_ui import ARENA, WORLD, ReviewPage, require
from .combat import SoloOptions, run_combat
from .combat.live import _check, _host_pid
from .combat.observation import FULL, _decode, _observe, assists_off
from .combat.public_attack import require_combat_actions
from .daily_preparation_query import TIERS
from .training_public import open_training


# Rebind only during a known loading screen. A lost write receipt never
# reaches this retry path. The host PID and the game HWND stay pinned.
_LOADING = frozenset(("public_host_not_ready", "public_host_unavailable", "public_host_changed",
                      "public_sample_incomplete", "public_sample_changed", "public_host_closed",
                      "public_host_rejected", "navigation_combat_stopped"))


class ReviewRun:
    def __init__(self, session, tier, target, options, progress, reserve_energy=0):
        self.session, self.tier, self.progress = session, tier, progress
        self.reserve_energy = reserve_energy
        self.target = session.target
        self.binding = (self.target.binding.pid, self.target.binding.hwnd)
        self.host_pid = _host_pid()
        self.options = options
        self.batch = dict(target=target, rounds=0, copies=0, energy_spent=0)
        self.result = {}

    def _notify(self, phase):
        if self.progress:
            self.progress(dict(self.batch, phase=phase, multiplier=1, price=case.COST))

    def _guard(self):
        _check(self.target, self.binding)
        require(not self.target.is_foreground() and not self.target.is_minimized(),
                "请让游戏窗口保持失焦且未最小化。", "dungeon_background")

    @contextmanager
    def _page(self, level, previous=None):
        end = monotonic() + (75 if previous is not None else 8)
        mode = "paid" if level == ARENA else "practice"
        while monotonic() < end:
            self._guard()
            with ExitStack() as stack:
                try:
                    ui = stack.enter_context(open_training(self.session, mode, self.host_pid))
                    scene = ui.host.read("scene.get")[1][0]
                    if previous is None:
                        require(scene["map"] == WORLD and not scene["in_combat"],
                                "请从大世界、历练目录或「告别与焚毁」选择页开始。")
                    if scene["map"] != level or ui.host.epoch == previous:
                        ready = False
                    elif level == ARENA:
                        ready = scene["world_state"] == 7 and scene["in_combat"] is True
                    else:
                        ready = previous is None or (scene["world_state"] == 9 and not scene["in_combat"])
                except TargetRuntimeError as exc:
                    if previous is None or exc.code not in _LOADING:
                        raise
                    ready = False
                if ready:
                    page = ReviewPage(self.session, ui, reserve_energy=self.reserve_energy)
                    page.idle()
                    yield page
                    return
            sleep(.35)
        raise TargetRuntimeError("review_loading", "场景切换超时，请核对游戏当前页面。")

    def _fight(self, page):
        deadline = monotonic() + 12
        while monotonic() < deadline:
            page._check()
            _, rows = _observe(page.host)
            if len(rows) == len(FULL):
                require(rows[0]["map"] == ARENA and assists_off(rows[5].get("game_state")),
                        "进入的副本不匹配，或战斗辅助未关闭。")
                frame = _decode(rows)
                if frame and frame.enemies:
                    break
            sleep(.08)
        else:
            raise TargetRuntimeError("review_fight", "等待首个可用战斗帧超时。")
        self._notify("battle")
        report = run_combat(self.target, self.options, host=page.host, expected_epoch=page.generation,
                            duration_s=600, check=page._check)
        self.result["combat"] = report
        require(report.get("reason") == "outside_fight" and report.get("released") is True
                and report.get("seen") is True and report.get("frames", 0) > 0
                and report.get("health_after", 0) > 0 and not report.get("observe_only")
                and set(report["sent"]) <= {"attack", "ultimate", "parry", "dodge"},
                "未核实本场战斗已正常结束，未领取奖励。", "review_fight")

    def play(self):
        last, previous = None, None
        while True:
            with self._page(WORLD, previous) as page:
                if previous is None:
                    self._notify("review")
                    current = page.open_levels()
                else:
                    # Successful exit takes this dungeon directly back to
                    # its level picker under a fresh world scene epoch.
                    current = page.selection()
                    require(current.remaining == self.result["weekly_before"] - 1,
                            "已看到胜利结算，但周次数变化不符，请核实本场奖励。", "review_receipt")
                    self.result.update(status="completed", weekly_after=current.remaining)
                    last = self.result
                    self.batch["rounds"] += 1
                    self.batch["copies"] += 1
                    self.batch["energy_spent"] += case.COST
                    self.result = {}
                    self._notify("settled")
                reason = None
                if self.batch["copies"] == self.batch["target"]:
                    reason = "completed"
                elif current.remaining == 0:
                    reason = "weekly_limit"
                elif current.balance < case.COST + self.reserve_energy:
                    reason = "insufficient_energy"
                if reason:
                    return dict(self.batch, last=last, reason=reason, weekly_remaining=current.remaining,
                                balance=current.balance, selection_owner=current.owner)
                require_combat_actions(page.host, self.options)
                self.result = dict(group_id=case.PAID_GROUP, category=case.CATEGORY, name=case.PAID_STAGE,
                                   difficulty=self.tier, level_id=case.PAID_GROUP*10+self.tier,
                                   weekly_before=current.remaining, claimed=False)
                self._notify("entrance")
                page.enter(current, self.tier)
                previous = page.generation
            self._notify("loading")
            with self._page(ARENA, previous) as page:
                self._fight(page)
                self._notify("reward")
                page.claim(self.result, self._notify)
                previous = page.generation


def run_review(session, stage, difficulty, target, *, options=None, progress=None, reserve_energy=0):
    require(stage == case.PAID_STAGE, "请选择已支持的重案回顾关卡。", "daily_stage")
    require(type(difficulty) is int and 1 <= difficulty <= len(TIERS), "请选择一阶至六阶。", "daily_difficulty")
    require(type(target) is int and 1 <= target <= case.WEEKLY_MAX, "重案回顾的目标份数为 1 至 3。", "daily_target")
    require(type(reserve_energy) is int and 0 <= reserve_energy < 2**31, "保留精力无效。", "daily_energy")
    require(options is None or isinstance(options, SoloOptions), "战斗设置无效。", "daily_options")
    preset = replace(options or SoloOptions.basic_ultimate_only(), auto_skill=False,
                     auto_interrupt=False, cast_interval_ms=0)
    run = ReviewRun(session, difficulty, target, preset, progress, reserve_energy)
    try:
        return run.play()
    except OperationTimeout:
        raise
    except TargetRuntimeError as exc:
        exc.detail.update(daily_preparation=run.result.copy(), training_progress=run.batch.copy())
        raise
    except (KeyError, IndexError, TypeError, ValueError, OSError, RuntimeError) as exc:
        raise TargetRuntimeError("review_unavailable", "重案回顾的界面或回执无法核实，已停止。",
                                 {"daily_preparation": run.result.copy(), "training_progress": run.batch.copy()}) from exc
