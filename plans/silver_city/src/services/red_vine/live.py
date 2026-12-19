"""One round at a time, using the already attached background UMG bridge."""
from dataclasses import asdict, dataclass
from math import isfinite
from time import monotonic, sleep

from packages.aura_core.scheduler.operation_scope import current_operation_scope
from .....aura_base.src.platform.contracts import TargetRuntimeError
from .. import bridge_io
from . import live_query, navigation_query
from .campaign_data import ROOMS
from .score import Card, Joker, base_score, recognize


_TITLES = dict(enumerate(("族中秘闻", "四家族", "三二互证", "同族", "连环",
                          "三方", "双发", "成对", "散证"), 4))


@dataclass(frozen=True)
class Snapshot:
    hand: tuple[Card, ...]
    levels: dict[int, int]
    jokers: tuple[Joker, ...]
    score: int
    target: int
    hands: int
    discards: int
    money: int
    round_id: int
    deck_count: int


def _error(reason):
    return TargetRuntimeError("red_vine_stop", f"红藤秘弈已停止，未重发操作。{reason}")


class MissingClickReceipt(TargetRuntimeError):
    """The submitted action may have happened. It must not be sent again."""

    def __init__(self):
        super().__init__("red_vine_stop", "红藤秘弈已停止，未重发操作。桥接响应未确认。")


def _numbers(row, ints, floats):
    fields = row.split(",")
    if len(fields) != ints + floats:
        raise ValueError("field count")
    values = tuple(map(int, fields[:ints])) + tuple(map(float, fields[ints:]))
    if not all(map(isfinite, values)):
        raise ValueError("non-finite")
    return values


def _snapshot(stamp):
    try:
        phase, _, rid, points, money, goal, hands, discards, deck, cards, jokers, levels = stamp.split("|")
        s = Snapshot(
            tuple(Card(*_numbers(c, 5, 2)) for c in cards.split(";")),
            dict(enumerate(_numbers(levels, 9, 0), 4)),
            tuple(Joker(*_numbers(j, 2, 3)) for j in jokers.split(";") if j),
            int(points), int(goal), int(hands), int(discards), int(money), int(rid), int(deck),
        )
        if (phase != "run" or not 1 <= len(s.hand) <= 32 or not 0 <= s.score < s.target
                or s.hands < 1 or s.discards < 0 or s.deck_count < 0 or min(s.levels.values()) < 1):
            raise ValueError("inactive hand")
        if any(c.number not in range(1, 14) or c.suit not in range(1, 5) or c.buff not in range(9)
               or c.edition not in range(6) or c.seal != 0 for c in s.hand):
            raise ValueError("unknown card")
        if any(j.id not in range(1, 73) or j.edition not in range(6) for j in s.jokers):
            raise ValueError("unknown informant")
        return s
    except ValueError as exc:
        raise _error("牌桌数据不完整。") from exc


def _preview(s, slots):
    kind, _ = recognize(s.hand, slots, s.jokers)
    if kind not in _TITLES:
        raise _error("未知牌型。")
    level = s.levels[kind]
    return (f"{_TITLES[kind]} {level}级", *base_score(kind, level))


