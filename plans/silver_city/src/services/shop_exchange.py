"""Exchange only the requested items for antique coins at shop 302."""
from dataclasses import dataclass, replace
from hashlib import sha256
import json
from pathlib import Path
import re
from time import monotonic, sleep

from packages.aura_core.scheduler.operation_scope import OperationTimeout
from . import shop_exchange_query as query
from .growth.reader import MODEL, Reader, check


COIN = 21100008
CACHE = Path(__file__).resolve().parents[2] / "data/cache/shop_exchange"


def quantities(mapping):
    check(type(mapping) is dict and mapping, "请指定物品 ID 和数量")
    result = {}
    for key, amount in mapping.items():
        if type(key) is str and re.fullmatch("[1-9][0-9]{0,9}", key):
            key = int(key)
        check(type(key) is int and 0 < key < 2**31 and key not in result, "物品 ID 无效或重复")
        check(type(amount) is int and 0 < amount < 2**31, "数量必须为正整数")
        result[key] = amount
    return result


@dataclass(frozen=True)
class Offer:
    goods: int
    item: int
    pack: int
    price: int
    stock: int


@dataclass(frozen=True)
class Order:
    offer: Offer
    copies: int

    @property
    def cost(self):
        return self.copies * self.offer.price

    @property
    def gain(self):
        return self.copies * self.offer.pack

    def describe(self):
        o = self.offer
        return dict(goods_id=o.goods, item_id=o.item, copies=self.copies, stock=o.stock,
                    pack=o.pack, unit_price=o.price, gain=self.gain, cost=self.cost)


@dataclass(frozen=True)
class Snapshot:
    inventory: dict
    offers: dict

    def after(self, order):
        o = order.offer
        stock = -1 if o.stock == -1 else o.stock - order.copies
        balances = self.inventory.copy()
        balances[o.item] += order.gain
        balances[COIN] -= order.cost
        return Snapshot(balances, {**self.offers, o.goods: replace(o, stock=stock)})


def plan(state, targets):
    orders = []
    for item, need in targets.items():
        offers = [o for o in state.offers.values() if o.item == item and o.stock != 0]
        check(len({o.pack for o in offers}) <= 1, "同物品有不同包装，无法确定最优档位")
        for o in sorted(offers, key=lambda x: (x.price, x.goods)):
            count = (need + o.pack - 1) // o.pack
            if o.stock != -1:
                count = min(count, o.stock)
            orders.append(Order(o, count))
            need -= count * o.pack
            if need <= 0:
                break
        check(need <= 0, f"商品未上架或库存不足 {item}")
    return orders


def parse_snapshot(raw, targets):
    inventory, offers = {}, {}
    for row in raw.split("|"):
        tag, *parts = row.split(",")
        values = list(map(int, parts))
        if tag == "I":
            item, count = values
            check(item not in inventory and 0 <= count < 2**53, "库存快照异常")
            inventory[item] = count
        else:
            goods, item, pack, coin, price, stock, limit = values
            check(tag == "G" and coin == COIN and item in targets and goods not in offers
                  and all(0 < n < 2**31 for n in (goods, item, pack, price))
                  and (stock == limit == -1 or 0 <= stock <= limit < 2**31), "商品数据异常")
            offers[goods] = Offer(goods, item, pack, price, stock)
    check(inventory.keys() == {COIN, *targets}, "库存快照不完整")
    return Snapshot(inventory, offers)


