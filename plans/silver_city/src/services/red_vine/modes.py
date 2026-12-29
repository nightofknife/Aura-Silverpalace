"""Reach Red Vine from the world or use its existing menu. Only farming may spend stamina."""
from dataclasses import dataclass
from time import monotonic, sleep

from .....aura_base.src.platform.contracts import TargetRuntimeError
from . import public_query as wire, world
from .campaign_data import ROOMS
from .live import MissingClickReceipt, _error
from .live_campaign import LiveCampaign

CLEAR = "通关模式"
SINGLE = "单局模式"
FARM = "领奖模式"
PRICE = 5
OFFERS = {"offer", "offer_exit"}


def _ids(field):
    return frozenset(map(int, field.split(","))) if field else frozenset()


def _full_clear(level, result):
    """The activity's passed flag may cover just the regular rounds."""
    actual, index = divmod(result["round_id"], 100)
    targets = ROOMS[level].targets
    if actual != level or not 1 <= index <= len(targets):
        raise _error("结算关卡或回合编号不符。")
    target = targets[index - 1]
    if result.get("target", target) != target:
        raise _error("本轮目标分数与关卡不符。")
    return result["won"] and index == len(targets) and result["score"] >= target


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
    def __init__(self, target, log=print, *, skip_short_offer=False, before_claim=None, on_claim=None):
        self.game = LiveCampaign(target, log)
        self.live = self.game.live
        self.skip_short_offer = skip_short_offer
        self.before_claim = before_claim
        self.on_claim = on_claim
        self.offered_copies = None

    def session(self, paid=False):
        return self.live.session(paid=paid)

    def _wait(self, pages, *, previous=None, timeout=45):
        deadline = monotonic() + timeout
        last = ""
        while monotonic() < deadline:
            raw = self.live._request(wire.PAGE)
            if raw.partition("|")[0] in pages and raw == last and raw != previous:
                return raw
            last = raw
            sleep(self.live.waiting_delay(.025 if raw.partition("|")[0] in pages and raw != previous else .065))
        raise _error(f"等候界面超时，最后状态为 {last[:96]}。")

    def _send(self, raw, action, arg=0):
        self.live._ready(wire.nav(raw, action, arg, check=True), timeout=5)
        self.live._request(wire.nav(raw, action, arg), write=True)
        if "nav_" + action in wire.TRANSITIONS:
            self.live.transition()
        self.live.log(dict(event="navigation", action=action, arg=arg))

    def _entry(self, pages, *, activity_only=False):
        allowed = pages if activity_only else pages | {world.WORLD_PAGE}
        page = self._wait(allowed, timeout=8)
        if page != world.WORLD_PAGE:
            return page, None
        trip = world.RedVineTrip(self.live).enter()
        # A sent F is not an entry receipt. Wait for two matching activity reads.
        menu = self._wait({"main"}, timeout=12)
        self.live.log(dict(event="vine_entered", **trip))
        return menu, trip

    def return_to_world(self, menu):
        world.return_to_world(self.live, menu)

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
        try:
            self._send(menu.raw, "open")
        except MissingClickReceipt:
            # 303 opened its difficulty page before the bridge timed out.
            # Require two stable reads of the exact requested level. Never
            # repeat the click or infer any other operation from a timeout.
            page = self._wait({"levels"}, timeout=8)
            _, _, balance, selected, _, saved = page.split("|")
            if int(selected)!=level or saved!="0" or int(balance)<menu.stamina:
                raise
            self.live.log(dict(event="navigation_verified", action="open", level=level))
        else:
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

    def resume_saved(self):
        """Explicit opt-in from the world, activity or selected saved difficulty."""
        with self.live.target.operation(), self.session(paid=False):
            return self._resume_saved()

    def _resume_saved(self):
        page, trip = self._entry({"main", "levels"})
        if page.startswith("main|"):
            menu = Menu.read(page)
            if not menu.unfinished:
                if trip is not None:
                    self.return_to_world(menu)
                raise _error("当前没有未完成的对局。")
            self._send(page, "open_saved")
            page = self._wait({"levels"})
        _, _, _, selected, _, saved = page.split("|")
        level = int(selected)
        if saved != "1" or level not in ROOMS:
            raise _error("无法确认存档关卡。")
        self._send(page, "resume", level)
        return self.game.play(expected_level=level, continuing=True)

    def finish(self, result, copies=0):
        """Return to the activity. A claim must have an exact, confirmed debit."""
        if type(copies) is not int or not 0 <= copies <= 100:
            raise _error("无效的领取份数。")
        with self.live.target.operation(), self.live.session(paid=True if copies else None):
            return self._finish(result, copies)

    def _finish(self, result, copies):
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
            if copies and result["won"] and last_count is None and 1 <= n <= maximum <= 100 and cost == n * PRICE:
                self.offered_copies = n
                # An automatic plan can outlive a previous round's higher limit.
                # Decline a smaller verified offer. Never downsize a purchase.
                if self.skip_short_offer and n == maximum and copies > n:
                    copies = 0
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
                if self.before_claim is not None:
                    self.before_claim()
                self._send(raw, "claim", copies)
                spent = cost
            # Even when the other button says 跳过并退出, claiming still leads
            # to the separate 退出 / 重新挑战 page with the new balance.
            raw = self._wait({"exit"})
        raise _error("结算步骤超出预期。")

    def _confirm(self, result, copies, before, after, spent):
        if before - after != spent:
            raise _error("领取后空闲行程扣费不符，停止且不重发。")
        if self.on_claim is not None:
            self.on_claim(spent, copies)
        self.live.log(dict(event="claim_confirmed", round_id=result["round_id"], copies=copies,
                           stamina_before=before, stamina_after=after, stamina_cost=spent))

    def run(self, mode=CLEAR, stage=101, times=1, copies=1, auto_retry=False, *, activity_only=False):
        if (mode not in (CLEAR, SINGLE, FARM) or type(stage) is not int or stage not in ROOMS
                or type(times) is not int or times < 0 or type(copies) is not int or not 1 <= copies <= 100
                or type(auto_retry) is not bool or type(activity_only) is not bool):
            raise _error("请检查模式、关卡编号、次数、领取份数和自动续打开关。")
        self.offered_copies = None
        stats = dict(task_mode=mode, auto_retry=auto_retry, rounds=0, retries=0, claims=0,
                     copies_claimed=0, stamina_spent=0, last=None)
        with self.live.target.operation(), self.session(paid=mode == FARM):
            page, trip = self._entry({"main"}, activity_only=activity_only)
            if trip is not None:
                stats["navigation"] = trip
            reason, menu = self._rounds(Menu.read(page), stats, stage, times, copies)
            stats.update(reason=reason, stamina=menu.stamina, passed=sorted(menu.passed), state="activity")
            if activity_only:
                stats.update(unlocked=sorted(menu.unlocked), offered_copies=self.offered_copies)
            # A parent task that opened the activity owns its exit. Never
            # navigate away in the middle of a retry or on uncertain input.
            if not activity_only and (trip is not None or stats["rounds"]):
                try:
                    self.return_to_world(menu)
                except TargetRuntimeError as exc:
                    exc.detail["red_vine"] = dict(stats, state="return_unconfirmed")
                    raise
                stats["state"] = "world"
            return stats

    def _rounds(self, menu, stats, stage, times, copies):
        mode, auto_retry = stats["task_mode"], stats["auto_retry"]
        retry_level = None
        while True:
            if menu.unfinished:
                return "unfinished", menu
            # A regular clear can mark the level passed and unlock another
            # level. Finish the current challenge before reading that queue.
            if retry_level is not None:
                level = retry_level
            elif mode == CLEAR:
                pending = set(ROOMS).difference(menu.passed)
                if not pending:
                    return "all_cleared", menu
                choices = pending.intersection(menu.unlocked)
                if not choices:
                    return "locked", menu
                level = min(choices)
            else:
                level = stage
            if mode == FARM and times and stats["claims"] >= times:
                return "count_reached", menu
            if level not in menu.unlocked:
                return "locked", menu
            if mode == FARM and menu.stamina < PRICE * copies:
                return "insufficient_stamina", menu
            page = self._select(menu, level)
            _, _, stamina, _, price, _ = page.split("|")
            if mode == FARM and (int(price) != PRICE or int(stamina) < PRICE * copies):
                self._send(page, "back")
                current = Menu.read(self._wait({"main"}))
                return ("cost_changed" if int(price) != PRICE else "insufficient_stamina"), current
            self._send(page, "start", level)
            if retry_level is not None:
                stats["retries"] += 1
                self.live.log(dict(event="retry", level=level, retries=stats["retries"],
                                   previous_round=stats["last"]["round_id"]))
                retry_level = None
            results = self.game.play(expected_level=level)
            last = results[-1]
            full_clear = _full_clear(level, last)
            menu, spent = self.finish(last, copies if mode == FARM and full_clear else 0)
            stats["rounds"] += 1
            stats["claims"] += int(spent > 0)
            stats["copies_claimed"] += copies if spent else 0
            stats["stamina_spent"] += spent
            stats.update(last=dict(last, level=level, full_clear=full_clear, claimed=bool(spent), stamina_cost=spent,
                                   copies_claimed=copies if spent else 0),
                         stamina=menu.stamina, passed=sorted(menu.passed))
            if not full_clear:
                if auto_retry:
                    retry_level = level
                    continue
                return "lost", menu
            if mode == SINGLE:
                return "completed", menu
            if mode == CLEAR and level not in menu.passed:
                return "progress_unconfirmed", menu
            if mode == FARM and not spent:
                return "reward_unavailable", menu
