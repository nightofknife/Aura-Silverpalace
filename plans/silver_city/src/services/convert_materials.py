"""Convert standard solution through the game's material conversion page."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from time import monotonic, sleep

from . import convert_materials_query as query
from .convert_materials_query import MENU, PRODUCTS, SOURCE, TRACKED, source_for
from .growth.skills import BASE_BOOKS, STORY
from .growth.reader import Reader
from .world_menu import WorldMenu

PENDING = Path(__file__).resolve().parents[2] / "data/cache/convert_materials"


def _counts(data, *, budget=False):
    if not isinstance(data, dict) or (not budget and not data):
        raise ValueError("请提供物品 ID 到数量的字典")
    result = {}
    for key, n in data.items():
        if type(key) is str and key.isascii() and key.isdecimal() and len(key) == 8:
            key = int(key)
        if type(key) is not int or key not in ((SOURCE, STORY) if budget else (*PRODUCTS, *BASE_BOOKS)) or key in result:
            raise ValueError("不支持或重复的转化物品 ID")
        if type(n) is not int or not (0 if budget else 1) <= n <= 99999:
            raise ValueError("转化数量须为正整数，预算可为零，单项上限 99999")
        result[key] = n
    return result


def _costs(targets):
    costs = Counter()
    for k, n in targets.items():
        costs[source_for(k)] += n
    return dict(costs)


def _snapshot(reader):
    reader.verify()
    uid, *fields = reader.request(query.SNAPSHOT).split(",")
    if not uid.isascii() or not uid.isdecimal() or int(uid) <= 0 or (reader.uid and reader.uid != uid):
        raise ValueError("转化账号已变化")
    if len(fields) != len(TRACKED) or any(not s.isascii() or not s.isdecimal() or int(s) >= 2**53 for s in fields):
        raise ValueError("转化库存不完整")
    reader.uid = uid
    return dict(zip(TRACKED, map(int, fields)))


class ConversionUI:
    def __init__(self, reader):
        self.reader = reader
        self.menu = WorldMenu(reader, MENU)

    def _read(self, op, *args, allowed=None):
        script = query.script(self.reader.uid, op, *args)
        deadline = monotonic() + 6
        while True:
            result = self.reader.request(script)
            if result != "wait" and (allowed is None or result in allowed):
                return result
            if monotonic() >= deadline:
                raise ValueError(f"转化界面未就绪（{op}, {result}）")
            sleep(.12)

    def _click(self, op, *args):
        result = self.reader.request(query.script(self.reader.uid, op, *args), write=True,
                                     transition="world" if op == "exit" else None)
        if op == "select" and result == "scroll":
            sleep(.4)
            result = self.reader.request("local scrolled=true " + query.script(self.reader.uid, op, *args), write=True)
        if op == "select" and result == "selected":
            return
        if result != "sent":
            raise ValueError(f"转化按钮未确认（{op}），未重试")
        sleep(.12 if op == "adjust" else .5)

    def enter(self):
        self.menu.enter()
        if self.menu.origin is None:
            raise ValueError("请从大世界开始转化")
        if self._read("state", allowed=("menu1", "menu2")) == "menu1":
            self._click("next")
            self._read("state", allowed=("menu2",))
        self._click("open")
        if self._read("state", allowed=("tab1", "tab2", "tab3")) != "tab2":
            self._click("tab")
            self._read("state", allowed=("tab2",))

    def prepare(self, stock, item, n):
        args = stock, item, n
        self._click("select", *args)
        count = int(self._read("quantity", *args))
        while count != n:
            self._click("adjust", *args, count)
            count += 1 if n > count else -1
            self._read("quantity", *args, allowed=(str(count),))
        self._read("preview", *args, n, allowed=("ready",))

    def confirm(self, stock, item, n):
        self._click("confirm", stock, item, n, n)

    def finish(self, stock):
        # The inventory receipt precedes the award animation. The old tab can
        # remain visible in the meantime and is not proof of dismissal.
        self._read("state", stock, allowed=("items",))
        sleep(.85)
        self._click("result", stock)
        self._read("state", stock, allowed=("tab2",))

    def leave(self):
        state = self._read("state")
        if state in ("tab1", "tab2", "tab3"):
            self._click("back")
            state = self._read("state", allowed=("menu1", "menu2", "world"))
        if state in ("menu1", "menu2"):
            self._click("exit")
        self.menu.returned()


def _receipt(reader, expected, timeout=10):
    deadline = monotonic() + timeout
    while True:
        if _snapshot(reader) == expected:
            return
        if monotonic() >= deadline:
            raise ValueError("转化回执不符")
        sleep(.2)


def _run(reader, targets, preview, budget, report, directory=PENDING):
    stock = _snapshot(reader)
    pending = directory / (sha256(reader.uid.encode()).hexdigest()[:20] + ".json")
    ui = ConversionUI(reader)
    if ui.menu._status() not in ("collapsed", "expanded"):
        raise ValueError("请从大世界开始转化")
    report["returned_to_world"] = True
    for source, total in _costs(targets).items():
        name = "故事的脉络" if source == STORY else "标准聚合原液"
        if budget is not None and total > budget.get(source, 0):
            raise ValueError(name+"预算不足")
        if total > stock[source]:
            raise ValueError(name+"库存不足")
    if any(stock[item] + n > 99999 for item, n in targets.items()):
        raise ValueError("转化后超出持有上限")
    if not preview and pending.exists():
        raise ValueError(f"上次转化待核对，禁止重复提交（{pending.name}）")

    report["returned_to_world"] = False
    uncertain = False
    try:
        ui.enter()
        for item, n in targets.items():
            ui.prepare(stock, item, n)
            if _snapshot(reader) != stock:
                raise ValueError("转化预览期间库存已变化")
            if preview:
                continue
            source = source_for(item)
            expected = {**stock, source: stock[source] - n, item: stock[item] + n}
            directory.mkdir(parents=True, exist_ok=True)
            # Persist before the only possible spend, even across a process crash.
            with pending.open("x", encoding="utf8") as f:
                json.dump(dict(before=stock, expected=expected), f)
            uncertain = True
            ui.confirm(stock, item, n)
            _receipt(reader, expected)
            stock = expected
            report["gained"][item] = n
            report["spent"][source] = report["spent"].get(source, 0) + n
            del report["remaining"][item]
            pending.unlink()
            uncertain = False
            ui.finish(stock)
        if _snapshot(reader) != stock:
            raise ValueError("转化结束时库存已变化")
    except (ValueError, RuntimeError, OSError) as exc:
        report["reason"] = str(exc)
        if uncertain:
            report["reason"] += f"，消耗结果待核对，未重试（{pending.name}）"
    finally:
        if ui.menu.origin is not None and not uncertain:
            try:
                ui.leave()
                report["returned_to_world"] = True
            except (ValueError, RuntimeError, OSError) as exc:
                report["reason"] += f" 未确认返回大世界（{exc}）"
    if report["reason"]:
        report["status"] = "partial" if report["gained"] else "blocked"
    else:
        report["status"] = "preview" if preview else "completed"
    return report


def run_convert_materials(config, targets, *, preview=True, budget=None, reader=None):
    """Targets are additional units. Missing entries in an explicit budget authorize zero."""
    if type(preview) is not bool:
        raise ValueError("preview 必须为布尔值")
    targets = _counts(targets)
    budget = None if budget is None else _counts(budget, budget=True)
    report = dict(status="blocked", reason="", gained={}, spent={}, remaining=targets.copy(),
                  returned_to_world=False, preview_cost=_costs(targets))
    if config.provider != "bridge":
        report["reason"] = "材料转化需要游戏桥接"
        return report
    from .background_window import SilverCityWindow
    try:
        target = reader.target if reader is not None else SilverCityWindow.create(config.target)
        with target.operation():
            return _run(reader if reader is not None else Reader(target), targets, preview, budget, report)
    except (ValueError, RuntimeError, OSError) as exc:
        report["reason"] = str(exc)
        return report
