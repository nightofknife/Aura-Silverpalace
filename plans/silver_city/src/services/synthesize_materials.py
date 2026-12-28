"""Plan net inventory increases, then check one UI submission at a time."""
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
from time import monotonic, sleep

from .growth.reader import Reader, check
from .growth.skills import BASE_BOOKS, SKILL_BOOKS


MONSTER_MATERIALS = {14000000 + tier * 10000 + kind for tier in range(2, 6) for kind in range(1, 6)}
MATERIALS = MONSTER_MATERIALS | SKILL_BOOKS
PRODUCTS = {item for item in MONSTER_MATERIALS if item >= 14030000} | (SKILL_BOOKS - BASE_BOOKS)
DEFAULT_DIR = Path(__file__).resolve().parents[2] / "data/cache/synthesize_materials"


def recipe_id(product):
    check(product in PRODUCTS, "未知合成目标")
    if product in SKILL_BOOKS:
        return 22 + (product // 1000 - 11401)*3 + product % 1000 - 2
    return 40 + (product % 10000 - 1)*3 + product // 10000 - 1403


def ingredient(product):
    return product - (1 if product in SKILL_BOOKS else 10000)


def _validate(mapping, *, budget=False):
    check(isinstance(mapping, dict) and (budget or mapping), "请用非空字典指定合成目标")
    result = {}
    for key, count in mapping.items():
        if isinstance(key, str) and re.fullmatch(r"[1-9][0-9]{0,8}", key):
            key = int(key)
        check(type(key) is int and key in (MATERIALS | {1} if budget else PRODUCTS),
              "材料编号无效或没有对应合成配方")
        check(key not in result, "物品编号重复")
        check(type(count) is int and (0 if budget else 1) <= count <= (2**31 - 1 if budget else 99999),
              "目标应为不超过 99999 的正整数，预算应为非负整数")
        result[key] = count
    return result


@dataclass(frozen=True)
class Recipe:
    id: int
    product: int
    units: int
    fee: int

    @property
    def source(self):
        return ingredient(self.product)

    def cost(self, n):
        return {self.source: self.units * n, **({1: self.fee * n} if self.fee else {})}


def plan(targets, stock, recipes):
    # Work backwards. A target is a net increase, so its original balance
    # must survive any later use of the same material as an ingredient.
    demand = Counter(targets)
    costs = Counter()
    steps = []
    for item in sorted(PRODUCTS, reverse=True):
        count = demand[item]
        if not count:
            continue
        check(item in recipes, f"配方未解锁或不存在 {item}")
        recipe = recipes[item]
        cost = recipe.cost(count)
        costs.update(cost)
        source = recipe.source
        available = 0 if source in targets else stock[source]
        if source in PRODUCTS:
            demand[source] += max(0, cost[source] - available)
        steps.append((recipe, count))
    return list(reversed(steps)), dict(costs)


def forecast(stock, steps, costs, budget):
    over = {k: n - budget.get(k, 0) for k, n in costs.items() if budget is not None and n > budget.get(k, 0)}
    check(not over, f"超过预算 {over}")
    balances = stock.copy()
    for recipe, count in steps:
        for key, amount in recipe.cost(count).items():
            balances[key] -= amount
            check(balances[key] >= 0, f"库存不足 {key}，缺 {-balances[key]}")
        balances[recipe.product] += count
        check(balances[recipe.product] <= 99999, f"超过材料持有上限 {recipe.product}")


def _result(targets):
    return dict(status="blocked", reason="", gained={}, spent={}, remaining=targets.copy(),
                returned_to_world=False, preview_cost={}, steps=[])


def _run(ui, targets, preview, budget, *, directory=DEFAULT_DIR):
    report = _result(targets)
    entered = pending = False
    spent = Counter()
    try:
        initial = before = ui.inventory()
        account = sha256(ui.reader.uid.encode()).hexdigest()[:20]
        path = directory / f"{account}.json"
        check(not path.exists(), f"上次合成结果待核对，禁止重复提交（{path.name}）")
        ui.enter()
        entered = True
        recipes = ui.recipes()
        steps, costs = plan(targets, initial, recipes)
        report["steps"] = [dict(product=r.product, count=n, cost=r.cost(n)) for r, n in steps]
        report["preview_cost"] = costs
        forecast(initial, steps, costs, budget)
        for recipe, count in steps:
            cost = recipe.cost(count)
            after = before.copy()
            for key, amount in cost.items():
                after[key] -= amount
            after[recipe.product] += count
            ui.prepare(recipe, count, before)
            check(ui.inventory() == before, "预览期间库存发生变化")
            if preview:
                report.update(status="preview", reason="已核对首步预览，未提交合成")
                break
            # Exclusive creation also guards against interrupted runs and a
            # second game process bound to the same account.
            directory.mkdir(parents=True, exist_ok=True)
            with path.open("x", encoding="utf8") as output:
                json.dump(dict(before=before, after=after, recipe=recipe.id, count=count), output)
            pending = True
            ui.confirm(recipe, count, before)
            deadline = monotonic() + 12
            while ui.inventory() != after:
                check(monotonic() < deadline, "未确认全部材料和货币的精确变化")
                sleep(.2)
            spent.update(cost)
            report["spent"] = dict(spent)
            report["gained"] = {k: n - initial[k] for k, n in after.items() if n > initial[k]}
            report["remaining"] = {k: n - report["gained"].get(k, 0) for k, n in targets.items()
                                   if n > report["gained"].get(k, 0)}
            ui.finish(after)
            check(ui.inventory() == after, "合成后库存再次变化")
            path.unlink()
            pending = False
            before = after
        else:
            check(not report["remaining"], "目标材料新增量不足")
            report.update(status="completed", reason="目标材料已入账")
    except (ValueError, RuntimeError, OSError) as exc:
        report.update(status="partial" if spent else "blocked", reason=str(exc))
        if pending:
            report["reason"] += f"，上次合成待核对，禁止重复提交（{path.name}）"
    if not pending and (entered or getattr(getattr(ui, "menu", None), "origin", None) in ("collapsed", "expanded")):
        try:
            ui.leave()
            report["returned_to_world"] = True
        except (ValueError, RuntimeError, OSError) as exc:
            report.update(status="partial" if spent else "blocked", reason=f"{report['reason']}，未确认返回大世界 {exc}")
    return report


def run_synthesize_materials(config, targets, *, preview=True, budget=None, reader=None):
    targets = _validate(targets)
    budget = _validate(budget, budget=True) if budget is not None else None
    check(type(preview) is bool, "预览开关必须为布尔值")
    try:
        check(config.provider == "bridge", "材料合成需要游戏桥接")
        from .background_window import SilverCityWindow
        from .synthesize_materials_query import ComposeUI

        target = reader.target if reader is not None else SilverCityWindow.create(config.target)
        with target.operation():
            return _run(ComposeUI(reader if reader is not None else Reader(target)), targets, preview, budget)
    except (ValueError, RuntimeError, OSError) as exc:
        return {**_result(targets), "reason": str(exc)}
