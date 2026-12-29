"""Minimize unmet daily claims, unusable points, then rounds and menu changes."""
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache

from ..growth.reader import check
from ..red_vine.modes import PRICE
from ..red_vine.campaign_data import ROOMS

COSTS = {1: 4, 2: 4, 3: 6, 4: 6, 5: 15, 6: 15, 7: 20}
LABELS = {"coffee": "咖啡工坊", "red_vine": "红藤秘弈"}


@dataclass(frozen=True)
class Round:
    game: str
    stage: int
    cost: int
    copies: int
    coffee_rounds: int
    vine_rounds: int
    vine_copies: int
    left: int

    @property
    def reason(self):
        return f"{LABELS[self.game]}第 {self.stage} 关，领 {self.copies} 份，预计使用 {self.cost} 点行程"


@lru_cache(maxsize=48)
def allocation(balance, prices, limit, coffee_min, vine_min, last, *, prefer=""):
    # Bit i of reachable[s] means i coffee rounds can spend exactly s points.
    # For any such s, all affordable vine copies fit in at most one round per copy.
    reachable = [1]
    best = None
    for spent in range(balance + 1):
        if spent:
            mask = 0
            for p in prices:
                if p <= spent:
                    mask |= reachable[spent-p] << 1
            reachable.append(mask)
        mask = reachable[spent]
        if not mask:
            continue
        eligible = mask >> coffee_min
        count = (coffee_min + (eligible & -eligible).bit_length() - 1 if eligible
                 else mask.bit_length() - 1)
        copies = (balance-spent)//PRICE if limit else 0
        rounds = max((copies+limit-1)//limit, min(copies, vine_min)) if limit else 0
        left = balance-spent-copies*PRICE
        missing = max(0, coffee_min-count) + max(0, vine_min-rounds)
        switch = int(bool(count and rounds)) + int(
            (last == "coffee" and not count) or (last == "red_vine" and not rounds))
        # A confirmed failure should offer a different activity if possible.
        # A preference never outranks the outstanding daily minima.
        skipped = (prefer == "coffee" and not count) or (prefer == "red_vine" and not rounds)
        score = (missing, skipped, left, count+rounds, switch, -min(coffee_min, count), -spent)
        if best is None or score < best[0]:
            best = (score, spent, count, rounds, copies, left)
    _, spent, count, rounds, copies, left = best
    price = next((p for p in prices if count and p <= spent and
                  reachable[spent-p] & (1 << (count-1))), 0)
    return price, count, rounds, copies, left


class Arcade:
    def __init__(self):
        self.coffee = dict(COSTS)
        self.quoted = {}
        self.vine = {101}
        self.limits = {}
        self.failures = Counter()
        self.locked = {game: set() for game in LABELS}
        self.last = ""
        self.last_failure = ""

    def choose(self, balance, options, totals):
        check(type(balance) is int and 0 <= balance <= 10000, "空闲行程读数异常。")
        prices = {}
        if options.games in ("auto", "coffee") and self.failures["coffee"] < 2:
            for stage in sorted(self.coffee):
                prices.setdefault(self.coffee[stage], stage)
        # Never walk the full unlocked list after a loss. Keep the shortest
        # introductory stage, and bound failures per activity, not per level.
        level = min(self.vine, default=None) if self.failures["red_vine"] < 2 else None
        limit = self.limits.get(level, 1) if level and options.games in ("auto", "red_vine") else 0
        coffee = max(0, options.coffee_min-totals["coffee_claims"])
        vine = max(0, options.vine_min-totals["vine_claims"])
        args = (balance, tuple(sorted(prices, reverse=True)), limit, coffee, vine, self.last)
        price, count, rounds, copies, left = allocation(*args)
        if not count and not rounds:
            return None
        if self.last_failure and prices and limit and not (count and rounds):
            alternate = "coffee" if self.last_failure == "red_vine" else "red_vine"
            retry = allocation(*args, prefer=alternate)
            if retry[1] >= min(coffee, count) and retry[2] >= min(vine, rounds):
                price, count, rounds, copies, left = retry
        prefer_coffee = (self.last_failure == "red_vine" or
                         not self.last_failure and (coffee > 0 or not vine and self.last != "red_vine"))
        if count and (not rounds or prefer_coffee):
            return Round("coffee", prices[price], price, 1, count, rounds, copies, left)
        n = min(limit, copies-rounds+1)
        return Round("red_vine", level, PRICE*n, n, count, rounds, copies, left)

    def observe(self, choice, result):
        game, stage = choice.game, choice.stage
        if result["claims"]:
            self.locked[game].clear()
        if "unlocked" in result:
            unlocked = set(result["unlocked"]) - self.locked[game]
            if game == "coffee":
                self.coffee = {k: self.quoted.get(k, v) for k, v in COSTS.items() if k in unlocked}
            else:
                self.vine = unlocked.intersection(ROOMS)
        price = result.get("prices", {}).get(stage)
        priced = game == "coffee" and stage in self.coffee and type(price) is int and 1 <= price <= 20
        if priced:
            self.coffee[stage] = self.quoted[stage] = price
        maximum = result.get("red_copies")
        if game == "red_vine" and type(maximum) is int and 1 <= maximum <= 100:
            self.limits[stage] = maximum
        if result["claims"]:
            self.failures[game] = 0
            self.last_failure = ""
            self.last = game
            return
        reason = result["reason"]
        self.last_failure = ""
        if reason == "unfinished":
            self.vine.clear()
        elif reason == "locked":
            self.locked[game].add(stage)
            if game == "coffee":
                self.coffee.pop(stage, None)
            else:
                self.vine.discard(stage)
        elif reason in ("lost", "reward_unavailable") or reason == "cost_changed" and priced:
            self.last_failure = game
            self.failures[game] += 1
        else:
            # Do not pay on an unverified price, stale balance or unknown status.
            self.failures[game] = 2
