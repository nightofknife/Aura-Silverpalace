"""Decisions for one world visit. All inputs are observations or confirmed receipts."""
from dataclasses import dataclass

from ..growth.planner import plan, Snapshot
from ..daily_preparation_query import PRICE
from ..material_collection import FIELDS, NAMES
from .arcade import Arcade, LABELS
from .growth import GROUPS, training_limits


@dataclass
class World:
    account: Snapshot
    energy: int
    access: dict
    status: dict

    @property
    def ready(self):
        return sorted((h for h in self.status["houses"].values() if h["state"] == "ready"),
                      key=lambda h: (h["currency"], h["price"], h["id"]))

    def balances(self):
        return dict(energy=self.energy, **{k: self.status[k] for k in ("stamina", "coins", "securities")})


@dataclass
class Decision:
    step: str
    reason: str
    params: object


class Planner:
    def __init__(self, options, growth, arcade=None):
        self.options = options
        self.growth = growth
        growth.options = options
        self.collected = {}
        self.deferred = {}
        self.arcade = arcade or Arcade()
        self.attempted = set()
        self.next_game = False
        self.blocked = {}
        self.stalled = None
        self.after_coffee = False
        self.energy_left = self.stamina_left = None

    def daily_limits(self, totals):
        self.collected = {item: totals[f"collected_{field}"] for field, item in FIELDS.items()}
        self.energy_left = self.limit(totals["energy_spent"])

    def limit(self, spent=0):
        caps = [n for n in (self.options.target * PRICE, self.options.max_energy) if n]
        return max(0, min(caps) - spent) if caps else None

    def remaining(self):
        return {k: n-self.collected.get(k, 0) for k, n in self.options.materials.items()
                if self.collected.get(k, 0) < n}

    def budgets(self, world):
        energy = max(0, world.energy-self.options.reserve_energy)
        stamina = world.status["stamina"]
        for limit in (self.energy_left, self.limit()):
            if limit is not None:
                energy = min(energy, limit)
        if self.stamina_left is not None:
            stamina = min(stamina, self.stamina_left)
        return energy, stamina

    def projection(self, world):
        groups = [self.options.group] if self.options.group else GROUPS.values()
        energy = self.budgets(world)[0] if any(world.access.get(g) == "ready" for g in groups) else 0
        copies, multiplier = training_limits(energy, self.options.multiplier)
        return dict(planned_copies=copies, planned_energy=copies * PRICE, planned_multiplier=multiplier,
                    planned_rounds=(copies + multiplier - 1) // multiplier if copies else 0)

    def rewards(self, world, *, closing=False):
        s = world.status
        offer = self.options.buy_property and bool(world.ready)
        # Immediately after a map transition the character can move before
        # the HUD shortcut list has finished binding. Coalesce optional claims
        # with the next visit, but don't postpone an affordable purchase.
        if self.after_coffee and not closing and not offer:
            can_buy = self.options.buy_property and s["income"] and any(
                h["currency"] == 6 and h["state"] == "funds" and
                h["price"] <= s["securities"] + s.get("pending_securities", 0)
                for h in s["houses"].values())
            if not can_buy:
                return {}
        # A collection can unlock the first purchase even if the preflight list was empty.
        collect = [k for k in ("income", "dispatch") if s[k] and k not in self.attempted]
        result = {}
        if self.options.buy_property and (offer or collect):
            collect.append("buy_property")
        if collect:
            result["property_income"] = collect
        if s["daily"] and "daily" not in self.attempted:
            result["daily"] = ["mission", "tier"]
        # Coffee changes maps. The pass model is unloaded after that transition
        # and querying it by opening a fresh menu after every cup is both slow
        # and prone to racing the HUD's newly realized shortcut entries.
        if (s["battle_pass"] or closing and s["battle_pass"] is None) and "battle_pass" not in self.attempted:
            result["battle_pass"] = ["events", "levels"]
        # Isolate menus. A claim from one group must never be replayed if another menu is slow.
        for group, actions in result.items():
            if not self.deferred.get(group):
                return {group: actions}
        if closing:
            for group, actions in result.items():
                if self.deferred.get(group) == 1:
                    return {group: actions}
        return {}

    def candidates(self, world, totals):
        energy, stamina = self.budgets(world)
        action = self.growth.choose(self.options.targets, world.account, energy, world.access,
                                    materials=self.remaining())
        if action and self.stalled == (action["key"], world.account, world.energy):
            action = None
        game = self.arcade.choose(stamina, self.options, totals)
        steps = self.rewards(world, closing=not action and not game)
        return steps, action, game

    def decide(self, world, totals):
        steps, action, game = self.candidates(world, totals)
        if steps:
            labels = {"income": "收取地产收益", "dispatch": "领取并续派", "buy_property": "购入可买地产",
                      "daily": "日常活跃", "battle_pass": "侦探行令"}
            keys = steps.get("property_income", []) + [g for g in steps if g != "property_income"]
            return Decision("rewards", "、".join(labels[k] for k in keys), steps)
        # Prefer a ready upgrade. Interleave expeditions with games so neither
        # budget sits untouched for a whole long farming run.
        if action and (not game or action["kind"] in ("upgrade", "breakthrough") or not self.next_game):
            return Decision(action["kind"], action["reason"], action)
        if game:
            return Decision(game.game, game.reason, game)
        return None

    def settle_rewards(self, steps, world, after):
        if "buy_property" in steps.get("property_income", ()) and after.ready and world.ready == after.ready:
            raise ValueError("地产购买后清单没有变化，请检查实际付款与产权。")
        self.attempted.update(steps.get("property_income", ()))
        self.attempted.update(steps.keys())
        for k in ("income", "dispatch", "daily", "battle_pass"):
            if k in self.attempted and after.status[k] is False:
                self.attempted.discard(k)

    def observe(self, decision, result, world, after):
        step = decision.step
        self.after_coffee = step == "coffee"
        if step == "rewards":
            group = next(iter(decision.params))
            if result.get("deferred"):
                self.deferred[group] = self.deferred.get(group, 0) + 1
                self.blocked[group] = result["message"]
                return
            self.deferred.pop(group, None)
            self.blocked.pop(group, None)
            self.settle_rewards(decision.params, world, after)
            # Recent rewards can make the previously blocked route viable.
            if after.account.stock != world.account.stock:
                self.stalled = None
            return
        if self.energy_left is not None:
            self.energy_left -= result.get("energy_spent", 0)
        if self.stamina_left is not None:
            self.stamina_left -= result.get("stamina_spent", 0)
        if step == "supply" and decision.params["source"] == "collect_materials":
            for k, n in result.get("gained", {}).items():
                if k in NAMES:
                    self.collected[k] = self.collected.get(k, 0) + n
        if step in LABELS:
            self.next_game = False
            self.arcade.observe(decision.params, result)
            if not result["claims"]:
                self.blocked[step] = result["message"]
            else:
                self.blocked.pop(step, None)
        else:
            self.next_game = True
            if result.get("blocked"):
                self.blocked[decision.params["key"]] = result["message"]
                self.stalled = (decision.params["key"], after.account, after.energy)
            elif not result.get("reapproach") and world.account == after.account and not result["energy_spent"]:
                raise ValueError("养成步骤未产生已确认的进展，停止以避免重复操作。")
        # Claims earned by a new activity are eligible even on the same day.
        for group in ("daily", "battle_pass", "dispatch", "income"):
            if not world.status[group] and after.status[group]:
                self.attempted.discard(group)

    def finished(self, world, totals):
        """Long term goals, locked houses and sub-copy balances can carry over."""
        s = world.status
        issues = []
        energy, stamina = self.budgets(world)
        if energy >= PRICE:
            groups = [self.options.group] if self.options.group else GROUPS.values()
            states = {world.access.get(g) for g in groups}
            if "pending" in states:
                issues.append("历练有历史待领奖励")
            elif "navigation_missing" in states:
                issues.append("缺少历练导航文件")
            elif self.options.group and "ready" not in states:
                issues.append(f"{self.options.stage}未解锁或不可用，已保留精力")
            else:
                issues.append("剩余精力仍够一份，暂无可执行的历练")
        if self.options.coffee_min > totals["coffee_claims"] or self.options.vine_min > totals["vine_claims"]:
            issues.append("尚未达到最低领奖局数")
        # If an activity was closed or failed twice, expose the unused balance.
        # A newly observed higher price can also make it a normal remainder.
        available = Arcade()
        available.coffee.update(self.arcade.quoted)
        if self.options.games != "off" and (self.arcade.choose(stamina, self.options, totals)
                or any(g in self.blocked for g in LABELS) and available.choose(stamina, self.options, totals)):
            issues.append("行程尚有余额，部分关卡受阻")
        if not s.get("dispatch_known", True):
            issues.append("派遣状态未知")
        if s["battle_pass"] is None:
            issues.append("行令未加载")
        if s["daily"] or s["battle_pass"] or s["dispatch"] or s["income"]:
            issues.append("仍有可领项目")
        if self.options.buy_property and world.ready:
            issues.append("仍有可购地产")
        if remaining := self.remaining():
            issues.append("采集尚缺 " + "、".join(f"{NAMES[k]} × {n}" for k, n in remaining.items()))
        return issues


def describe(world, catalog, planner, totals, *, forecast=False):
    opt = planner.options
    s = world.status
    rows = plan(opt.targets, world.account, catalog)[0]["goals"]
    reasons = {"world_level": "等危情等级提升", "materials": "缺突破材料", "experience": "缺阅历",
               "currency": "缺盎司", "book_size": "经验书规格不合适", "complete": "库存足够"}
    roles = []
    for row in rows:
        done = row["level"] >= row["target"]
        why = "已达标" if done else reasons.get(row["reason"], "待补料")
        roles.append(dict(id=row["id"], name=row["name"], level=row["level"], target=row["target"], reason=why))
    available = planner.budgets(world)[0]
    scope = "计划最多" if forecast else "当前可领"
    lines = [f"精力 {world.energy} · 保留 {opt.reserve_energy} · {scope} {available//PRICE} 份　空闲行程 {s['stamina']}",
             f"本助手已用精力 {totals['energy_spent']} · 行程 {totals['stamina_spent']} · "
             f"咖啡 {totals['coffee_claims']} 局 · 红藤 {totals['vine_claims']} 局 {totals['vine_copies']} 份"]
    lines += [f"{r['name']}  {r['level']} → {r['target']}  {r['reason']}" for r in roles]
    if not roles and not opt.group:
        lines.append("未指定角色，自动储备阅历和盎司")
    if forecast or opt.group:
        projected = planner.projection(world)
        label = "首场" if forecast else "下一场"
        rate = f"{label} ×{projected['planned_multiplier']} · " if projected["planned_copies"] else ""
        lines.append(f"{opt.stage or '自动历练'} · {str(opt.difficulty)+' 阶' if opt.difficulty else '最高已解锁'} · "
                     f"{rate}预计 {projected['planned_rounds']} 场 "
                     f"{projected['planned_copies']} 份 · {projected['planned_energy']} 精力")
    if opt.materials:
        lines.append("采集新增 " + "、".join(f"{NAMES[k]} {planner.collected.get(k, 0)}/{n}"
                                            for k, n in opt.materials.items()))
    if totals["stock_xp"] or totals["stock_money"]:
        lines.append(f"通用储备入库　阅历 {totals['stock_xp']:,} · 盎司 {totals['stock_money']:,}")
    ready = world.ready
    prop = "购地开启" if opt.buy_property else "购买已关闭"
    lines.append(f"{prop} · 证券 {s['securities']} · 古董币 {s['coins']} · 可买 {len(ready)} 处 · 已买 {totals['purchases']} 处")
    lines.append(f"已用证券 {totals['securities_spent']} · 古董币 {totals['coins_spent']} · 奖励回执 {totals['rewards']} 次")
    if ready:
        lines.append("可购　" + "、".join(f"{h['name']} {h['price']}{'证券' if h['currency']==6 else '古董币'}"
                                     for h in ready[:3]))
    houses = list(s["houses"].values())
    for currency, name, balance in ((6, "证券", s["securities"]), (17, "古董币", s["coins"])):
        need = min((h["price"]-balance for h in houses if h["currency"] == currency and h["state"] == "funds"),
                   default=0)
        if need > 0:
            lines.append(f"下一处还差 {need} {name}")
    locked = sum(h["state"] not in ("owned", "ready", "funds") for h in houses)
    if locked:
        lines.append(f"未解锁或其他条件不足 {locked} 处")
    if forecast:
        steps, action, game = planner.candidates(world, totals)
        if steps:
            lines.append("先检查　" + planner.decide(world, totals).reason)
        if action:
            lines.append("养成与备料　" + action["reason"])
        if game:
            lines.append(f"预计咖啡 {game.coffee_rounds} 局、红藤 {game.vine_rounds} 局 {game.vine_copies} 份，"
                         f"余 {game.left} 行程。费用与关卡进场复核")
        elif opt.games != "off":
            lines.append("当前行程不足可选关卡费用")
        if available >= PRICE and not action:
            lines.append("暂无可用历练，请检查解锁、待领奖励和导航数据")
    lines.extend(dict.fromkeys(planner.blocked.values()))
    return lines, roles
