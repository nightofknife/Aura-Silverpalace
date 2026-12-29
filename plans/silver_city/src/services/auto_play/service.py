"""Execute one verified decision at a time. Waiting never owns the game mutex."""
from copy import copy
from dataclasses import asdict
from time import monotonic, sleep

from packages.aura_core.scheduler.operation_scope import current_operation_scope
from .....aura_base.src.platform.contracts import TargetRuntimeError
from ..background_window import SilverCityWindow
from ..growth import service as manual
from ..growth.planner import validate
from ..growth.reader import Reader, ReadUnavailable, check
from ..growth.resources import _world, PRICE
from ..material_collection import NAMES
from ..runtime_paths import cache_dir
from .activities import Activities
from .arcade import LABELS
from .growth import Growth
from .journal import Journal, empty_totals, evidence
from .options import Options
from .planner import Planner, World, describe

REASONS = {"locked": "关卡未开放", "lost": "本局未通过", "cost_changed": "费用发生变化",
           "reward_unavailable": "本局未获奖励", "unfinished": "已有存档，请手动继续",
           "insufficient_stamina": "行程不足", "count_reached": "已领取"}


def checkpoint():
    scope = current_operation_scope()
    if scope:
        scope.checkpoint()


def wait_for_check():
    end = monotonic() + 30
    while (remaining := end-monotonic()) > 0:
        checkpoint()
        sleep(min(.25, remaining))


def pending_tasks(account):
    result = []
    if manual.Store(manual.DEFAULT_DIR, account).data["pending"] is not None:
        result.append("角色养成")
    for key, name in (("convert_materials", "转化"), ("synthesize_materials", "合成"), ("shop_exchange", "商店")):
        if (cache_dir(key)/f"{account}.json").exists():
            result.append(name)
    return result