class Live:
    """A decision callback returns ('play' or 'discard', zero-based slots).

    No purchases, settlement or reward commands exist. On any uncertain
    response stop immediately, including partially selected hands.
    """

    def __init__(self, target, log=print):
        self.target = target
        self.binding = target.binding.pid, target.binding.hwnd
        self.log = log
        self._cursor_until = 0.

    def transition(self):
        self._cursor_until = monotonic() + 4.5

    def waiting_delay(self, default):
        return .005 if monotonic() < self._cursor_until else default

    def _check(self):
        scope = current_operation_scope()
        if scope is not None:
            scope.checkpoint()
        self.target.ensure_valid()
        if (self.target.binding.pid, self.target.binding.hwnd) != self.binding:
            raise _error("游戏窗口已变更。")
        if self.target.is_foreground() or self.target.is_minimized():
            raise _error("游戏需要失焦且未最小化。")

    def _request(self, source, write=False):
        self._check()
        maintain = (not write and source in (live_query.READ, navigation_query.READ)
                    and monotonic() < self._cursor_until)
        script = navigation_query.CURSOR + source if maintain else source
        line = ("E 750 " + " ".join(script.splitlines()) + "\n").encode()
        reply = bridge_io.exchange(self.binding[0], line, operation="red_vine_ui", kind="red_vine",
                                   timeout_ms=1100, mutating=write or maintain)
        self._check()
        value = reply.get("result")
        # During a level load the game thread can miss a read deadline.
        # Only the page polling loop may try again, never a click or a guard.
        if (not write and source in (live_query.READ,navigation_query.READ) and reply.get("ok") is False
                and reply.get("reason") in ("timeout", "bridge_busy")):
            return "wait/" + reply["reason"]
        if reply.get("ok") is not True or not isinstance(value, str):
            if write and reply.get("reason") in ("timeout", "bridge_busy", None):
                raise MissingClickReceipt()
            raise _error("桥接响应未确认。")
        # Only this exact play guard returns before the button event. A lost
        # receipt, a different selection or an unknown result stays terminal.
        if write and value == "X/preview" and "local action,index='play'," in source:
            return value
        if value.startswith(("stop/", "X/")) or (write and value != "sent"):
            raise _error(value[:100])
        return value

    def _ready(self, query, timeout=3):
        """Poll a read-only guard. The caller sends the action exactly once."""
        deadline = monotonic() + timeout
        while True:
            status = self._request(query)
            if status == "ready":
                return
            if not status.startswith("wait/") or monotonic() >= deadline:
                raise _error(f"按钮未就绪，最后状态 {status[:80]}。")
            sleep(.035)

    def _wait(self, phases, previous=None, op=None):
        """Only poll reads. Require a stable frame and acknowledgement of the action."""
        deadline = monotonic() + 45
        last = ""
        while monotonic() < deadline:
            raw = self._request(live_query.READ)
            phase = raw.partition("|")[0]
            if phase in phases and raw == last:
                stamp, mask = raw.rsplit("|", 1)
                if phase != "run":
                    return stamp
                s = _snapshot(stamp)
                if previous:
                    if s.round_id != previous.round_id or s.target != previous.target:
                        raise _error("回合已改变。")
                    if (s.hands, s.discards) == (previous.hands, previous.discards):
                        sleep(.065)
                        continue
                    if ((s.hands, s.discards) != (previous.hands - (op == "play"),
                                                 previous.discards - (op == "discard"))
                            or s.score < previous.score or (op == "discard" and s.score != previous.score)):
                        raise _error("次数或得分与操作不符。")
                if mask != "0" * len(s.hand):
                    raise _error("牌桌已有选牌。")
                return stamp
            last = raw
            sleep(self.waiting_delay(.018 if phase in phases else .065))
        raise _error(f"界面切换超时。最后状态 {last[:80]}")

    def _click(self, stamp, action, mask="", **args):
        request = live_query.click(stamp, mask, action, **args)
        deadline = monotonic() + 3
        while True:
            if action != "pick":
                self._ready(live_query.ready(stamp, mask, action, **args))
            reply = self._request(request, write=True)
            if reply == "sent":
                break
            if action != "play" or reply != "X/preview" or monotonic() >= deadline:
                raise _error("选牌预览未稳定。")
            sleep(.035)
        if action in live_query.TRANSITIONS:
            self.transition()

    def _act(self, stamp, s, op, slots):
        if (op not in ("play", "discard") or (op == "discard" and not (s.discards and s.deck_count))
                or not 1 <= len(slots) <= 5
                or any(type(i) is not int or not 0 <= i < len(s.hand) for i in slots)
                or len(set(slots)) != len(slots)):
            raise _error("策略给出了无效动作。")
        preview = _preview(s, slots) if op == "play" else ("", 0, 0)
        self.log({"event": "decision", "state": asdict(s), "op": op, "slots": slots, "preview": preview})
        mask = ["0"] * len(s.hand)
        for i in slots:
            # The bridge acknowledges each pick synchronously in _SEND.
            self._click(stamp, "pick", "".join(mask), index=i+1)
            mask[i] = "1"
        selection = "".join(mask)
        self._click(stamp, op, selection, preview=preview)

    def _report(self, s):
        deadline = monotonic() + 5
        while monotonic() < deadline:
            raw = self._request(live_query.REPORT)
            if raw != "wait":
                total, delta, target, count, *steps = raw.split("|")
                if int(total) > s.score and int(total) == s.score + int(delta) and int(target) == s.target:
                    self.log({"event": "score", "total": int(total), "delta": int(delta),
                              "step_count": int(count), "steps": steps})
                    return int(total)
            sleep(.04)
        raise _error("未确认本手计分。")

    def play_round(self, decide, *, before_shop=None, before_hand=None, return_on_win=False,
                   initial_stamp=None):
        """Run one round, optionally delegating purchases and seal use.

        before_shop(stamp) runs once before advancing. before_hand(stamp, s)
        returns True after a confirmed seal use, otherwise False or None.
        After each change use a fresh frame, even after the second seal.
        return_on_win leaves every post-round panel to the caller.
        """
        with self.target.operation():
            # Campaign transitions already returned two matching reads. Every
            # mutating call still compares the complete current stamp in Lua.
            stamp = initial_stamp or self._wait({"shop", "opponent", "run"})
            rid = int(stamp.split("|")[2])
            goal = None
            if stamp.startswith("shop|"):
                if before_shop is not None:
                    self._check()
                    before_shop(stamp)
                    stamp = self._wait({"shop"})
                    if int(stamp.split("|")[2]) != rid:
                        raise _error("商店操作后回合编号已改变。")
                self.log({"event": "next", "round_id": rid})
                self._click(stamp, "next")
                stamp = self._wait({"opponent", "run"})
            if stamp.startswith("opponent|"):
                if int(stamp.split("|")[2]) != rid:
                    raise _error("对手界面的回合编号已改变。")
                goal = int(stamp.split("|")[-1])
                self.log({"event": "opponent", "target": goal})
                self._click(stamp, "continue")
                stamp = self._wait({"run"})
            plays = discards = 0
            for _ in range(32):
                s = _snapshot(stamp)
                if s.round_id != rid or (goal is not None and goal != s.target):
                    raise _error("关卡或对手分数已改变。")
                if before_hand is not None:
                    for _seal in range(2):
                        self._check()
                        changed = before_hand(stamp, s)
                        if changed is False or changed is None:
                            break
                        if changed is not True:
                            raise _error("印章操作结果不明。")
                        stamp = self._wait({"run"})
                        updated = _snapshot(stamp)
                        if ((updated.round_id, updated.target, updated.score, updated.hands, updated.discards)
                                != (s.round_id, s.target, s.score, s.hands, s.discards)):
                            raise _error("印章操作后回合、分数或次数已改变。")
                        s = updated
                op, slots = decide(s)
                self._act(stamp, s, op, tuple(slots))
                plays += op == "play"
                discards += op == "discard"
                total = self._report(s) if op == "play" else s.score
                result = {"round_id": rid, "score": total, "target": s.target,
                          "plays": plays, "discards": discards, "won": total >= s.target}
                if result["won"]:
                    room = ROOMS.get(rid // 100)
                    if (return_on_win or not room or rid % 100 >= len(room.targets)
                            or rid % 100 + 1 == room.hell_start):
                        return result
                    victory = self._wait({"victory"})
                    if int(victory.split("|")[2]) != rid + 1 or int(victory.split("|")[3]) != total:
                        raise _error("胜利页分数不匹配。")
                    self._click(victory, "continue")
                    shop = self._wait({"shop"})
                    result["next_round_id"] = int(shop.split("|")[2])
                    if result["next_round_id"] != rid + 1:
                        raise _error("商店回合编号不匹配。")
                    result["money"] = int(shop.split("|")[4])
                    return result
                if op == "play" and s.hands == 1:
                    return result
                stamp = self._wait({"run"}, previous=s, op=op)
                if _snapshot(stamp).score != total:
                    raise _error("牌桌与计分记录不一致。")
            raise _error("超出单轮操作上限。")
