"""Saved priorities and a single-owner plan / verify / replan loop."""
from collections import Counter
from dataclasses import asdict
import json
from pathlib import Path
import re
from time import monotonic, sleep

from .planner import next_step, plan, simulate, validate
from .coins import validate_funding
from .reader import Reader, check
from .resources import _world, supply_options
from .ui import CharacterUI

DEFAULT_DIR = Path(__file__).resolve().parents[3] / "data/cache/growth"
MODES = ("inspect", "plan", "save", "preview", "execute", "reconcile")


def parse_goals(text):
    if not isinstance(text, str):
        raise ValueError("请按优先级输入 角色ID=目标等级，用空格或逗号分隔")
    goals = []
    for pair in re.split(r"[,，\s]+", text.strip()) if text.strip() else ():
        if not re.fullmatch(r"[1-9][0-9]{0,8}=[1-9][0-9]?", pair):
            raise ValueError(f"目标格式错误 {pair}，示例 1502=20 1501=30")
        goals.append(tuple(map(int, pair.split("="))))
    return goals


class Store:
    """One account per file. A pending confirmation survives crashes and plan edits."""
    def __init__(self, directory, account):
        self.path = Path(directory) / f"{account}.json"
        self.data = dict(version=1, account=account, goals=[], pending=None)
        if self.path.exists():
            self.data = json.loads(self.path.read_text(encoding="utf8"))
            check(isinstance(self.data, dict) and self.data.get("version") == 1
                  and self.data.get("account") == account and "pending" in self.data
                  and isinstance(self.data.get("goals"), list), "养成计划损坏或账号不符")

    def update(self, **changes):
        record = {**self.data, **changes}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf8")
        tmp.replace(self.path)
        self.data = record


def receipt(state, pending):
    expected = pending["step"]["after"]
    if asdict(state.roles[expected["id"]]) != expected:
        return False
    return all(state.stock[int(k)] == n for k, n in pending["balances"].items())


def execute_one(reader, ui, store, state, step):
    ui.prepare(state, step)
    # Never dispatch twice, including after a process crash between click and receipt.
    check(reader.snapshot() == state, "预览期间角色或库存已变化，未确认消耗")
    pending = dict(step=asdict(step), balances={k: n - step.spend.get(k, 0) for k, n in state.stock.items()})
    store.update(pending=pending)
    ui.action(state, step, "confirm")
    until = monotonic() + 10
    while True:
        after = reader.snapshot()
        if receipt(after, pending):
            break
        check(monotonic() < until, "未确认等级、经验、突破和库存变化，已暂停，禁止重复提交")
        sleep(.25)
    store.update(pending=None, last=asdict(step))
    ui.finish(step)
    return reader.snapshot()


def next_purchase(goals, state, cat):
    """Buy only a deficit that can enable an immediate step with current inventory."""
    for cid, target in goals:
        role = state.roles[cid]
        if role.level >= target:
            continue
        stock = Counter(state.stock)
        order = {}
        if role.level == role.cap:
            if state.world < cat.gates[role.stage]:
                continue
            order = dict(Counter(cat.recipes[role.template, role.stage]) - stock)
            if not order or any(14050001 <= k <= 14050005 for k in order):
                continue
        else:
            need, fee = cat.levels[role.rarity, role.level]
            if fee > stock[cat.currency]:
                order[cat.currency] = fee - stock[cat.currency]
            available = sum(stock[k]*xp for k, xp in cat.books.items())
            gap = need - role.xp - available
            if gap > 0:
                # Shop 302 offers the 5k and 10k books. Both cost 120 coins per 1k.
                units = (gap + 4999) // 5000
                if units // 2:
                    order[11201003] = units // 2
                if units % 2:
                    order[11201002] = 1
        stock.update(order)
        if order and next_step(role, target, stock, state.world, cat)[0]:
            return order
    return {}