def wake(old, new, options):
    """Ignore sub-price regeneration ticks and small passive income changes."""
    a, b = old.status, new.status
    if (old.account != new.account or old.access != new.access or old.ready != new.ready
            or any(a[k] != b[k] for k in ("daily", "battle_pass", "dispatch", "coins", "securities"))
            or evidence(a) != evidence(b)):
        return True
    if (max(0, new.energy-options.reserve_energy)//PRICE >
            max(0, old.energy-options.reserve_energy)//PRICE):
        return True
    if b["stamina"] > a["stamina"] and options.games != "off" and b["stamina"] >= 4:
        return True
    if options.buy_property and b["income"]:
        return any(h["currency"] == 6 and h["state"] == "funds" and
                   h["price"] <= b["securities"]+b.get("pending_securities", 0)
                   for h in b["houses"].values())
    return False


class Run:
    def __init__(self, config, reader, journal, *, progress=None, guard=None):
        self.config, self.reader, self.journal = config, reader, journal
        self.progress, self.guard = progress, guard
        self.activities = Activities(reader, before=journal.intent, confirmed=journal.confirm)
        self.growth = self._growth()
        self.rounds = self.spent = 0
        self.active = None

    def _growth(self):
        growth = Growth(self.config, self.reader, on_paid=self._paid, on_resource=self._resource)
        growth.on_settled = self._settled
        return growth

    def _paid(self, amount):
        check(amount in (PRICE, PRICE * 2), "历练实际消耗不符。")
        index = 1 + sum(r["action"] == "training" for r in self.journal.pending["receipts"])
        self.journal.confirm(dict(action="training", round=index, energy_spent=amount))
        self.rounds += 1
        self.spent += amount

    def _settled(self, row):
        pending = self.journal.pending
        gains = row["gained"]
        receipt = dict(action=pending["step"], **row)
        receipt["energy_spent"] = 0  # already durable at the payment screen
        if pending["step"] == "stock":
            cat = self.reader.catalog
            receipt.update(xp=sum(gains.get(k, 0)*v for k, v in cat.books.items()),
                           money=gains.get(cat.currency, 0))
        self.journal.confirm(receipt)
        checkpoint()
        if self.guard:
            self.guard()

    def _resource(self, kind, row, context):
        checkpoint()
        if not self.progress or not self.active:
            return
        mode, world, planner, step = self.active
        if kind == "training":
            label = {"planning": "规划路线", "travel": "前往入口", "entrance": "确认入口",
                     "battle": "战斗中", "reward": "核对奖励", "paid": "已扣费", "settled": "已核对入库"}
            phase = row["phase"]
            if phase == "paid" and type(row.get("energy_after")) is int:
                world.energy = row["energy_after"]
                if planner.energy_left is not None:
                    planner.energy_left -= row["round_energy_spent"]
            message = f"{context} 第 {row['round']} 场 × {row['multiplier']} · {label.get(phase, phase)}"
        elif kind == "materials":
            label = {"start": "检查采集点", "planning": "规划路线", "predicting": "检查可达性",
                     "walking": "前往采集点", "grabbing": "吸取高处材料", "credited": "已入库",
                     "checked": "复核采集点", "finished": "采集结束"}
            status = "、".join(f"{k} {v['gained']}/{v['target']}" for k, v in row["materials"].items())
            point = NAMES.get(row.get("item"), "")
            stage = label.get(row["stage"], "采集")
            if row.get("reason") == "prediction_deferred":
                stage = "先尝试其他点，仍有缺口再复查"
            message = f"{stage}{' · ' + point if point else ''} · {status}"
            planner.collected = dict(planner.collected)
            for item, name in NAMES.items():
                if name in row["materials"]:
                    planner.collected[item] = self.collection_start.get(item, 0) + row["materials"][name]["gained"]
        else:
            return
        self._send(mode, world, planner, "running", message, step=step)

    def read(self):
        # A transition may have delivered a receipt before the next snapshot is available.
        # Retry the whole read, never the operation that produced it.
        for delay in (.25, .75, None):
            try:
                return self._read_once()
            except ReadUnavailable:
                if delay is None:
                    raise
                checkpoint()
                self.reader.verify()
                sleep(delay)

    def _read_once(self):
        checkpoint()
        if self.guard:
            self.guard()
        state = self.reader.snapshot()
        check(state.account == self.journal.data["account"], "账号已变更，停止自动玩游戏。")
        energy, access = self.growth.availability()
        status = self.activities.status()
        if self.journal.project_day(status):
            # A single transient drop while data loads cannot refill today's counters.
            observed = self.activities.status()
            check(evidence(observed) == evidence(status), "每日进度正在变化，请稍后重新检查。")
            status = observed
        return World(state, energy, access, status)

    def _observe(self, world):
        self.journal.observe(world.status, verified_reset=True)

    def details(self, mode, world, planner, phase, message, *, forecast=False, step=""):
        day_changed = self.journal.project_day(world.status)
        totals = empty_totals() if day_changed else self.journal.totals
        lines, roles = describe(world, self.reader.catalog, planner, totals, forecast=forecast)
        if self.rounds:
            lines.insert(0, f"本次历练 {self.rounds} 场 {self.spent//PRICE} 份 · 已用 {self.spent} 精力")
        incomplete = planner.finished(world, totals) if phase in ("finished", "waiting") else []
        lines.extend(incomplete)
        lines.append("按游戏活跃进度识别换日，未确认前沿用已有记录")
        return dict(mode=mode, phase=phase, step=step, message=message, summary="\n".join(lines),
                    goals=roles, blocked=list(planner.blocked.values())+incomplete,
                    pending=bool(self.journal.pending), complete=phase in ("finished","waiting") and not incomplete,
                    training_rounds=self.rounds, training_copies=self.spent//PRICE, run_energy_spent=self.spent,
                    game_day=self.journal.data["epoch"]+int(day_changed), **world.balances(), **totals,
                    **planner.projection(world))

    def _send(self, *args, **kwargs):
        if self.progress:
            self.progress(self.details(*args, **kwargs))

    def _act(self, choice, options):
        params, journal = choice.params, self.journal
        if choice.step == "rewards":
            try:
                report = self.activities.rewards(params)
            except TargetRuntimeError as exc:
                if (exc.code != "rewards_deferred" or exc.detail.get("submitted") is not False or
                        exc.detail.get("returned_to_world") is not True or exc.detail.get("group") not in params
                        or journal.pending["intent"] or journal.pending["receipts"]):
                    raise
                return dict(message=f"{choice.reason}入口暂不可用，已确认未提交，暂缓本项", deferred=True)
            count = sum(len(g["receipts"]) for g in report["groups"].values())
            journal.confirm(dict(action="rewards", count=count))
            return dict(message=report["message"])
        if choice.step in LABELS:
            result = self.activities.play(params.game, params.stage, params.cost, params.copies)
            claims = result["claims"]
            check(claims in (0, 1) and result["stamina_spent"] == claims*params.cost, "小游戏结算异常。")
            if claims:
                journal.confirm(dict(action=params.game, stamina_spent=params.cost, copies=params.copies))
            result["message"] = LABELS[choice.step] + " · " + REASONS.get(result["reason"], result["reason"])
            return result
        before = self.spent
        result = self.growth.execute(params, reserve_energy=options.reserve_energy)
        spent = result["energy_spent"]
        check(spent == self.spent-before and 0 <= spent <= params["cost"] and
              (spent or not params["cost"] or result["blocked"] or result.get("reapproach")), "历练费用与逐场扣费或计划不符。")
        if "rounds" in result:
            check(result["rounds"] == sum(r["action"] == choice.step for r in journal.pending["receipts"]),
                  "历练结算场次不符。")
            return result
        gained = result.get("gained", {})
        row = dict(action=choice.step, source=params["source"], energy_spent=0, gained=gained)
        if choice.step == "stock":
            cat = self.reader.catalog
            row.update(xp=sum(gained.get(k, 0)*v for k, v in cat.books.items()),
                       money=gained.get(cat.currency, 0))
        journal.confirm(row)
        return result

    def execute_round(self, mode, options, world, previous=None, *, remaining_budget=None):
        journal = self.journal
        epoch = journal.data["epoch"]
        self._observe(world)
        if epoch != journal.data["epoch"]:
            previous = None
            self.growth = self._growth()
        planner = Planner(options, self.growth, previous.arcade if previous else None)
        if mode == "execute":
            # One-shot mode cannot turn into a day-long session when long
            # games regenerate enough points for another round.
            planner.energy_left, planner.stamina_left = planner.budgets(world)
            if remaining_budget is not None:
                planner.energy_left = min(planner.energy_left, remaining_budget[0])
                planner.stamina_left = min(planner.stamina_left, remaining_budget[1])
        if previous:
            planner.blocked.update({k: v for k, v in previous.blocked.items() if k in LABELS})
        _world(self.reader)
        for _ in range(4096):
            checkpoint()
            if mode == "continuous":
                planner.daily_limits(journal.totals)
            choice = planner.decide(world, journal.totals)
            if choice is None:
                return world, planner
            if planner.after_coffee and choice.step == "rewards":
                # Wait for the freshly rebuilt HUD before trying its shortcuts.
                # Re-read ownership, funds and reward flags after the wait.
                for _ in range(24):
                    checkpoint()
                    sleep(.25)
                _world(self.reader)
                world = self.read()
                planner.after_coffee = False
                continue
            self._send(mode, world, planner, "starting", choice.reason, step=choice.step)
            checkpoint()
            if self.guard:
                self.guard()
            _world(self.reader)
            check(not pending_tasks(world.account.account), "其他任务有未核对的消耗。")
            journal.begin(choice.step, choice.reason, world.balances())
            self._send(mode, world, planner, "submitting", choice.reason, step=choice.step)
            # Per-fight progress gets its own balance. The planner debits the batch only once.
            self.active = mode, copy(world), copy(planner), choice.step
            self.collection_start = planner.collected.copy()
            try:
                result = self._act(choice, options)
            finally:
                self.active = None
            _world(self.reader)
            after = self.read()
            planner.observe(choice, result, world, after)
            epoch = journal.data["epoch"]
            self._observe(after)
            journal.finish(result["message"])
            if epoch != journal.data["epoch"]:
                self.growth = self._growth()
                limits = planner.energy_left, planner.stamina_left
                collected = planner.collected
                planner = Planner(options, self.growth)
                planner.energy_left, planner.stamina_left = limits
                planner.collected = collected
            world = after
            self._send(mode, world, planner, "verified", result["message"], step=choice.step)
        raise ValueError("已达到单轮安全步数，停止并保留进度。")

    def watch(self, options, world, planner):
        # The caller exited target.operation() before waiting. A different
        # process can run a task while the controller is asleep.
        last_passive_check = monotonic()
        while True:
            self._send("continuous", world, planner, "waiting", "本轮结束，等待资源恢复或新奖励")
            wait_for_check()
            checkpoint()
            try:
                with self.reader.target.operation():
                    old = self.journal
                    restored = Journal(world.account.account, old.path.parent)
                    check(restored.token() == old.token(), "托管记录已由其他任务更新，请重新读取。")
                    new = self.read()
                    collect_income = new.status["income"] and monotonic()-last_passive_check >= 1800
                    if not collect_income and not wake(world, new, options):
                        world = new
                        continue
                    check(not pending_tasks(world.account.account), "其他任务有未核对的消耗，持续托管已暂停。")
                    self.growth = self._growth()
                    world, planner = self.execute_round("continuous", options, new, planner)
                    last_passive_check = monotonic()
            except TargetRuntimeError as exc:
                if exc.code != "bridge_busy" or self.journal.pending:
                    raise

    def start(self, mode, options, world, *, remaining_budget=None, persist=True):
        validate(options.targets, world.account, self.reader.catalog)
        journal = self.journal
        other = pending_tasks(world.account.account)
        if mode == "reconcile":
            check(journal.pending, "当前没有需要解除的托管记录。")
            journal.finish("玩家已手动核对，仅解除本次自动玩游戏暂停。", manual=True)
            return dict(mode=mode, message="已记录人工核对。请重新读取账号。" +
                        ("另有未核对任务：" + "、".join(other) if other else ""))
        if mode == "plan":
            result = self.details(mode, world, Planner(options, self.growth), "plan",
                                  "已按当前库存规划，尚未消费。", forecast=True)
            result.update(can_reconcile=bool(journal.pending), pending_tasks=other)
            if journal.pending or other:
                result.update(pending=True, message="存在待核对记录，请先检查上次结果。")
            return result
        check(not journal.pending, "上次自动玩游戏结果未确认，请先核对。")
        check(not other, "以下任务仍有待核对记录，请先单独核对：" + "、".join(other))
        if persist or mode == "save":
            journal.save(options)
        if mode == "save":
            return self.details(mode, world, Planner(options, self.growth), "saved",
                                "已为当前账号保存托管设置，未执行任务。")
        world, planner = self.execute_round(mode, options, world, remaining_budget=remaining_budget)
        if mode == "continuous":
            return world, planner
        result = self.details(mode, world, planner, "finished", "本轮可做的事项已完成。")
        if not result["complete"]:
            result["message"] = "本轮结束，部分项目受阻，请查看余额和原因。"
        return result


def run_auto_play(config, mode="plan", *, use_saved=False, confirmed=False, pid=None, progress=None,
                  guard=None, authorize=None, directory=None, remaining_budget=None, persist=True, **settings):
    check(mode in ("inspect", "plan", "save", "execute", "continuous", "reconcile"), "未知托管模式。")
    check(type(confirmed) is bool and type(use_saved) is bool, "运行选项无效。")
    check(mode not in ("execute", "continuous", "reconcile") or confirmed, "请确认自动托管操作。")
    # An interrupted run may be resumed by its caller only after reconciliation.
    # Do not spend points regenerated while the caller was checking the last debit.
    check(remaining_budget is None or mode == "execute" and isinstance(remaining_budget, tuple)
          and len(remaining_budget) == 2 and all(type(n) is int and n >= 0 for n in remaining_budget),
          "续跑需要明确剩余的精力和空闲行程。")
    check(config.provider == "bridge", "自动玩游戏需要连接白银之城。")
    options = Options.read(settings)
    check(not use_saved or options == Options(), "读取已存计划时请勿同时传入新设置。")
    target = SilverCityWindow.create(config.target)
    check(pid is None or target.binding.pid == pid, "游戏进程已变化，请重新读取。")
    with target.operation():
        reader = Reader(target)
        state = reader.snapshot()
        journal = Journal(state.account, directory)
        run = Run(config, reader, journal, progress=progress, guard=guard)
        world = run.read()
        if use_saved or mode == "inspect":
            options = Options.read(journal.data["options"])
        if authorize:
            authorize((reader.pid, reader.hwnd, reader.generation, state.account), world, journal)
        if mode == "inspect":
            store = manual.Store(manual.DEFAULT_DIR, state.account)
            other = pending_tasks(state.account)
            message = f"已读取 {len(state.roles)} 名角色，危情等级 {state.world}。"
            if journal.pending:
                message = f"上次待核对 · {journal.pending['reason']}。已确认 {len(journal.pending['receipts'])} 笔，请检查游戏结果。"
                intent = journal.pending.get("intent")
                if intent:
                    unit = "证券" if intent["currency"] == 6 else "古董币"
                    message += f" 请核对{intent.get('name', '地产')}的产权及 {intent['price']} {unit}扣款。"
            if other:
                message += "请先核对单项任务 " + "、".join(other)
            result = run.details(mode, world, Planner(options, run.growth), "inspect", message)
            return dict(**result, can_reconcile=bool(journal.pending), pending_tasks=other,
                        roles=[dict(id=r.id, name=r.name, level=r.level)
                                         for r in sorted(state.roles.values(), key=lambda r: r.id)],
                        saved=asdict(options), growth_goals=" ".join(f"{a}={b}" for a,b in store.data["goals"]))
        result = run.start(mode, options, world, remaining_budget=remaining_budget, persist=persist)
        if mode != "continuous":
            return result
    return run.watch(options, *result)
