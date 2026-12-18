"""Start from the red vine activity. Only explicit farming may spend stamina."""
from dataclasses import dataclass
from time import monotonic, sleep

from . import navigation_query as query
from .campaign_data import ROOMS
from .live import _error
from .live_campaign import LiveCampaign

CLEAR = "通关模式"
FARM = "领奖模式"
PRICE = 5
OFFERS = {"offer", "offer_exit"}


def _ids(field):
    return frozenset(map(int, field.split(","))) if field else frozenset()


@dataclass(frozen=True)
class Menu:
    raw: str
    stamina: int
    role: int
    unfinished: bool
    unlocked: frozenset
    passed: frozenset

    @classmethod
    def read(cls, raw):
        page, _, stamina, role, saved, players, levels, passed = raw.split("|")
        if page != "main" or saved not in ("0", "1"):
            raise _error("未确认红藤秘弈活动页。")
        available = _ids(players)
        unlocked = frozenset(k for k in _ids(levels) if k in ROOMS and k // 100 in available)
        return cls(raw, int(stamina), int(role), saved == "1", unlocked, _ids(passed))


class RedVineTask:
    def __init__(self, target, log=print):
        self.game = LiveCampaign(target, log)
        self.live = self.game.live

    def _wait(self, pages, *, previous=None, timeout=45):
        deadline = monotonic() + timeout
        last = ""
        while monotonic() < deadline:
            raw = self.live._request(query.READ)
            if raw.partition("|")[0] in pages and raw == last and raw != previous:
                return raw
            last = raw
            sleep(.025 if raw.partition("|")[0] in pages and raw != previous else .065)
        raise _error(f"等候界面超时，最后状态为 {last[:96]}。")

    def _send(self, raw, action, arg=0):
        self.live._ready(query.ready(raw, action, arg), timeout=5)
        self.live._request(query.click(raw, action, arg), write=True)
        self.live.log(dict(event="navigation", action=action, arg=arg))

    def _select(self, menu, level):
        if menu.unfinished or level not in menu.unlocked:
            raise _error("存在未完成的对局或关卡尚未解锁。")
        for _ in range(6):
            if menu.role == level // 100:
                break
            self._send(menu.raw, "right")
            updated = Menu.read(self._wait({"main"}, previous=menu.raw, timeout=8))
            if updated.role == menu.role or updated.unfinished or level not in updated.unlocked:
                raise _error("切换角色后进度不符。")
            menu = updated
        if menu.role != level // 100:
            raise _error("未找到指定角色。")
        self._send(menu.raw, "open")
        page = self._wait({"levels"})
        _, _, _, selected, _, saved = page.split("|")
        if saved != "0" or int(selected) // 100 != level // 100:
            raise _error("角色或存档已改变。")
        if int(selected) != level:
            self._send(page, "tab", level)
            page = self._wait({"levels"}, previous=page, timeout=8)
        _, _, _, selected, _, saved = page.split("|")
        if int(selected) != level or saved != "0":
            raise _error("选关结果不符，未开始。")
        return page

    def finish(self, result, copies=0):
        """Return to the activity. A claim must have an exact, confirmed debit."""
        if type(copies) is not int or not 0 <= copies <= 100:
            raise _error("无效的领取份数。")
        raw = self._wait({"summary", "exit"} | OFFERS, timeout=90)
        spent = 0
        before = None
        last_count = None
        for _ in range(104):
            phase, _, stamina, rid, score, won, n, maximum, cost = raw.split("|")
            stamina, n, maximum, cost = map(int, (stamina, n, maximum, cost))
            # The client calls a regular clear a success even after losing in
            # Red Vine's End. This is only eligible for skipping, never payment.
            level, index = divmod(int(rid), 100)
            room = ROOMS.get(level)
            regular_only = (room and 0 < room.hell_start <= index <= len(room.targets)
                            and not result["won"] and won == "1"
                            and int(score) < room.targets[index-1] == result.get("target"))
            if ((int(rid), int(score)) != (result["round_id"], result["score"])
                    or not regular_only and int(won) != int(result["won"])):
                raise _error("结算回合、分数或胜负与本局不符。")
            if phase == "exit":
                if spent:
                    self._confirm(result, copies, before, stamina, spent)
                self._send(raw, "exit")
                menu = Menu.read(self._wait({"main"}))
                return menu, spent
            if phase == "summary":
                self._send(raw, "continue")
                raw = self._wait({"exit"} | OFFERS)
                continue
            if not copies or not result["won"]:
                self._send(raw, "skip")
                if phase == "offer_exit":
                    raw = self._wait({"main", "exit"})
                    if raw.startswith("main|"):
                        return Menu.read(raw), 0
                    continue
            else:
                if not copies <= n <= maximum <= 100 or cost != n * PRICE or stamina < copies * PRICE:
                    raise _error("可领取份数、费用或空闲行程不符，未领取。")
                if last_count is not None and (n, maximum) != last_count:
                    raise _error("领取份数变化异常，未领取。")
                if n > copies:
                    self._send(raw, "reduce", copies)
                    last_count = (n - 1, maximum)
                    raw = self._wait({phase}, previous=raw, timeout=6)
                    continue
                before = stamina
                self._send(raw, "claim", copies)
                spent = cost
            # Even when the other button says 跳过并退出, claiming still leads
            # to the separate 退出 / 重新挑战 page with the new balance.
            raw = self._wait({"exit"})
        raise _error("结算步骤超出预期。")

    def _confirm(self, result, copies, before, after, spent):
        if before - after != spent:
            raise _error("领取后空闲行程扣费不符，停止且不重发。")
        self.live.log(dict(event="claim_confirmed", round_id=result["round_id"], copies=copies,
                           stamina_before=before, stamina_after=after, stamina_cost=spent))

    def run(self, mode=CLEAR, stage=101, times=1, copies=1):
        if (mode not in (CLEAR, FARM) or type(stage) is not int or stage not in ROOMS
                or type(times) is not int or times < 0 or type(copies) is not int or not 1 <= copies <= 100):
            raise _error("请检查模式、关卡编号、次数和领取份数。")
        stats = dict(task_mode=mode, rounds=0, claims=0, copies_claimed=0, stamina_spent=0, last=None)
        with self.live.target.operation():
            menu = Menu.read(self._wait({"main"}, timeout=8))
            while True:
                stats.update(stamina=menu.stamina, passed=sorted(menu.passed))
                if menu.unfinished:
                    return dict(stats, reason="unfinished")
                if mode == CLEAR:
                    pending = set(ROOMS).difference(menu.passed)
                    if not pending:
                        return dict(stats, reason="all_cleared")
                    choices = pending.intersection(menu.unlocked)
                    if not choices:
                        return dict(stats, reason="locked")
                    level = min(choices)
                else:
                    level = stage
                    if times and stats["claims"] >= times:
                        return dict(stats, reason="count_reached")
                    if level not in menu.unlocked:
                        return dict(stats, reason="locked")
                    if menu.stamina < PRICE * copies:
                        return dict(stats, reason="insufficient_stamina")
                page = self._select(menu, level)
                _, _, stamina, _, price, _ = page.split("|")
                if mode == FARM and (int(price) != PRICE or int(stamina) < PRICE * copies):
                    self._send(page, "back")
                    current = Menu.read(self._wait({"main"}))
                    return dict(stats, stamina=current.stamina,
                                reason="cost_changed" if int(price) != PRICE else "insufficient_stamina")
                self._send(page, "start", level)
                results = self.game.play(expected_level=level)
                last = results[-1]
                menu, spent = self.finish(last, copies if mode == FARM else 0)
                stats["rounds"] += 1
                stats["claims"] += int(spent > 0)
                stats["copies_claimed"] += copies if spent else 0
                stats["stamina_spent"] += spent
                stats.update(last=dict(last, level=level, claimed=bool(spent), stamina_cost=spent,
                                       copies_claimed=copies if spent else 0),
                             stamina=menu.stamina, passed=sorted(menu.passed))
                if not last["won"]:
                    return dict(stats, reason="lost")
                if mode == CLEAR and level not in menu.passed:
                    return dict(stats, reason="progress_unconfirmed")
                if mode == FARM and not spent:
                    return dict(stats, reason="reward_unavailable")