def run(reader, mode, goals, *, directory=DEFAULT_DIR, notify=None, config=None, max_coins=0,
        max_stamina=0, coin_source="auto"):
    check(mode in MODES, "未知养成模式")
    validate_funding(max_stamina, coin_source)
    check(type(max_coins) is int and 0 <= max_coins < 2**31, "古董币预算无效")
    state = reader.snapshot()
    cat = reader.catalog
    store = Store(directory, state.account)
    if mode == "inspect":
        check(not goals, "查询账号时请勿传入养成目标")
        roles = []
        for role in sorted(state.roles.values(), key=lambda r: r.id):
            end, _, reason = simulate(role, cat.caps[-1], Counter(state.stock), state.world, cat)
            roles.append(dict(**asdict(role), next_xp=cat.levels[role.rarity, role.level][0],
                              needs_breakthrough=role.level == role.cap < cat.caps[-1],
                              standalone_max=end.level, reason=reason))
        return dict(world=state.world, roles=roles,
                    items=cat.names, inventory=state.stock, books=cat.books, currency=cat.currency,
                    saved=store.data["goals"], pending=store.data["pending"])
    if mode == "reconcile":
        check(not goals and store.data["pending"] is not None, "没有待核对的操作")
        # Explicit user reconciliation only. This command sends no UI input.
        matched = receipt(state, store.data["pending"])
        store.update(pending=None, reconciled=store.data["pending"])
        return dict(verified=matched, message="已解除暂停，请重新预览计划")
    if mode == "save":
        check(goals, "保存计划需要至少一个目标")
    if not goals:
        goals = store.data["goals"]
    check(goals, "请先设置角色目标或保存计划")
    validate(goals, state, cat)
    if mode == "execute" and max_coins:
        _world(reader)
    if mode in ("save", "execute"):
        check(not store.data["pending"], "上次消耗结果未确认，请先查看账号并手动核对，再执行 reconcile")
        store.update(goals=goals)
    completed = []
    purchases = []
    coins = stamina = 0
    ui = None
    while True:
        report, queue = plan(goals, state, cat)
        report["resource_requests"] = supply_options(report["next_missing"], state.stock)
        report.update(mode=mode, world=state.world, inventory=state.stock, items=cat.names,
                      books=cat.books, completed=completed, purchases=purchases,
                      coins_spent=coins, stamina_spent=stamina)
        if mode == "execute" and not queue and coins < max_coins:
            from ..shop_exchange import COIN, run_shop_exchange
            targets = next_purchase(goals, state, cat)
            if not targets:
                break
            if ui is not None:
                ui.leave()
                ui = None
            _world(reader)
            check(reader.snapshot() == state, "购买前库存发生变化，请重新规划")
            result = run_shop_exchange(config, targets, preview=False, reader=reader,
                                       budget={COIN: max_coins-coins}, max_stamina=max_stamina-stamina,
                                       coin_source=coin_source)
            purchases.append(result)
            coins += result["spent"].get(COIN, 0)
            stamina += result.get("funding", {}).get("stamina_spent", 0)
            check(result["returned_to_world"] and not result.get("pending"),
                  f"购买结果或界面未确认，请核对后再继续。{result['reason']}")
            after = reader.snapshot()
            check(after.roles == state.roles and coins <= max_coins and stamina <= max_stamina,
                  "角色或购买预算发生变化")
            if result["status"] != "completed":
                report.update(reason=result["reason"], inventory=after.stock, coins_spent=coins, stamina_spent=stamina)
                break
            check(all(after.stock[k]-state.stock[k] >= n for k, n in targets.items())
                  and plan(goals, after, cat)[1], "未核实材料到账或无法推进养成，停止购买")
            state = after
            continue
        if mode not in ("preview", "execute") or not queue:
            break
        if ui is None:
            ui = CharacterUI(reader)
            ui.enter()
        step = queue[0]
        if notify:
            notify(step)
        if mode == "preview":
            ui.prepare(state, step)
            ui.back(state, step)
            check(reader.snapshot() == state, "预览前后状态不一致")
            report["previewed"] = asdict(step)
            break
        check(len(completed) < sum(lv + len(cat.gates) for _, lv in goals), "超过计划步数上限")
        state = execute_one(reader, ui, store, state, step)
        completed.append(asdict(step))
    # Do not dismiss unfamiliar popups or change pages on uncertain outcomes.
    if ui is not None:
        ui.leave()
    return report


def run_growth(config, mode="inspect", goals="", *, notify=None, max_coins=0, max_stamina=0, coin_source="auto"):
    from ..background_window import SilverCityWindow

    check(config.provider == "bridge", "角色养成需要游戏桥接")
    target = SilverCityWindow.create(config.target)
    with target.operation():
        return run(Reader(target), mode, parse_goals(goals), notify=notify, config=config,
                   max_coins=max_coins, max_stamina=max_stamina, coin_source=coin_source)
