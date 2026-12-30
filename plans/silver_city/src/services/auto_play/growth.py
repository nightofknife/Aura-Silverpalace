"""Recheck level and supply priorities after each verified fight. Never import saved targets implicitly."""
from collections import Counter
from dataclasses import replace
from functools import partial
from time import sleep

from .....aura_base.src.platform.contracts import TargetRuntimeError
from ..growth import planner, resources, service
from ..growth.reader import check
from ..material_collection import NAMES
from .options import Options
from ..growth.supply_flow import AutoSupply, Limits, SOLUTIONS, STANDARD


TRAIN = "farm_dungeon_materials"
GROUPS = {"xp": 20101, **{item: resources.DUNGEONS[item] for item in (1, *SOLUTIONS)}}
SUPPLY_NAMES = {"collect_materials": "采集", "hunt_materials": "狩猎", "convert_materials": "转化",
                "synthesize_materials": "合成"}


def training_limits(energy, multiplier):
    """Return whole reward copies and the largest allowed claim in this batch."""
    copies = max(0, energy) // resources.PRICE
    return copies, min(copies, multiplier)


class _LevelSupply(AutoSupply):
    """Carry the existing hunt budget and exhausted sources across separate world visits."""

    def __init__(self):
        super().__init__(Limits())
        self.access = {}

    def _can_train(self, item):
        return self.access.get(GROUPS.get(item)) == "ready" and super()._can_train(item)


def _reference(state, cat):
    """Use sums, since the same divisor cancels out of both averages."""
    stage = next((i for i, gate in enumerate(cat.gates) if gate > state.world), len(cat.gates))
    templates = {(role.rarity, role.template): role for role in state.roles.values()}
    xp = money = 0
    for role in templates.values():
        start = replace(role, level=1, xp=0, stage=0, cap=cat.caps[0])
        try:
            points, costs = planner.requirements(start, cat.caps[stage], cat)
        except KeyError:
            # An incomplete reference must not bias reserves towards the templates that did load.
            return 0, 0
        xp += points
        money += costs[cat.currency]
    return xp, money


def _reserves(goals, state, cat, last_group):
    """Allocate inventory once to just the next segment or the next required breakthrough."""
    stock = Counter(state.stock)
    xp = sum(stock[k] * value for k, value in cat.books.items())
    for cid, level in goals:
        role = state.roles[cid]
        if level <= role.level:
            continue
        if role.level == role.cap:
            costs = cat.recipes[role.template, role.stage]
        else:
            points, costs = planner.requirements(role, min(level, role.cap), cat)
            if xp < points:
                yield "xp", cid, f"{role.name} 下一段升级还差 {points - xp} 阅历"
            xp = max(0, xp - points)
        # Prioritize specific drops over incidental currency. Count each universal unit only once.
        for item in (*SOLUTIONS, cat.currency):
            gap = max(0, costs.get(item, 0) - stock[item])
            stock[item] = max(0, stock[item] - costs.get(item, 0))
            if item in SOLUTIONS:
                used = min(gap, stock[STANDARD])
                stock[STANDARD] -= used
                gap -= used
            if gap:
                name = cat.names.get(item) or ("盎司" if item == cat.currency else "突破原液")
                yield item, cid, f"{role.name} 下一阶段还差 {gap} {name}"

    ref_xp, ref_money = _reference(state, cat)
    if not ref_xp or not ref_money:
        xp_first = last_group != GROUPS["xp"]
        why = "缺少完整养成参照，交替储备"
    else:
        difference = xp * ref_money - stock[cat.currency] * ref_xp
        xp_first = difference < 0 or (difference == 0 and last_group != GROUPS[cat.currency])
        why = "两项储备相当" if not difference else ("阅历储备较少" if xp_first else "盎司储备较少")
    first, other = ("xp", cat.currency) if xp_first else (cat.currency, "xp")
    yield first, None, why
    yield other, None, "首选来源暂不可用，改存另一种通用资源"