class ShopUI:
    def __init__(self, reader, targets):
        check(reader.uid.isascii() and reader.uid.isdecimal() and int(reader.uid) > 0, "账号无效")
        self.reader = reader
        self.targets = targets
        self.account = f"local account='{reader.uid}' "
        self.ids = ",".join(f"[{k}]=true" for k in (COIN, *targets))
        self.owner = None

    def _page(self, op, state=None, order=None, expected=0, *, write=False, timeout=6):
        check(op in ("snapshot", "ready", "result", "preview", "close", "open", "add", "cancel",
                     "confirm", "finish"), "未知交换操作")
        check(write == (op in ("close", "open", "add", "cancel", "confirm", "finish")), "操作模式异常")
        prefix = self.account + f"local op='{op}' local owner={self.owner or 'nil'} "
        prefix += "local targets={" + self.ids + "} local before,goods "
        if state:
            prefix += "before={" + ",".join(f"[{k}]={n}" for k, n in state.inventory.items()) + "} "
        if order:
            o = order.offer
            args = (o.goods, o.item, o.pack, o.price, o.stock, order.copies, expected)
            prefix += "local goods,item,pack,price,stock,copies,expected=" + ",".join(map(str, args)) + " "
        body = prefix + query.PAGE + (query.CONFIRM if op == "confirm" else "return 'X/action'")
        end = monotonic() + timeout
        while True:
            result = self.reader.request(body, write=write, transition="world" if op == "close" else None)
            if result != "wait":
                return result
            check(not write and monotonic() < end, f"交换界面未就绪 {op}")
            sleep(.12)

    def _ready(self):
        check(self._page("ready") == self.owner, "商店已切换")

    def enter(self):
        self.owner = None
        check(self.reader.request(self.account + "local enter=true " + query.WORLD, write=True,
                                  transition="menu") == "sent",
              "无法从大世界进入内幕交换")
        sleep(.6)
        self.owner = self._page("ready", timeout=12)
        check(self.owner.isascii() and self.owner.isdecimal() and int(self.owner) > 0, "未确认商店")

    def snapshot(self):
        self.state = parse_snapshot(self._page("snapshot"), self.targets)
        return self.state

    def prepare(self, state, order):
        sent = set()
        while True:
            result = self._page("open", state, order, write=True)
            if result == "sent":
                break
            check(result in ("tab", "scroll") and result not in sent, "无法定位商品")
            sent.add(result)
            sleep(.5)
        sleep(.5)
        for n in range(1, order.copies):
            check(self._page("add", state, order, n, write=True) == "sent", "无法调整兑换数量")
            sleep(.07)
        check(self._page("preview", state, order, order.copies) == "ready", "未核对兑换数量及总价")

    def cancel(self, state, order):
        check(self._page("cancel", state, order, order.copies, write=True) == "sent", "取消失败")
        sleep(.5)
        self._ready()

    def confirm(self, state, order):
        check(self._page("confirm", state, order, order.copies, write=True) == "sent", "未确认提交")

    def finish(self):
        sleep(1)
        result = self._page("result")
        if result == "items":
            check(self._page("finish", self.state, write=True) == "sent", "请核对获得物品弹窗")
            sleep(.5)
        self._ready()

    def leave(self):
        check(self._page("close", write=True) == "sent", "未确认商店关闭")
        sleep(.75)
        end = monotonic() + 6
        while True:
            result = self.reader.request(self.account + "local enter=false " + query.WORLD)
            if result == "world":
                return
            check(result == "wait" and monotonic() < end, "未确认返回大世界")
            sleep(.15)


def _record(result, order):
    item = order.offer.item
    gained = result["gained"]
    gained[item] = gained.get(item, 0) + order.gain
    result["spent"][COIN] = result["spent"].get(COIN, 0) + order.cost
    left = result["remaining"][item] - order.gain
    if left > 0:
        result["remaining"][item] = left
    else:
        del result["remaining"][item]


