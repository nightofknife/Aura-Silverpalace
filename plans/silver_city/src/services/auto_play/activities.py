"""Account-bound rewards, property purchases and single paid arcade rounds."""
from time import monotonic, sleep

from .....aura_base.src.platform.contracts import TargetRuntimeError
from .. import daily_rewards, house_dispatch, house_purchase
from ..combat.live import _host_pid
from ..device_navigation import controlled
from ..public_host import PublicHost
from ..public_navigation import _StandReader, _StandSampler
from ..coffee_modes import CoffeeTask
from ..coffee_workshop import Workshop
from ..growth.coins import Arcade
from ..growth.reader import check
from ..red_vine.modes import FARM, PRICE, ROOMS, RedVineTask


def wait_world_motion(reader):
    """After changing maps confirm the observation channel used by the next dungeon.

    The world HUD can be live while the previous host scene has not yet been
    invalidated. Only read, never start training with that old observation.
    """
    pid = _host_pid()
    until = monotonic() + 45
    while monotonic() < until:
        reader.verify()
        try:
            with PublicHost(reader.pid, pid) as host:
                count = 0
                for state in _StandSampler(_StandReader(host)).stream(hz=20, duration_ms=2200):
                    if state["sample"].get("error"):
                        break
                    count = count+1 if controlled(state) else 0
                    if count >= 5:
                        reader.verify()
                        return
        except TargetRuntimeError as exc:
            if not (exc.code in ("public_host_not_ready", "public_sample_changed", "public_sample_incomplete")
                    or exc.code == "public_host_rejected" and exc.detail.get("reason") == "SCENE_CHANGED"):
                raise
        sleep(.35)
    raise ValueError("退出咖啡后未能核对大世界站姿，已停止。")


class Activities:
    def __init__(self, reader, *, before, confirmed):
        self.reader = reader
        self.before = before
        self.confirmed = confirmed

    def _rewards(self):
        check(self.reader.uid.isascii() and self.reader.uid.isdecimal(), "尚未核对托管账号")
        return daily_rewards.RewardTask(self.reader.target, reader=self.reader,
                                        before_purchase=self.before, after_purchase=self.confirmed)

    def status(self):
        """No menu navigation. An unloaded pass or unknown assignments are not empty."""
        with self.reader.target.operation():
            self.reader.verify()
            task = self._rewards()
            task.verify()
            _, daily = task.read("daily")
            _, battle = task.read("battle_pass", allow_unloaded=True)
            _, income = task.read("property_income")
            _, assignments = house_dispatch.read(task)
            property_state = house_purchase.read(task)
            coins, stamina = Arcade(self.reader).balance()
            self.reader.verify()
            check(coins == property_state["balances"][17], "地产与小游戏古董币余额不一致，请重新检查")
        return dict(stamina=stamina, coins=coins, securities=property_state["balances"][6],
                    houses=property_state["houses"], income=bool(income["pending"]),
                    pending_securities=income["amount"], income_cooldown=income["cooldown"],
                    dispatch=bool(house_dispatch.finished(assignments or {})),
                    dispatch_known=assignments is not None, daily=bool(daily["pending"]),
                    daily_points=daily["points"], daily_claimed=daily["collected"], daily_tiers=daily["claimed"],
                    battle_pass=None if battle.get("unloaded") else bool(battle["pending"]))

    def rewards(self, steps):
        """Never inherit the standalone task's default set of purchases or claims."""
        check(isinstance(steps, dict) and steps, "缺少托管奖励步骤")
        plan = {}
        for group, actions in steps.items():
            check(group in daily_rewards.DEFAULT_STEPS and isinstance(actions, (list, tuple)) and actions
                  and all(a in daily_rewards.DEFAULT_STEPS[group] for a in actions)
                  and len(set(actions)) == len(actions), "托管奖励步骤无效或重复")
            plan[group] = list(actions)
        return self._rewards().run_plan(plan, preview=False)

    def play(self, game, stage, cost, copies=1):
        """The caller owns the journal entry. A debit must be recorded before exiting."""
        check(all(type(x) is int for x in (stage, cost, copies)) and (
            game == "coffee" and 1 <= stage <= 7 and copies == 1 and 1 <= cost <= 20
            or game == "red_vine" and stage in ROOMS and 1 <= copies <= 100 and cost == PRICE * copies
        ), "小游戏关卡、行程预算或份数无效")
        paid = 0

        def record(amount, count=1):
            nonlocal paid
            check(not paid and amount == cost and count == copies, "小游戏扣费重复或与本局预算不一致")
            self.confirmed(dict(action=game, stamina_spent=amount, copies=count))
            paid = amount

        def verify_account():
            # Long rounds outlive the original account observation. Arcade.balance
            # rechecks the bound player UID, in addition to the session generation.
            self.reader.verify()
            check(arcade.balance()[1] >= cost, "领取前空闲行程发生变化，未领取")

        with self.reader.target.operation():
            self.reader.verify()
            arcade = Arcade(self.reader)
            if arcade.balance()[1] < cost:
                return dict(reason="insufficient_stamina", claims=0, stamina_spent=0)
            if game == "red_vine":
                from tools.red_vine_native.runtime import runtime
                runtime()
            # Use the same guarded entry as growth's coin top-up. The parent owns
            # the exit, so neither child can travel away or start another round.
            entry = arcade.enter(game)
            if entry != "ready":
                result = dict(reason=entry, claims=0, stamina_spent=0)
                if entry == "locked":
                    result["unlocked"] = []
                return result

            if game == "coffee":
                task = CoffeeTask(Workshop(self.reader.target, before_claim=verify_account, on_claim=record))
                stats = task.run("自动刷任务", stage=stage, times=1, single_cost=cost, refresh_targets=True)
                observed = dict(unlocked=[i for i, row in enumerate(stats["targets"], 1) if row != "locked"])
                if "cost" in stats or stats["rounds"]:
                    observed["prices"] = {stage: stats.get("cost", cost)}
            else:
                task = RedVineTask(self.reader.target, lambda _: None, skip_short_offer=True,
                                   before_claim=verify_account, on_claim=record)
                stats = task.run(FARM, stage, 1, copies, auto_retry=False, activity_only=True)
                observed = dict(unlocked=stats["unlocked"])
                if stats["offered_copies"] is not None:
                    observed["red_copies"] = stats["offered_copies"]
            check(stats["claims"] == int(bool(paid)) and stats["stamina_spent"] == paid,
                  "小游戏回执与扣费记录不符，请核对后继续")
            # Never close an unknown screen in a finally block.
            arcade.leave()
            self.reader.verify()
            if game == "coffee":
                wait_world_motion(self.reader)
            reason = stats["reason"]
            if game == "coffee" and stats["last"] and not stats["last"]["passed"] and not paid:
                reason = "lost"
            return dict(reason=reason, claims=stats["claims"], stamina_spent=paid,
                        copies=copies if paid else 0, **observed)