class Growth:
    def __init__(self, config, reader, *, directory=None, on_resource=None, on_paid=None):
        self.config, self.reader = config, reader
        self.directory = service.DEFAULT_DIR if directory is None else directory
        self.on_resource, self.on_paid = on_resource, on_paid
        self.flow = _LevelSupply()
        self.last_group = None
        self._candidate = None
        self.options = Options()
        self.on_settled = None
        self.reapproached = set()
        self._paid = {}

    def _resource(self, kind, row, context, *, multiplier=0):
        # DailyRun emits "paid" after the exact debit, before leaving the victory screen.
        # The batch counters in that event still describe previous rounds.
        if kind == "training" and row.get("phase") == "paid" and self.on_paid:
            n = row.get("round", 1)
            count = row["multiplier"]
            amount = resources.PRICE * count
            check(type(count) is int and 1 <= count <= multiplier and
                  row.get("round_energy_spent", amount) == amount, "历练领取份数异常")
            if n in self._paid:
                check(self._paid[n] == amount, "重复扣费回报不一致")
            else:
                check(n == len(self._paid)+1, "历练付款场次不连续")
                self._paid[n] = amount
                self.on_paid(amount)
        if self.on_resource:
            self.on_resource(kind, row, context)

    def availability(self):
        energy, access = resources._availability(self.reader, tuple(resources.TRAINING))
        if resources._navigation_files(False):
            access = {gid: "navigation_missing" if value == "ready" else value for gid, value in access.items()}
        return energy, access

    def choose(self, goals, state, energy, access, *, materials=None):
        """Read-only. The available energy already excludes any configured reserve."""
        self._candidate = None
        cat = self.reader.catalog
        planner.validate(goals, state, cat)
        check(type(energy) is int and energy >= 0, "可用精力无效")
        self.flow.limits = replace(self.flow.limits, max_energy=self.flow.energy + energy)
        fixed = self.options.group
        self.flow.access = {fixed: access.get(fixed)} if fixed else access

        def select(kind, cid, source, reason, payload, group=None):
            key = f"{kind}:{cid}:{source}:{group}"
            action = dict(kind=kind, role=cid, source=source, group_id=group,
                          reason=reason, key=key, cost=0)
            if group:
                copies, multiplier = training_limits(energy, self.options.multiplier)
                if not copies:
                    return None
                action.update(cost=copies * resources.PRICE, copies=copies, multiplier=multiplier,
                              reason=f"{reason}，最多 {copies} 份，首场 ×{multiplier}")
            # Only an in-process candidate can authorize the precomputed step. Keep the public
            # description JSON-safe for the workbench and independent from the executable payload.
            self._candidate = (action.copy(), state, payload, tuple(goals))
            return action

        for cid, level in goals:
            role = state.roles[cid]
            step, _ = planner.next_step(role, level, state.stock, state.world, cat)
            if step:
                reason = (f"{role.name} 升至 {step.after.level} 级" if step.kind == "upgrade"
                          else f"{role.name} 突破至 {step.after.cap} 级上限")
                return select(step.kind, cid, step.kind, reason, step)
            request = self.flow.choose([(cid, level)], state, cat)
            if not request:
                continue
            source = request["source"]
            item = next(iter(request["params"].get("targets", {})), "xp")
            if source == TRAIN:
                group = GROUPS[item]
                reason = f"为{role.name}补料，挑战{resources.TRAINING[group].name}"
                return select("supply", cid, source, reason, request, group)
            reason = f"为{role.name}{SUPPLY_NAMES[source]}{cat.names.get(item) or '突破材料'}"
            return select("supply", cid, source, reason, request)

        if energy >= resources.PRICE and fixed and access.get(fixed) == "ready" and (TRAIN, fixed) not in self.flow.exhausted:
            return select("stock", None, TRAIN, f"指定历练{self.options.stage}", fixed, fixed)
        if energy >= resources.PRICE and not fixed:
            for item, cid, why in _reserves(goals, state, cat, self.last_group):
                if self.flow._can_train(item):
                    group = GROUPS[item]
                    reason = f"{why}，挑战{resources.TRAINING[group].name}"
                    return select("stock", cid, TRAIN, reason, item, group)
        wanted = {k: n for k, n in (materials or {}).items()
                  if n > 0 and ("collect_materials", k) not in self.flow.exhausted}
        if wanted:
            reason = "采集" + "、".join(f"{NAMES[k]} × {v}" for k, v in wanted.items())
            request = dict(role=None, source="collect_materials", params=dict(targets=wanted))
            return select("supply", None, request["source"], reason, request)
        return None

    def execute(self, action, *, reserve_energy=0):
        selected = self._candidate
        self._candidate = None
        check(selected and selected[0] == action, "养成步骤已失效，请重新规划")
        check(type(reserve_energy) is int and 0 <= reserve_energy < 2**31, "保留精力无效")
        action, state, payload, goals = selected
        self._paid = {}
        with self.reader.target.operation():
            store = service.Store(self.directory, state.account)
            check(store.data["pending"] is None, "上次养成消耗未确认，请先核对")
            resources._world(self.reader)
            check(self.reader.snapshot() == state, "角色或库存已变化，请重新规划")
            if action["kind"] in ("upgrade", "breakthrough"):
                ui = service._enter_character(self.reader, False)
                service.execute_one(self.reader, ui, store, state, payload)
                service.return_to_world(self.reader, ui)
                return dict(energy_spent=0, blocked=False, message=f"已确认{action['reason']}")

            group = action["group_id"]
            if group:
                energy, access = self.availability()
                if access[group] != "ready" or energy - reserve_energy < resources.PRICE:
                    self._exclude(group)
                    return dict(energy_spent=0, blocked=True, message="关卡或精力已变化，未领取")
                return self._train(store, state, action, goals, access, reserve_energy, energy)
            self.flow.execute(self.config, self.reader, state, payload, store, on_resource=self._resource)
            entry = self.flow.history[-1]
            spent = entry["spent"].get(resources.ENERGY, 0)
            blocked = entry["status"] in ("partial", "blocked") or entry["reason"] == "no_progress"
            message = action["reason"] + ("，本轮暂不可继续" if blocked else "，已核对库存")
            return dict(energy_spent=spent, blocked=blocked, gained=entry["gained"], message=message)

    def _exclude(self, group):
        self.flow.exhausted.add((TRAIN, group))
        self.flow.exhausted.update((TRAIN, item) for item, gid in GROUPS.items() if gid == group)

    def _entrance_failure(self, exc, run, group, energy):
        """Only a known pre-challenge failure can be separated from the settled prefix."""
        if exc.code not in ("daily_prompt", "daily_floor", "daily_range", "daily_route",
                            "daily_control", "dungeon_unconfirmed"):
            return None
        current = exc.detail.get("daily_preparation", {})
        progress = exc.detail.get("training_progress", {})
        settled = run.details.get("rounds", [])
        paid = sum(r["energy_spent"] for r in settled)
        if (exc.detail.get("sample_error") or current.get("group_id") != group
                or current.get("challenge_submitted") is not False
                or current.get("claimed") is not False or "claim_submitted" in current or "pending_expiry" in current
                or progress.get("rounds") != len(settled) or progress.get("energy_spent") != paid
                or progress.get("copies") != paid // resources.PRICE or paid != sum(self._paid.values())):
            return None
        for delay in (0, .3):
            if delay:
                sleep(delay)
            resources._world(self.reader)
            balance, access = self.availability()
            if (balance < energy - paid or access.get(group) != "ready" or self.reader.snapshot() != run.current):
                return None
        retry = group not in self.reapproached
        self.reapproached.add(group)
        if not retry:
            self._exclude(group)
        return dict(rounds=len(settled), copies=paid // resources.PRICE, energy_spent=paid,
                    gained=resources._changes(run.before, run.current), reason=exc.code, reapproach=retry)

    def _train(self, store, state, action, goals, access, reserve, energy):
        group = action["group_id"]
        # The last balance check may shrink a planned batch. Regeneration cannot enlarge it.
        copies, multiplier = training_limits(min(action["cost"], energy - reserve), action["multiplier"])
        budget = copies * resources.PRICE
        run = resources.Supply(self.config, self.reader, TRAIN, {}, 0, False)
        check(run.before == state, "历练前库存已变化，请重新规划")
        run.on_resource = partial(self._resource, multiplier=multiplier)
        request = dict(source=TRAIN, group_id=group, purpose=action["kind"], role=action["role"],
                       budget={resources.ENERGY: budget}, multiplier=multiplier,
                       difficulty=self.options.difficulty or "highest_unlocked")
        store.update(pending=dict(supply=request, before=state.stock, energy_spent=self.flow.energy))
        item = next((k for k, gid in GROUPS.items() if gid == group), None)
        advanced = False

        def settled(row):
            nonlocal advanced
            if self.on_paid:
                check(self._paid.get(row["round"]) == row["energy_spent"], "历练付款与结算不一致")
            if self.on_settled:
                self.on_settled(row)
            self.flow.energy += row["energy_spent"]
            self.last_group = group
            gained = row["gained"]
            advanced = (any(k in gained for k in self.reader.catalog.books) if item == "xp" else
                        item in gained if item is not None else bool(row["rewards"]))
            if not advanced:
                self._exclude(group)
                return False
            remaining = budget - run.spent[resources.ENERGY]
            if remaining < resources.PRICE:
                return False
            # No new menu or navigation. Stop at a change of priority or an affordable upgrade.
            next_action = self.choose(goals, run.current, remaining, access)
            self._candidate = None
            return bool(next_action and next_action["key"] == action["key"])

        try:
            batch = run.train_batch(group, reserve, request["difficulty"], target=copies,
                                    multiplier=multiplier, options=self.options.combat, on_settled=settled)
        except TargetRuntimeError as exc:
            batch = self._entrance_failure(exc, run, group, energy)
            if batch is None:
                raise
        if batch["reason"] == "insufficient_energy":
            self._exclude(group)
        store.update(pending=None, last_supply=dict(**request, **batch))
        stage = resources.TRAINING[group].name
        message = f"{stage} {batch['rounds']} 场 {batch['copies']} 份，已用 {batch['energy_spent']} 精力"
        if "reapproach" in batch:
            message += "。未提交下一场挑战，已复核大世界和库存，" + ("重新定位一次" if batch["reapproach"] else "暂缓此关")
            return dict(**batch, blocked=not batch["reapproach"], message=message)
        if not advanced:
            message += "，未取得目标资源，本轮跳过"
        return dict(**batch, blocked=not advanced, message=message)
