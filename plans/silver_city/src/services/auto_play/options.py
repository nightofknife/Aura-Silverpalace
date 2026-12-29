"""The two front ends use the same settings, including an intentionally empty roster."""
from dataclasses import dataclass

from ..combat.solo import SoloOptions
from ..daily_preparation_query import TRAINING
from ..growth.reader import check
from ..growth.service import parse_goals
from ..material_collection import FIELDS


@dataclass(frozen=True)
class Options:
    goals: str = ""
    buy_property: bool = True
    games: str = "auto"
    coffee_min: int = 0
    vine_min: int = 0
    reserve_energy: int = 0
    category: str = ""
    stage: str = ""
    difficulty: int = 0
    target: int = 0
    multiplier: int = 2
    max_energy: int = 0
    auto_parry: bool = True
    auto_dodge: bool = True
    auto_skill: bool = True
    auto_ultimate: bool = True
    mistletoe: int = 0
    sand: int = 0
    core: int = 0
    snail: int = 0

    def __post_init__(self):
        check(isinstance(self.goals, str) and len(self.goals) <= 4096, "请检查角色目标。")
        targets = self.targets
        ids = [cid for cid, _ in targets]
        check(len(ids) == len(set(ids)), "同一角色只能设置一次。")
        object.__setattr__(self, "goals", " ".join(f"{cid}={lv}" for cid, lv in targets))
        check(type(self.buy_property) is bool and self.games in ("auto", "coffee", "red_vine", "off"),
              "请选择地产开关和小游戏偏好。")
        check(all(type(n) is int and 0 <= n <= 100 for n in (self.coffee_min, self.vine_min))
              and type(self.reserve_energy) is int and 0 <= self.reserve_energy <= 9999,
              "最低领奖局数须为 0 至 100，保留精力须为 0 至 9999。")
        check(not self.coffee_min or self.games in ("auto", "coffee"), "请开启咖啡或清空其最低局数。")
        check(not self.vine_min or self.games in ("auto", "red_vine"), "请开启红藤或清空其最低局数。")
        check((self.category, self.stage) == ("", "") or self.group is not None,
              "请同时指定普通历练的分类和关卡，或同时留空自动规划。")
        check(type(self.difficulty) is int and 0 <= self.difficulty <= 6 and
              type(self.multiplier) is int and self.multiplier in (1, 2), "难度须为 0 至 6，倍率须为 1 或 2。")
        check(all(type(n) is int and 0 <= n <= 9999 for n in
                  (self.target, self.max_energy, *(getattr(self, f) for f in FIELDS))),
              "历练份数、精力额度和采集数量须为 0 至 9999。")
        check(all(type(b) is bool for b in (self.auto_parry, self.auto_dodge, self.auto_skill, self.auto_ultimate)),
              "战斗开关须为布尔值。")

    @property
    def group(self):
        return next((gid for gid, s in TRAINING.items()
                     if (s.category, s.name) == (self.category, self.stage)), None)

    @property
    def combat(self):
        return SoloOptions(auto_parry=self.auto_parry, auto_dodge=self.auto_dodge,
                           auto_skill=self.auto_skill, auto_ultimate=self.auto_ultimate)

    @property
    def materials(self):
        return {item: getattr(self, f) for f, item in FIELDS.items() if getattr(self, f)}

    @property
    def targets(self):
        return parse_goals(self.goals)

    @classmethod
    def read(cls, settings):
        check(isinstance(settings, dict) and settings.keys() <= cls.__annotations__.keys(),
              "自动玩游戏设置包含未知字段。")
        return cls(**settings)