def _exchange(ui, targets, preview, budget, result, pending, *, max_stamina=0, coin_source="auto"):
    check(preview or not pending.exists(), "有未核对的交换记录，请先人工核对，禁止重复购买")
    ui.enter()
    state = ui.snapshot()
    result["balance"] = state.inventory[COIN]
    try:
        orders = plan(state, targets)
        total = sum(o.cost for o in orders)
        result.update(orders=[o.describe() for o in orders], preview_cost={COIN: total})
        check(budget is None or total <= budget[COIN], "总价超出古董币预算")
    except ValueError:
        ui.leave()
        result["returned_to_world"] = True
        raise

    if total > state.inventory[COIN]:
        result["coin_shortage"] = total - state.inventory[COIN]
        ui.leave()
        result["returned_to_world"] = True
        if preview or not max_stamina:
            result["reason"] = "古董币余额不足"
            result["status"] = "preview" if preview else "blocked"
            return
        from .growth.coins import Arcade, top_up
        result["returned_to_world"] = False
        earned = result["funding"] = top_up(Arcade(ui.reader), total, max_stamina, coin_source)
        result["returned_to_world"] = True
        result["coin_shortage"] = max(0, total - earned["balance"])
        if result["coin_shortage"]:
            result.update(reason=earned["reason"], status="blocked")
            return
        # Do not reuse an offer from before the minigame. Re-quote on the same
        # account and stop if stock, target inventory, packaging or price changed.
        result["returned_to_world"] = False
        ui.enter()
        fresh = ui.snapshot()
        if (fresh.inventory != {**state.inventory, COIN: earned["balance"]}
                or fresh.offers != state.offers or plan(fresh, targets) != orders):
            ui.leave()
            result["returned_to_world"] = True
            raise ValueError("小游戏结束后库存或报价已改变，请重新规划")
        state = fresh

    for order in orders:
        check(ui.snapshot() == state, "库存或价格发生变化")
        ui.prepare(state, order)
        check(ui.snapshot() == state, "预览期间库存或价格发生变化")
        if preview:
            ui.cancel(state, order)
            continue

        expected = state.after(order)
        check(result["spent"].get(COIN, 0) + order.cost <= budget[COIN], "超出古董币预算")
        # Exclusive creation also blocks another process and survives a lost acknowledgement.
        pending.parent.mkdir(parents=True, exist_ok=True)
        with pending.open("x", encoding="utf8") as handle:
            json.dump(dict(order=order.describe(), before=state.inventory, after=expected.inventory), handle)
        result["pending"] = order.describe()
        ui.confirm(state, order)
        deadline = monotonic() + 10
        while ui.snapshot() != expected:
            check(monotonic() < deadline, "未核对到商品入账、扣款及剩余库存，请人工核对，禁止重试")
            sleep(.2)
        state = expected
        _record(result, order)
        pending.unlink()
        del result["pending"]
        ui.finish()
    check(ui.snapshot() == state, "退出前库存或价格发生变化")
    ui.leave()
    result.update(status="preview" if preview else "completed", reason="", returned_to_world=True)


def run_shop_exchange(config, targets, *, preview=True, budget=None, max_stamina=0, coin_source="auto",
                      reader=None):
    from .growth.coins import validate_funding
    result = dict(status="blocked", reason="", gained={}, spent={}, remaining={},
                  preview_cost={}, returned_to_world=False)
    try:
        validate_funding(max_stamina, coin_source)
        check(type(preview) is bool, "预览开关必须为布尔值")
        targets = quantities(targets)
        result["remaining"] = targets.copy()
        check(COIN not in targets, "不能以古董币为兑换目标")
        if budget is not None:
            budget = quantities(budget)
            check(set(budget) == {COIN}, "只允许使用古董币 21100008")
        check(preview or budget is not None, "执行交换必须指定古董币预算")
        check(config.provider == "bridge", "内幕交换仅支持本机游戏桥接")
        from .background_window import SilverCityWindow
        target = reader.target if reader else SilverCityWindow.create(config.target)
        with target.operation():
            if reader is None:
                reader = Reader(target)
                reader.uid = reader.request(MODEL + "return tostring(uid)")
            else:
                reader.verify()
                check(reader.uid == reader.request(MODEL + "return tostring(uid)"), "账号已切换")
            ui = ShopUI(reader, targets)
            account = sha256(reader.uid.encode()).hexdigest()[:20]
            _exchange(ui, targets, preview, budget, result, CACHE / f"{account}.json",
                      max_stamina=max_stamina, coin_source=coin_source)
    except OperationTimeout:
        raise
    except (ValueError, RuntimeError, OSError) as exc:
        result.update(status="partial" if result["gained"] else "blocked", reason=str(exc).replace("养成", "交换"))
    return result
