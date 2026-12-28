"""Pure planning over one account snapshot. Counts are integers keyed by game item ID."""
from collections import Counter
from dataclasses import asdict, dataclass, field, replace
from functools import reduce
from math import gcd

from . import skills
from .skills import Skill


@dataclass(frozen=True)
class Role:
    id: int
    name: str
    level: int
    xp: int
    stage: int
    cap: int
    rarity: int
    template: int
    skill_levels: tuple[int, ...] = ()
    skill_bonus: tuple[int, ...] = ()


@dataclass(frozen=True)
class Snapshot:
    account: str
    world: int
    roles: dict[int, Role]
    stock: dict[int, int]


@dataclass(frozen=True)
class Catalog:
    currency: int
    books: dict[int, int]
    names: dict[int, str]
    levels: dict[tuple[int, int], tuple[int, int]]  # (rarity, level) -> XP, money
    caps: tuple[int, ...]
    gates: tuple[int, ...]
    recipes: dict[tuple[int, int], dict[int, int]]  # (template, stage) -> all costs
    auxiliary: tuple[int, ...] = ()
    skills: dict[int, tuple[Skill, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class Step:
    kind: str
    before: Role
    after: Role
    spend: dict[int, int]
    node: int = 0
    skill_name: str = ""
    skill_id: int = 0


def validate(goals, state, catalog):
    seen = set()
    for cid, level in goals:
        if type(cid) is not int or cid not in state.roles or cid in seen:
            raise ValueError(f"目标角色未拥有或重复：{cid}")
        if type(level) is not int or not 1 <= level <= catalog.caps[-1]:
            raise ValueError(f"等级应在 1 至 {catalog.caps[-1]} 之间")
        seen.add(cid)


def requirements(role, target, cat):
    costs = Counter()
    xp = 0
    if target > role.level:
        xp = -role.xp
        for lv in range(role.level, target):
            need, money = cat.levels[role.rarity, lv]
            xp += need
            costs[cat.currency] += money
        for stage in range(role.stage, len(cat.caps) - 1):
            if target > cat.caps[stage]:
                costs.update(cat.recipes[role.template, stage])
    return xp, costs


def pack(books, stock, minimum, maximum):
    """Bounded subset sum by bitset. Minimize excess, then prefer larger books."""
    unit = reduce(gcd, books.values())
    lo = (minimum + unit - 1) // unit
    hi = min(maximum, minimum + max(books.values()) - 1) // unit
    if lo > hi:
        return None
    mask = (1 << (hi + 1)) - 1
    bits, history = 1, []
    for item, value in sorted(books.items(), key=lambda pair: pair[1]):
        weight = value // unit
        left = min(stock[item], hi // weight)
        history.append((item, weight, left, bits))
        size = 1
        while left:
            block = min(size, left)
            bits |= (bits << (block * weight)) & mask
            left -= block
            size *= 2
    options = bits >> lo
    if not options:
        return None
    total = lo + (options & -options).bit_length() - 1
    rest, selected = total, {}
    for item, weight, count, earlier in reversed(history):
        count = min(count, rest // weight)
        while not (earlier >> (rest - count * weight)) & 1:
            count -= 1
        if count:
            selected[item] = count
            rest -= count * weight
    return total * unit, selected


def next_step(role, target, stock, world, cat, skill_targets=None):
    step, reason = _next_level(role, target, stock, world, cat)
    if step or not skill_targets or reason not in ("complete", "world_level"):
        return step, reason
    choice = skills.next_skill(role, skill_targets, cat)
    if choice:
        node, spend, after = choice
        if any(stock[k] < n for k, n in spend.items()):
            return None, "skill_materials"
        skill = cat.skills[role.id][node-1]
        return Step("skill", role, after, spend, node, skill.name, skill.id), None
    if any(n > lv for n, lv in zip(skill_targets, role.skill_levels)):
        return None, "skill_gate"
    return None, reason


def _next_level(role, target, stock, world, cat):
    if role.level >= target:
        return None, "complete"
    if role.level == role.cap:
        if world < cat.gates[role.stage]:
            return None, "world_level"
        spend = cat.recipes[role.template, role.stage]
        if any(stock[k] < n for k, n in spend.items()):
            return None, "materials"
        after = replace(role, stage=role.stage + 1, cap=cat.caps[role.stage + 1])
        return Step("breakthrough", role, after, spend), None

    options = []
    xp, money = -role.xp, 0
    available = sum(stock[k] * n for k, n in cat.books.items())
    reason = "experience"
    for lv in range(role.level, min(role.cap, target)):
        need, cost = cat.levels[role.rarity, lv]
        xp += need
        money += cost
        if money > stock[cat.currency]:
            reason = "currency"
            break
        if xp > available:
            break
        options.append((lv + 1, xp, money))
    for end, xp, money in reversed(options):
        # At the stage cap unused XP may be discarded. Never pass the requested level.
        maximum = available if end == role.cap else xp + cat.levels[role.rarity, end][0] - 1
        combo = pack(cat.books, stock, xp, maximum)
        if combo:
            used, spend = combo
            spend[cat.currency] = money
            after = replace(role, level=end, xp=0 if end == role.cap else used - xp)
            return Step("upgrade", role, after, spend), None
    return None, "book_size" if options else reason


def simulate(role, target, stock, world, cat, skill_targets=None):
    steps = []
    while True:
        step, reason = next_step(role, target, stock, world, cat, skill_targets)
        if not step:
            return role, steps, reason
        steps.append(step)
        stock.subtract(step.spend)
        role = step.after


def plan(goals, state, cat, skill_goals=None):
    """Goals are ordered by priority. Standalone limits never consume shared stock."""
    validate(goals, state, cat)
    stock = Counter(state.stock)
    required, rows, queue = Counter(), [], []
    total_xp = remaining_xp = 0
    actionable = Counter()
    actionable_xp = 0
    for priority, (cid, target) in enumerate(goals, 1):
        role = state.roles[cid]
        desired = (skill_goals or {}).get(cid)
        xp, costs = requirements(role, target, cat)
        costs.update(skills.requirements(role, desired, cat))
        total_xp += xp
        required.update(costs)
        limit, _, _ = simulate(role, cat.caps[-1], Counter(state.stock), state.world, cat)
        reached, steps, reason = simulate(role, target, stock, state.world, cat, desired)
        remaining_xp += requirements(reached, target, cat)[0]
        if reason == "skill_materials":
            actionable.update(skills.next_skill(reached, desired, cat)[1])
        elif reason in ("materials", "experience", "currency"):
            # Next milestone only. Don't request items for stages gated by world progress.
            if reached.level == reached.cap:
                actionable.update(cat.recipes[reached.template, reached.stage])
            else:
                need, cost = cat.levels[role.rarity, reached.level]
                actionable_xp += need - reached.xp
                actionable[cat.currency] += cost
        queue.extend(steps)
        rows.append(dict(priority=priority, id=cid, name=role.name, target=target,
                         level=role.level, standalone_max=limit.level, reachable=reached.level,
                         reason=reason, required_world=cat.gates[reached.stage] if reason == "world_level" else None,
                         xp=xp, items=dict(costs), steps=[asdict(s) for s in steps]))
        if desired:
            rows[-1]["skills"] = skills.describe(role, cat, desired, reached)
            rows[-1]["skill_supply"] = skills.workshop(reached, desired, stock, cat)
    available_xp = sum(state.stock[k] * n for k, n in cat.books.items())
    missing = dict(required - Counter(state.stock))
    remaining_books = sum(stock[k] * n for k, n in cat.books.items())
    report = dict(goals=rows, required=dict(items=dict(required), xp=total_xp), available_xp=available_xp,
                  missing=dict(items=missing, xp=max(0, remaining_xp - remaining_books)),
                  next_missing=dict(items=dict(actionable - stock), xp=max(0, actionable_xp - remaining_books)),
                  reason="complete" if all(r["reason"] == "complete" for r in rows) else "blocked")
    return report, queue
