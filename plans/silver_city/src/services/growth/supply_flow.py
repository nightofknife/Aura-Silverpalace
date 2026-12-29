"""Choose one source for the next permitted milestone and verify its receipt."""
from collections import Counter
from dataclasses import dataclass

from .. import case_review_query as case, synthesize_materials as synthesis
from ..convert_materials_query import PRODUCTS as SOLUTIONS, SOURCE as STANDARD
from ..shop_exchange import COIN
from . import resources, reviews, skills
from .hunting import craftable
from .planner import next_step, simulate
from .reader import check


@dataclass(frozen=True)
class Limits:
    max_energy: int = 0
    reserve_energy: int = 0
    max_hunts: int = 12
    claim_rewards: bool = False
    max_coins: int = 0
    max_stamina: int = 0
    coin_source: str = "auto"
    max_reviews: int = 0

    def __post_init__(self):
        check(all(type(n) is int and 0 <= n < 2**31 for n in (self.max_energy, self.reserve_energy)),
              "精力预算和保留精力须为非负整数")
        check(type(self.max_hunts) is int and 0 <= self.max_hunts <= 145, "狩猎组数须为 0 至 145")
        check(type(self.claim_rewards) is bool, "领奖开关无效")
        check(type(self.max_reviews) is int and 0 <= self.max_reviews <= case.WEEKLY_MAX, "重案回顾次数须为 0 至 3")


def _deficit(role, stock, cat):
    if role.level == role.cap:
        return dict(Counter(cat.recipes[role.template, role.stage]) - stock), 0
    xp, fee = cat.levels[role.rarity, role.level]
    books = sum(stock[k]*v for k, v in cat.books.items())
    return dict(Counter({cat.currency: fee}) - stock), max(0, xp - role.xp - books)


def _recipe(targets, stock):
    # Forecast only. ComposeUI independently checks unlocked recipes in the game.
    recipes = {k: synthesis.Recipe(synthesis.recipe_id(k), k, 3, 0)
               for k in synthesis.PRODUCTS}
    steps, costs = synthesis.plan(targets, stock, recipes)
    delta = Counter()
    for recipe, count in steps:
        delta.subtract(recipe.cost(count))
        delta[recipe.product] += count
    return costs, delta


