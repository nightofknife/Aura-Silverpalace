"""Character talent skills. Costs are indexed by purchased ranks, not bonus levels."""
from collections import Counter
from dataclasses import dataclass, replace
import re

STORY = 14300002
SKILL_BOOKS = frozenset(11400000 + family * 1000 + tier for family in range(1, 7) for tier in range(1, 5))
BASE_BOOKS = frozenset(k for k in SKILL_BOOKS if k % 1000 == 1)
SPECIAL = frozenset((11300000, 11300001, 11300002))
SKILL_ITEMS = SKILL_BOOKS | SPECIAL | {STORY}
# Passive first, then the lowest trained rank. Skill and ultimate break ties.
ORDER = (5, 2, 3, 1, 4)


@dataclass(frozen=True)
class Skill:
    id: int
    name: str
    initial: int
    unlock: int
    gates: tuple[int, ...]
    costs: tuple[dict[int, int], ...]

    @property
    def maximum(self):
        return self.initial + len(self.gates)

    def cap(self, role):
        if role.level < self.unlock:
            return self.initial
        return self.initial + sum(g <= role.stage for g in self.gates)


def parse_targets(text, goals):
    """1501=auto, 1501=5 or 1501=4/5/5/4/1. Bare auto covers listed characters."""
    if not isinstance(text, str):
        raise ValueError("技能目标须为文本")
    value = text.strip()
    if not value:
        return {}
    if value == "auto" and goals:
        return {cid: "auto" for cid, _ in goals}
    parsed = {}
    for part in re.split(r"[,，\s]+", value):
        if not re.fullmatch(r"[1-9][0-9]{0,8}=(?:auto|[1-9]|10|(?:(?:[1-9]|10)/){4}[01])", part):
            raise ValueError("请填写 角色ID=auto、角色ID=5 或 角色ID=4/5/5/4/1")
        ident, levels = part.split("=")
        cid = int(ident)
        if cid in parsed:
            raise ValueError("同一角色请只填写一组技能目标")
        if levels == "auto":
            parsed[cid] = "auto"
        elif "/" in levels:
            parsed[cid] = tuple(map(int, levels.split("/")))
        else:
            parsed[cid] = (int(levels),)*4 + (1,)
    return parsed


def resolve_targets(raw, goals, state, cat):
    resolved = {}
    for cid, spec in raw.items():
        if cid not in dict(goals) or cid not in state.roles or cid not in cat.skills:
            raise ValueError(f"请将技能目标角色 {cid} 列入养成计划")
        role = state.roles[cid]
        if len(role.skill_levels) != 5:
            raise ValueError("尚未确认角色手法等级")
        if spec == "auto":
            # Never request a breakthrough just for skills. Follow the level goal
            # and the current world limit, including an already-broken stage.
            stage = role.stage
            while (stage < len(cat.gates) and cat.caps[stage] < dict(goals)[cid]
                   and state.world >= cat.gates[stage]):
                stage += 1
            planned = replace(role, level=max(role.level, min(dict(goals)[cid], cat.caps[stage])), stage=stage)
            spec = [skill.cap(planned) for skill in cat.skills[cid]]
        if (not isinstance(spec, (list, tuple)) or len(spec) != 5
                or any(type(n) is not int or not skill.initial <= n <= skill.maximum
                       for n, skill in zip(spec, cat.skills[cid]))):
            raise ValueError(f"角色 {cid} 的技能目标超出可用范围")
        resolved[cid] = tuple(spec)
    return resolved


def next_skill(role, targets, cat):
    """Return node, cost and next role. Never schedule an attribute node."""
    if not targets:
        return None
    choices = [i for i in ORDER if role.skill_levels[i-1] < targets[i-1]]
    choices.sort(key=lambda i: -1 if i == 5 else role.skill_levels[i-1])
    for node in choices:
        skill = cat.skills[role.id][node-1]
        level = role.skill_levels[node-1]
        if level >= skill.cap(role):
            continue
        levels = list(role.skill_levels)
        levels[node-1] += 1
        return node, skill.costs[level-skill.initial], replace(role, skill_levels=tuple(levels))
    return None


def requirements(role, targets, cat):
    costs = Counter()
    if targets:
        for skill, level, target in zip(cat.skills[role.id], role.skill_levels, targets):
            for cost in skill.costs[level-skill.initial:target-skill.initial]:
                costs.update(cost)
    return costs


def workshop(role, targets, stock, cat):
    """Reserve books in rank order. Don't spend universal items on an incomplete rank."""
    bag = Counter(stock)
    crafted, conversions = Counter(), Counter()
    proposed = role
    affordable = role
    used = 0
    order = []
    while choice := next_skill(proposed, targets, cat):
        node, cost, proposed = choice
        if any(bag[k] < n for k, n in cost.items() if k not in SKILL_BOOKS):
            break
        steps = Counter()
        for k, n in cost.items():
            while k in SKILL_BOOKS and k not in BASE_BOOKS and n > bag[k]:
                shortage = n - bag[k]
                steps[k] += shortage
                bag[k] = 0
                k, n = k-1, shortage*3
            if k in BASE_BOOKS and n > bag[k]:
                needed = n - bag[k]
                used += needed
                if used <= stock.get(STORY, 0):
                    conversions[k] += needed
                bag[k] += needed
            bag[k] -= n
        if used <= stock.get(STORY, 0):
            affordable = proposed
            order.append(node)
            crafted.update(steps)
    return dict(levels=affordable.skill_levels, order=order, convert=dict(conversions), craft=dict(crafted),
                story_required=used, shortfall=max(0, used-stock.get(STORY, 0)))


def describe(role, cat, targets=None, reached=None):
    result = []
    for i, s in enumerate(cat.skills.get(role.id, ())):
        current = role.skill_levels[i]
        row = dict(node=i+1, id=s.id, name=s.name, level=current, bonus=role.skill_bonus[i],
                   maximum=s.maximum, cap=s.cap(role), unlock_level=s.unlock)
        if targets:
            row.update(target=targets[i], reachable=reached.skill_levels[i])
        if current < s.maximum:
            row.update(next_cost=s.costs[current-s.initial], required_stage=s.gates[current-s.initial])
        result.append(row)
    return result
