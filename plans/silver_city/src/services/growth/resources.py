"""Adapt existing rewards, material gathering and training for the growth queue."""
from collections import Counter
from contextlib import closing
import json
from time import monotonic, sleep

from .. import case_review_query as case, dungeon_query, pin_unlock_query
from ..daily_preparation_query import PRICE, TRAINING
from ..synthesize_materials import MONSTER_MATERIALS as MATERIALS, PRODUCTS
from .skills import BASE_BOOKS, SKILL_BOOKS, STORY
from .reader import Reader, ReadUnavailable, check
from . import reviews

ENERGY = 770003
PICKUPS = frozenset(range(41030001, 41030005))
DUNGEONS = {1: 20103, **{11740000 + n: 20600 + n for n in range(1, 8)},
            **{k: 20300 + k // 1000 - 11400 for k in SKILL_BOOKS}}
BOOKS = frozenset(range(11201001, 11201005))
SOURCES = ("daily_rewards", "collect_materials", "hunt_materials", "farm_dungeon_materials", "farm_case_review")


def amounts(data, *, allow_zero=False):
    """Never forward a zero to collect(), where zero means clear the whole map."""
    if isinstance(data, str):
        pairs = json.loads(data, object_pairs_hook=lambda rows: rows)
        check(data.lstrip().startswith("{") and isinstance(pairs, list), "需要 JSON 对象")
    else:
        check(isinstance(data, dict), "需要物品数量字典")
        pairs = data.items()
    result = {}
    for key, value in pairs:
        if isinstance(key, str) and key.isascii() and key.isdecimal():
            key = int(key)
        check(type(key) is int and 0 < key < 2**31 and key not in result
              and type(value) is int and (0 if allow_zero else 1) <= value < 2**31, "无效或重复的物品编号与数量")
        result[key] = value
    return result


def supply_options(missing, stock):
    """Alternatives to preview, never a batch of independent spending instructions."""
    items = missing["items"]
    def subset(ids):
        return {k: n for k, n in items.items() if k in ids}
    convertible = {}
    pool = stock.get(14300001, 0)
    for item, need in subset(range(11740001, 11740008)).items():
        if pool:
            convertible[item] = min(need, pool)
            pool -= convertible[item]
    pool = stock.get(STORY, 0)
    for item, need in subset(BASE_BOOKS).items():
        if pool:
            convertible[item] = min(need, pool)
            pool -= convertible[item]
    requests = {
        "collect_materials": dict(targets=subset(PICKUPS)),
        "farm_dungeon_materials": dict(targets=subset(DUNGEONS), target_xp=missing["xp"]),
        "farm_case_review": dict(targets=subset({reviews.ITEM})),
        "convert_materials": dict(targets=convertible),
        "hunt_materials": dict(targets=subset(MATERIALS)),
        "synthesize_materials": dict(targets=subset(PRODUCTS)),
        "shop_exchange": dict(targets=subset(PICKUPS | (DUNGEONS.keys() - SKILL_BOOKS) |
                                            {k for k in MATERIALS if k < 14050000})),
    }
    return {task: dict(**params, preview=True) for task, params in requests.items()
            if params["targets"] or params.get("target_xp")}


def _world(reader):
    check(reader.uid.isdecimal())
    probe = (f"if tostring(_SP.NetWork:GetPlayerUID())~='{reader.uid}' then return 'X/account' end "
             + dungeon_query._WORLD + " if p then return 'X/guide' end "
             + pin_unlock_query._PLAYER + " return 'world'")
    deadline = monotonic() + 12
    while True:
        status = reader.request(probe)
        if status == "world":
            return
        # Only the existing transition states (including adventure level-up)
        # can settle. No input, dismissals or new reward requests during this wait.
        check(status == "wait" and monotonic() < deadline, "请在大世界自由活动状态运行，先退出战斗或等待传送结束")
        sleep(.2)


def _changes(before, after):
    check(before.account == after.account and before.roles == after.roles
          and before.stock.keys() == after.stock.keys(), "角色或账号发生变化，停止获取材料")
    a, b = Counter(before.stock), Counter(after.stock)
    check(not a - b, "发现未预计的库存扣减，停止获取材料")
    return dict(b - a)


def _availability(reader, groups):
    ids = ",".join(str(gid) for gid in groups)
    raw = reader.request("""
local m=_SP.ModuleManager.CurrentModule.SubModules
local d=m.RepeatableDungeonSystem
local results={m.PlayerDetailDataModule:GetItemCount(770003)}
for _,id in ipairs({""" + ids + """}) do
 local row=d:GetWorldDungeonInfo(id)
 if not row or row.ID~=id then return 'X/dungeon' end
 if row.State~=2 or d:IsWorldDungeonUnlock(id)~=true then results[#results+1]='locked'
 elseif row.bPendingAward~=false then results[#results+1]='pending'
 else results[#results+1]='ready' end
end
return table.concat(results,',')
""")
    energy, *states = raw.split(",")
    check(energy.isdecimal() and len(states) == len(groups)
          and set(states) <= {"ready", "locked", "pending"}, "关卡状态未确认")
    return int(energy), dict(zip(groups, states))


def _spots(reader, targets):
    from .. import material_collection as collection
    points = collection.selected_points(targets)
    by_item = {k: Counter() for k in targets}
    for start in range(0, len(points), 100):
        chunk = points[start:start+100]
        raw = reader.request(collection.query(chunk).decode().split(" ", 2)[2])
        snap = collection.decode_snapshot(dict(ok=True, result=raw), chunk, pid=reader.pid,
                                          generation=reader.generation)
        for point in chunk:
            by_item[point.item][snap.states[point.id]] += 1
    return {k: dict(available=c["A"], collected=c["C"]+c["D"], locked=c["L"], unknown=c["?"])
            for k, c in by_item.items()}


def _navigation_files(gather):
    from ..navigation_planner import DEFAULT_PC_NAVIGATION as nav
    from ..material_index import bundle_path
    missing = [] if (nav / "navigation-index.json").is_file() else ["navigation-index.json"]
    # The V9 worker accepts both the local export and the compressed repository asset.
    if not any((nav / name).is_file() for name in ("walk-main.detour", "walk-main.detour.gz")):
        missing.append("walk-main.detour")
    if gather and (nav / "navigation-index.json").is_file():
        try:
            package = bundle_path(json.loads((nav / "navigation-index.json").read_bytes())["mesh_revision"])
        except (ValueError, KeyError, TypeError, OSError):
            missing.append("navigation-index.json")
        else:
            if not package.is_file():
                missing.append(package.name)
    return missing


def _session(config, reader):
    from ..bridge_adapter_service import SilverCityBridgeAdapter
    from .route_keys import RouteKeys
    session = SilverCityBridgeAdapter().open_session(config, route_keys=RouteKeys(reader))
    if (session.target.binding.pid, session.target.binding.hwnd) != (reader.pid, reader.hwnd):
        session.close()
        raise ValueError("游戏窗口发生变化")
    return closing(session)


class Supply:
    on_resource = None

    def __init__(self, config, reader, source, targets, target_xp, preview):
        self.config, self.reader = config, reader
        self.source, self.targets, self.target_xp, self.preview = source, targets, target_xp, preview
        self.before = self.current = reader.snapshot()
        self.spent, self.details = {}, {}
        _world(reader)

    def refresh(self):
        _world(self.reader)
        self.current = self.reader.snapshot()
        return _changes(self.before, self.current)

    def remaining(self, gains):
        xp = sum(gains.get(k, 0)*n for k, n in self.reader.catalog.books.items())
        return dict(Counter(self.targets)-Counter(gains)), max(0, self.target_xp-xp)

    def finish(self, reason):
        gained = self.refresh()
        remaining, xp = self.remaining(gained)
        status = ("preview" if self.preview else "completed" if not remaining and not xp
                  else "partial" if gained else "blocked")
        return dict(source=self.source, status=status, reason=reason, gained=gained, spent=self.spent,
                    remaining=remaining, remaining_xp=xp, returned_to_world=True, details=self.details)

    def rewards(self, groups):
        from ..daily_rewards import RewardTask
        task = RewardTask(self.reader.target, reader=self.reader)
        report = task.run(groups, self.preview)
        self.details.update(report)
        return self.finish("preview" if self.preview else "checked")

    def gather(self):
        from ..material_collection import collect
        spots = _spots(self.reader, self.targets)
        missing = _navigation_files(True)
        self.details.update(spots=spots, missing_files=missing)
        active = {k: v for k, v in self.targets.items() if spots[k]["available"]}
        if not active:
            if any(v["unknown"] or v["locked"] for v in spots.values()):
                return self.finish("unavailable")
            return self.finish("exhausted")
        if missing or self.preview:
            return self.finish("navigation_missing" if missing else "preview")
        with _session(self.config, self.reader) as session:
            events = {}
            if self.on_resource:
                events = dict(on_progress=lambda row: self.on_resource("materials", row, active),
                              on_map=lambda row: self.on_resource("map", row, active))
            result = collect(session, active, **events)
        self.details["collection"] = result
        return self.finish("completed" if not self.remaining(self.refresh())[0] else "route_incomplete")

    def _training(self, gid, reserve, difficulty, **kwargs):
        from ..daily_preparation import run_training
        from .entrance import nearby_options

        check(not self.preview and type(gid) is int and gid in TRAINING, "预览模式或历练关卡无效")
        stage = TRAINING[gid]
        _world(self.reader)
        return_options = nearby_options(self.reader, gid) if isinstance(self.reader, Reader) else {}
        with _session(self.config, self.reader) as session:
            return run_training(session, category=stage.category, stage=stage.name,
                                difficulty=difficulty, reserve_energy=reserve, **kwargs,
                                **return_options, **training_events(self, stage.name))

    def _training_receipt(self, gid, last, copies, *, allow_untracked=False):
        check(last["group_id"] == gid and last["claimed"] is True, "历练扣费或关卡未确认，停止")
        previous = self.current
        nav = last.get("navigation", {})
        if nav.get("point_id") and nav.get("tag_id") and nav.get("group_id") == gid:
            self.reader.training_entrances = {**getattr(self.reader, "training_entrances", {}),
                                              gid: (nav["point_id"], nav["tag_id"])}
        self.spent[ENERGY] = self.spent.get(ENERGY, 0) + PRICE * copies
        receipt = Counter()
        for item in last["rewards"]:
            key, count = item["item_id"], item["count"]
            check(type(key) is int and key > 0 and type(count) is int and count > 0, "历练结算物品无效")
            receipt[key] += count
        tracked = {k: n for k, n in receipt.items() if k in previous.stock}
        check(receipt and (tracked or allow_untracked), "结算与仓库不符，停止")
        # Only repeat reads for late inventory updates. Never resubmit a reward.
        for attempt in range(4):
            if attempt:
                sleep(.25)
            try:
                self.refresh()
            except ReadUnavailable:
                if attempt == 3:
                    raise
                continue
            actual = _changes(previous, self.current)
            if all(actual.get(k, 0) >= v for k, v in tracked.items()):
                return actual, dict(receipt)
        raise ValueError("结算与仓库不符，停止")

    def train_copy(self, gid, reserve, difficulty):
        """Take one copy, returning cumulative inventory gains for the growth queue."""
        batch = self._training(gid, reserve, difficulty, target=1)
        if batch["reason"] == "insufficient_energy" and not batch["copies"] and not batch["energy_spent"]:
            return None
        check(batch["reason"] == "completed" and batch["energy_spent"] == PRICE and batch["copies"] == 1,
              "历练扣费或关卡未确认，停止")
        last = batch["last"]
        actual, _ = self._training_receipt(gid, last, 1)
        self.details.setdefault("rounds", []).append(dict(group_id=gid, difficulty=last["difficulty"], gained=actual))
        return _changes(self.before, self.current)

    def train_batch(self, gid, reserve, difficulty, *, target, multiplier=2, options=None, on_settled=None):
        """Farm up to target reward copies. Report measured gains separately from settlement items."""
        check(on_settled is None or callable(on_settled), "历练结算回调无效")
        copies = rounds = 0
        gained, rewards = Counter(), Counter()

        def settle(last):
            nonlocal copies, rounds
            count = last["multiplier"]
            check(type(count) is int and 1 <= count <= multiplier and copies + count <= target
                  and last["energy_spent"] == count * PRICE and last["status"] == "completed"
                  and (difficulty == "highest_unlocked" or last["difficulty"] == difficulty),
                  "历练份数、难度或扣费未确认，停止")
            # Gear and motivation items may be omitted from the character growth catalog.
            actual, receipt = self._training_receipt(
                gid, last, count, allow_untracked=gid == 20102 or TRAINING[gid].category == "行装整顿")
            copies += count
            rounds += 1
            gained.update(actual)
            rewards.update(receipt)
            row = dict(round=rounds, copies=count, energy_spent=count * PRICE, group_id=gid,
                       difficulty=last["difficulty"], gained=actual, rewards=receipt)
            self.details.setdefault("rounds", []).append(row)
            if on_settled is not None:
                return on_settled(row)

        batch = self._training(gid, reserve, difficulty, target=target, multiplier=multiplier,
                               options=options, on_settled=settle)
        reason = batch["reason"]
        check(batch["copies"] == copies and batch["rounds"] == rounds and batch["energy_spent"] == copies * PRICE
              and (reason == "completed" if copies == target else reason in ("replan", "insufficient_energy")),
              "批量历练进度与逐场结算不符，停止")
        return dict(rounds=rounds, copies=copies, energy_spent=copies * PRICE, reason=reason,
                    gained=dict(gained), rewards=dict(rewards))

    def train(self, max_energy, reserve, difficulty, *, discover=False):
        def needed(gaps, xp):
            return list(dict.fromkeys(([20101] if xp else []) +
                                      [20101 if k in BOOKS else DUNGEONS[k] for k in gaps]))

        remaining, xp = self.targets, self.target_xp
        groups = needed(remaining, xp)
        energy, access = _availability(self.reader, groups)
        missing = _navigation_files(False)
        self.details.update(energy=energy, max_energy=max_energy, reserve=reserve, missing_files=missing,
                            stages=[dict(group_id=k, name=TRAINING[k].name, access=v) for k, v in access.items()],
                            rounds=[])
        if self.preview:
            return self.finish("navigation_missing" if missing else "preview")
        if (discover and len(groups) == 1 and groups[0] in range(20301, 20307)
                and access[groups[0]] == "locked" and not missing
                and max_energy >= PRICE and energy-reserve >= PRICE):
            from .entrance import visit
            visit(self, groups[0])
            # Recheck the actual inventory and access, including any drops
            # from incidental encounters on the way. Never pay based on arrival.
            gains = self.refresh()
            if gains:
                return self.finish("replan_after_travel")
        while remaining or xp:
            candidates = needed(remaining, xp)
            energy, access = _availability(self.reader, candidates)
            gid = next((k for k in candidates if access[k] == "ready"), None)
            if gid is None:
                return self.finish("pending" if "pending" in access.values() else "locked")
            if self.spent.get(ENERGY, 0) + PRICE > max_energy:
                return self.finish("budget")
            if energy - reserve < PRICE:
                return self.finish("energy")
            if missing:
                return self.finish("navigation_missing")
            gains = self.train_copy(gid, reserve, difficulty)
            if gains is None:
                return self.finish("energy")
            new_remaining, new_xp = self.remaining(gains)
            if xp == new_xp and remaining == new_remaining:
                return self.finish("no_progress")
            remaining, xp = new_remaining, new_xp
        return self.finish("completed")


def training_events(run, stage):
    if run.on_resource is None:
        return {}
    return {"progress": lambda row: run.on_resource("training", row, stage)}


def run_growth_resources(config, source, targets=None, *, target_xp=0, preview=True, budget=None,
                         reserve_energy=0, difficulty=None, groups=None, max_hunts=12, max_reviews=0,
                         reader=None, accept_ingredients=False, discover=False, on_resource=None):
    """targets means desired inventory increase. Energy budgets default to zero."""
    from ..background_window import SilverCityWindow
    from ..reward_query import GROUPS

    targets = amounts({} if targets is None else targets)
    budget = amounts({} if budget is None else budget, allow_zero=True)
    check(config.provider == "bridge" and source in SOURCES and type(preview) is bool, "资源任务选项无效")
    check(type(target_xp) is int and 0 <= target_xp < 2**31 and type(reserve_energy) is int
          and reserve_energy >= 0 and set(budget) <= {ENERGY}, "精力预算或经验目标无效")
    check(type(max_hunts) is int and 0 <= max_hunts <= 145 and type(accept_ingredients) is bool
          and type(discover) is bool,
          "狩猎组数或合成选项无效")
    check(type(max_reviews) is int and 0 <= max_reviews <= case.WEEKLY_MAX, "重案回顾次数须为 0 至 3")
    if source == "daily_rewards":
        groups = GROUPS if groups is None else groups
        check(isinstance(groups, (list, tuple)) and groups and len(set(groups)) == len(groups)
              and set(groups) <= set(GROUPS) and not targets and not target_xp, "请指定要领取的奖励分类")
    elif source == "collect_materials":
        check(targets and set(targets) <= PICKUPS and not target_xp, "请选择大世界采集材料")
    elif source == "hunt_materials":
        check(targets and set(targets) <= MATERIALS and not target_xp, "请选择五系野怪掉落材料")
        check(not accept_ingredients or len(targets) == 1, "补合成材料时每次只允许一个目标")
    elif source == "farm_case_review":
        check(set(targets) == {reviews.ITEM} and not target_xp, "重案回顾只支持不灭的淬火链剑")
        check(difficulty is None or type(difficulty) is int and 1 <= difficulty <= 6, "重案回顾难度无效")
    else:
        if difficulty is None:
            difficulty = "highest_unlocked"
        check((targets or target_xp) and set(targets) <= BOOKS.union(DUNGEONS)
              and not (target_xp and set(targets) & BOOKS), "请指定历练材料或经验点数，经验书与经验点数不可重复")
        check(difficulty == "highest_unlocked" or type(difficulty) is int and 1 <= difficulty <= 6,
              "历练难度无效")
    target = reader.target if reader is not None else SilverCityWindow.create(config.target)
    with target.operation():
        run = Supply(config, reader if reader is not None else Reader(target), source, targets, target_xp, preview)
        run.on_resource = on_resource
        if source == "daily_rewards":
            return run.rewards([k for k in ("property_income", "daily", "battle_pass") if k in groups])
        if source == "collect_materials":
            return run.gather()
        if source == "hunt_materials":
            from .hunting import hunt
            return hunt(run, max_hunts, accept_ingredients)
        if source == "farm_case_review":
            return reviews.collect(run, budget.get(ENERGY, 0), reserve_energy, max_reviews, difficulty)
        return run.train(budget.get(ENERGY, 0), reserve_energy, difficulty, discover=discover)


def run_resource_task(config, source, **request):
    """Dispatch one approved source only. Replan before choosing another source."""
    if source in SOURCES:
        return run_growth_resources(config, source, **request)
    if source == "convert_materials":
        from ..convert_materials import run_convert_materials as task
    elif source == "synthesize_materials":
        from ..synthesize_materials import run_synthesize_materials as task
    elif source == "shop_exchange":
        from ..shop_exchange import run_shop_exchange as task
    else:
        raise ValueError("未知材料任务")
    return task(config, **request)