def _shop_items(gap, xp, stock):
    order = {}
    for item, amount in gap.items():
        if item in synthesis.MONSTER_MATERIALS:
            # Tier 4 is never sold. Buy only missing ingredients, counting
            # every craftable intermediate already in this account's inventory.
            if item >= 14050001:
                item -= 10000
                amount = 3*amount - stock[item]
            amount -= craftable(item, stock)
        if amount > 0:
            order[item] = amount
    if xp:
        large, small = divmod((xp+4999)//5000, 2)
        if large:
            order[11201003] = large
        if small:
            order[11201002] = small
    return order


class AutoSupply:
    def __init__(self, limits):
        self.limits = limits
        self.coins = self.stamina = self.energy = self.hunts = self.reviews = 0
        self.attempted_rewards = False
        self.exhausted = set()
        self.visited = set()
        self.history = []
        self.purchases = []

    def choose(self, goals, state, cat, *, forecast=False, skill_goals=None):
        """Finish the higher priority character first, including acquiring shortages."""
        stock = Counter(state.stock)
        for cid, target in goals:
            role = state.roles[cid]
            desired = (skill_goals or {}).get(cid)
            if forecast:
                role, _, reason = simulate(role, target, stock, state.world, cat, desired)
            else:
                step, reason = next_step(role, target, stock, state.world, cat, desired)
                if step:
                    return None  # This is the first step in the ordinary upgrade queue.
            if reason in ("complete", "book_size", "world_level", "skill_gate"):
                continue
            if reason == "skill_materials":
                request = self._skill_source(role, desired, stock, cat)
            else:
                missing, xp = _deficit(role, stock, cat)
                request = self._source(missing, xp, stock)
            if request:
                source, params = request
                action = dict(role=cid, source=source, params=params)
                if reason == "skill_materials" and source == "farm_dungeon_materials":
                    action["skill_targets"] = desired
                return action
        return None

    def _skill_source(self, role, desired, stock, cat):
        if self.limits.claim_rewards and not self.attempted_rewards:
            return "daily_rewards", {}
        _, cost, _ = skills.next_skill(role, desired, cat)
        gap = dict(Counter(cost) - stock)
        rare = gap.keys() & skills.SPECIAL
        if rare:
            if (rare == {reviews.ITEM} and self.reviews < self.limits.max_reviews
                    and self.energy + case.COST <= self.limits.max_energy
                    and ("farm_case_review", reviews.ITEM) not in self.exhausted):
                return "farm_case_review", dict(targets={reviews.ITEM: gap[reviews.ITEM]}, max_reviews=1,
                                                 budget={resources.ENERGY: case.COST},
                                                 reserve_energy=self.limits.reserve_energy)
            return None
        if 1 in gap:
            return self._source({1: gap[1]}, 0, stock)
        check(len(gap) == 1 and gap.keys() <= skills.SKILL_BOOKS, "未识别的技能材料")
        item, = gap
        batch = skills.workshop(role, desired, stock, cat)
        base = item - item % 1000 + 1
        # Only claim one copy per replan. All tiers of this family share the
        # same dungeon. A lower-tier drop can still complete the recipe.
        if batch["shortfall"] and self._can_train(base):
            return "farm_dungeon_materials", self._training(targets={base: batch["shortfall"]},
                                                           discover=base not in self.visited)
        if batch["convert"]:
            targets = batch["convert"]
            return "convert_materials", dict(targets=targets, budget={skills.STORY: sum(targets.values())})
        if batch["craft"].get(item):
            targets = {item: batch["craft"][item]}
            costs, _ = _recipe(targets, stock)
            return "synthesize_materials", dict(targets=targets, budget=costs)
        if (self.coins < self.limits.max_coins and ("shop_exchange", skills.STORY) not in self.exhausted
                and batch["shortfall"]):
            return "shop_exchange", dict(targets={skills.STORY: batch["shortfall"]},
                                         budget={COIN: self.limits.max_coins-self.coins},
                                         max_stamina=self.limits.max_stamina-self.stamina,
                                         coin_source=self.limits.coin_source)
        return None

    def _source(self, gap, xp, stock):
        lim = self.limits
        if lim.claim_rewards and not self.attempted_rewards:
            return "daily_rewards", {}
        options = []
        for item, need in gap.items():
            if item in synthesis.MONSTER_MATERIALS:
                if craftable(item, stock) >= need:
                    costs, _ = _recipe({item: need}, stock)
                    options.append((2, "synthesize_materials", dict(targets={item: need}, budget=costs)))
                    continue
                if self.hunts < lim.max_hunts and ("hunt_materials", item % 10000) not in self.exhausted:
                    options.append((1, "hunt_materials", dict(targets={item: need},
                                    max_hunts=lim.max_hunts-self.hunts, accept_ingredients=True)))
                    continue
            elif item in resources.PICKUPS:
                if ("collect_materials", item) not in self.exhausted:
                    options.append((0, "collect_materials", dict(targets={item: need})))
                    continue
            elif item in resources.DUNGEONS:
                if item in SOLUTIONS and stock[STANDARD]:
                    n = min(stock[STANDARD], need)
                    if n == need or self._can_train(item) or self.coins < lim.max_coins:
                        options.append((2, "convert_materials", dict(targets={item: n}, budget={STANDARD: n})))
                        continue
                if self._can_train(item):
                    # Farming the solution or XP may also award the missing currency.
                    options.append((4 if item == 1 else 3, "farm_dungeon_materials",
                                    self._training(targets={item: need})))
                    continue
            else:
                return None
            if self.coins >= lim.max_coins or ("shop_exchange", item) in self.exhausted:
                return None  # Some other part of this milestone cannot be supplied.
        if xp and self._can_train("xp"):
            options.append((3, "farm_dungeon_materials", self._training(target_xp=xp)))
        elif xp and (self.coins >= lim.max_coins or ("shop_exchange", "xp") in self.exhausted):
            return None
        if options:
            _, source, params = min(options, key=lambda row: row[0])
            return source, params
        order = _shop_items(gap, xp, stock)
        if order and self.coins < lim.max_coins:
            return "shop_exchange", dict(targets=order, budget={COIN: lim.max_coins-self.coins},
                                         max_stamina=lim.max_stamina-self.stamina, coin_source=lim.coin_source)
        return None

    def _can_train(self, item):
        return (self.energy + resources.PRICE <= self.limits.max_energy
                and ("farm_dungeon_materials", item) not in self.exhausted)

    def _training(self, **target):
        return dict(**target, budget={resources.ENERGY: resources.PRICE}, reserve_energy=self.limits.reserve_energy)

    def execute(self, config, reader, state, request, store, *, on_resource=None):
        source, params = request["source"], request["params"]
        check(reader.snapshot() == state, "补料前角色或库存发生变化，停止执行")
        # The individual menus protect their own transactions. This also
        # covers a process exit after a paid training round but before replanning.
        store.update(pending=dict(supply=request, before=state.stock, energy_spent=self.energy, reviews=self.reviews,
                                  coins_spent=self.coins, stamina_spent=self.stamina))
        events = {"on_resource": on_resource} if on_resource and source in resources.SOURCES else {}
        result = resources.run_resource_task(config, source, reader=reader, preview=False, **params, **events)
        check(result.get("returned_to_world") is True and not result.get("pending")
              and result.get("status") in ("completed", "partial", "blocked"),
              f"未确认 {source} 的结算或大世界状态。{result.get('reason')}")
        resources._world(reader)
        after = reader.snapshot()
        check(after.account == state.account and after.roles == state.roles
              and after.stock.keys() == state.stock.keys(), "补料后账号、角色或库存范围已变化")
        gained = resources.amounts(result["gained"])
        spent = resources.amounts(result["spent"])
        status, reason = result["status"], result["reason"]
        targets = params.get("targets", {})
        delta = Counter(after.stock)
        delta.subtract(state.stock)
        expected = Counter(gained)
        if source in ("synthesize_materials", "convert_materials"):
            check(status == "completed" and gained == targets and spent == params["budget"],
                  f"加工未完整确认，已停止。{reason}")
            if source == "synthesize_materials":
                _, expected = _recipe(targets, Counter(state.stock))
            else:
                expected.subtract(spent)
        elif source == "shop_exchange":
            check(status != "partial" and set(spent) <= {COIN}
                  and (status == "blocked" and not spent and not gained
                       or status == "completed" and spent.get(COIN, 0) > 0
                       and all(gained.get(k, 0) >= v for k, v in targets.items())), "商店扣费或商品未确认")
            funding = result.get("funding", {})
            earned, stamina = funding.get("gained", 0), funding.get("stamina_spent", 0)
            check(all(type(n) is int and n >= 0 for n in (earned, stamina)), "补币结果异常")
            self.coins += spent.get(COIN, 0)
            self.stamina += stamina
            expected[COIN] += earned - spent.get(COIN, 0)
            self.purchases.append(result)
        elif source == "farm_case_review":
            rounds = result["details"]["rounds"]
            check(reason != "pending" and ((not spent and not gained and not rounds and status == "blocked")
                  or (spent == {resources.ENERGY: case.COST} and len(rounds) == 1
                      and rounds[0]["group_id"] == case.PAID_GROUP
                      and 0 <= rounds[0]["weekly_after"] == rounds[0]["weekly_before"]-1 < case.WEEKLY_MAX
                      and rounds[0]["gained"] == gained.get(reviews.ITEM, 0))), "重案回顾结算未核实")
            self.energy += spent.get(resources.ENERGY, 0)
            self.reviews += len(rounds)
            if not gained.get(reviews.ITEM) or rounds[0]["weekly_after"] == 0:
                self.exhausted.add((source, reviews.ITEM))
        elif source == "farm_dungeon_materials":
            check(reason != "pending" and (spent == {resources.ENERGY: resources.PRICE}
                  or not spent and (status == "blocked" or reason == "replan_after_travel")),
                  f"历练扣费或领奖未确认。{reason}")
            self.energy += spent.get(resources.ENERGY, 0)
        else:
            check(not spent, "免费资源出现未知扣费")
            if source == "daily_rewards":
                self.attempted_rewards = True
            if source == "hunt_materials":
                self.hunts += len(result["details"]["receipts"])
        check(delta == expected, f"{source} 回执与实际库存变化不符，停止执行")
        check(self.energy <= self.limits.max_energy and self.reviews <= self.limits.max_reviews
              and self.coins <= self.limits.max_coins
              and self.stamina <= self.limits.max_stamina and self.hunts <= self.limits.max_hunts, "补料超过预算")
        if source == "farm_dungeon_materials":
            key = next(iter(targets), "xp")
            advanced = (any(k in reader.catalog.books for k in gained) if key == "xp" else key in gained)
            if key in skills.BASE_BOOKS and request.get("skill_targets"):
                # Higher-tier rewards help only when a remaining rank can use
                # them. Do not stop a useful run or farm an unusable tier.
                balance = skills.workshop(after.roles[request["role"]], request["skill_targets"],
                                          after.stock, reader.catalog)
                advanced = advanced or balance["shortfall"] < targets[key]
            if result.get("details", {}).get("entrance"):
                self.visited.add(key)
            if not advanced and reason != "replan_after_travel":
                self.exhausted.add((source, key))
        elif source == "shop_exchange" and status == "blocked":
            # One failed quote must not cause repeated purchases or funding games.
            self.exhausted.update((source, k) for k in state.stock)
            self.exhausted.add((source, "xp"))
        elif source in ("collect_materials", "hunt_materials"):
            for item, n in targets.items():
                if gained.get(item, 0) < n and reason != "ingredients_ready":
                    self.exhausted.add((source, item % 10000 if source == "hunt_materials" else item))
        if source == "hunt_materials" and reason == "ingredients_ready":
            check(all(gained.get(k, 0) + craftable(k, after.stock) >= n for k, n in targets.items()),
                  "狩猎后未凑齐合成原料")
        self.history.append(dict(role=request["role"], source=source, targets=targets,
                                 target_xp=params.get("target_xp", 0), status=status, reason=reason,
                                 gained=gained, spent=spent, hunts=result.get("details", {}).get("receipts", []),
                                 entrance=result.get("details", {}).get("entrance"),
                                 rounds=result.get("details", {}).get("rounds", [])))
        store.update(pending=None, last_supply=self.history[-1])
        return after
