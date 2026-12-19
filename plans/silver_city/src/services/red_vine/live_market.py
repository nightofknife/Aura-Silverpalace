"""Execute the learned actor on the observed inventory, never a simulated shop roll."""
from dataclasses import dataclass
from time import monotonic, sleep

from .campaign import Campaign
from .campaign_data import Offer, PLANET_TARGET, ROOMS
from .env import Observation
from .live import _error, _snapshot
from . import live_market_query as query, live_query, market
from .joint import JointPolicy
from .score import Card, Joker
from ..virtual_pointer import PointerGesture, probe_service


@dataclass
class Frame:
    raw: str
    stamp: str
    mask: str
    campaign: Campaign
    counts: tuple


def decode(raw):
    h, mask, lv, js, seals, items, cost, counts, limit = raw.split('|')
    stamp = bytes.fromhex(h).decode()
    page, _, rid, _, money, *_ = stamp.split('|')
    level, index = divmod(int(rid), 100)
    jokers, eternal = [], []
    for row in js.split(';') if js else ():
        idx, edition, chips, mult, factor, tag = row.split(',')
        jokers.append(Joker(int(idx), int(edition), float(chips), float(mult), float(factor)))
        eternal.append(bool(int(tag)))
    ts = tuple(Offer(*map(int, row.split(','))) for row in seals.split(';') if row)
    distribution = tuple(map(int, counts.split(',')))
    if (len(distribution) != 9 or min(distribution) < 0 or not 1 <= sum(distribution) <= 256
            or len(lv.split(',')) != 9 or page not in ('run','shop')):
        raise _error("牌组数据无效。")
    # Only public totals are needed by the actor. Never use the simulated deck to deal.
    c = Campaign(level, round_index=index, money=int(money), jokers=tuple(jokers),
                 joker_limit=int(limit) if page == 'shop' else None,
                 levels=dict(enumerate(map(int, lv.split(',')), 4)), eternal=tuple(eternal),
                 consumables=ts, deck=tuple(Card(1, 1, k) for k,n in enumerate(distribution) for _ in range(n)))
    if page == 'shop':
        c.phase = 'shop'
        c.refresh_cost = int(cost)
        offers = []
        for row in items.split(';'):
            typ, idx, ed, tag, sold = map(int, row.split(','))
            offers.append(None if sold else Offer(typ, idx, ed, bool(tag)))
        if len(offers) != 4 or c.refresh_cost <= 0:
            raise _error("商店商品不完整。")
        c.offers = tuple(offers)
    return Frame(raw, stamp, mask, c, tuple(enumerate(distribution)))


class LiveMarket:
    def __init__(self, live):
        self.live = live
        self.policy = JointPolicy()
        self.observer = None
        self.fast_animation = False
        self.reset_run()

    def reset_run(self):
        self.last = None
        self.exposed = ()
        self.exposed_round = None
        self.extra_stones = 0
        self.played = {}
        self.previous_kind = self.marked_played = 0
        self.reset_speed()

    def reset_speed(self):
        self.initial_speed = None

    def _sync_speed(self, stamp, wanted):
        """Use the game's toggle and confirm it. Never resend a toggle."""
        deadline = monotonic() + 3
        sent = False
        while monotonic() < deadline:
            value = self.live._request(live_query.SCALE)
            if value in ('1', '2'):
                current = int(value)
                if self.initial_speed is None:
                    self.initial_speed = current
                if current == wanted:
                    if wanted == 1:
                        self.initial_speed = None
                    return
                if not sent:
                    self.live._request(live_query.speed(stamp, current), write=True)
                    sent = True
                    continue
            elif not value.startswith("wait/"):
                raise _error("无法识别游戏动画倍速。")
            sleep(.035)
        raise _error("动画倍速未确认。")

    def _account_for_stones(self, f, state=None):
        """Correct the public deck summary when it omits generated stones.

        At the first deal of 20104–20114 the hand plus draw count grew from
        53 to 63 with informant 39. The persistent summary stayed at 52.
        Never consult the face or order of a hidden card.
        """
        c = f.campaign
        if state is not None and state.round_id != self.exposed_round:
            previous = self.exposed_round
            self.exposed_round = state.round_id
            self.exposed = ()
            self.previous_kind = self.marked_played = 0
            if previous != state.round_id - 1 or c.round_index == 1:
                self.extra_stones = 0
                self.played.clear()
            if (state.score == 0 and state.hands == c.hands and state.discards == c.discards
                    and (self.extra_stones or any(j.id == 39 for j in c.jokers))):
                size = len(state.hand) + state.deck_count
                if size <= 256:
                    self.extra_stones = max(0, size - len(c.deck))
        if not self.extra_stones or self.exposed_round not in (c.round_id, c.round_id - 1):
            return
        # Only adjust the model's view. f.raw is the exact UI receipt.
        if state is None:
            if c.round_index > 1 and c.round_id == self.exposed_round + 1:
                c.deck += (Card(1, 1, buff=8),) * self.extra_stones
        else:
            counts = dict(f.counts)
            counts[8] += self.extra_stones
            f.counts = tuple(counts.items())

    def _choose(self, f, phase, obs=None):
        if self.exposed_round in (f.campaign.round_id, f.campaign.round_id - 1):
            f.campaign.played = self.played.copy()
        ranked = self.policy.inventory(f.campaign, phase, obs)
        action, logit = ranked[0]
        op, slot, other, mask = action
        self.live.log(dict(phase=phase, round_id=f.campaign.round_id, op=market._NAMES[op],
                           slot=slot, other=other, mask=mask, logit=logit, options=len(ranked)))
        if self.observer:
            self.observer.market(f, phase, ranked)
        return action

    def read(self, rid, *, accept=lambda f: True, timeout=12):
        deadline = monotonic() + timeout
        previous = None
        while monotonic() < deadline:
            raw = self.live._request(query.READ)
            if not raw.startswith('wait') and raw == previous:
                f = decode(raw)
                if f.campaign.round_id != rid:
                    raise _error("商店或牌桌回合已变。")
                if accept(f):
                    return f
            delay = .065 if raw.startswith('wait') or raw == previous else .018
            previous = raw
            sleep(delay)
        raise _error("无法确认商店或手牌变化。")

    def _click(self, f, op, slot=0, price=0):
        # A purchased item is visible in inventory before its button has
        # finished moving into the slot. Poll bounds before opening it.
        if op in ('joker', 'seal', 'sell', 'sell_seal', 'use'):
            self.live._ready(query.ready(f.raw, op, slot, price))
        self.live._request(query.click(f.raw, op, slot, price), write=True)

    def _buy(self, f, slot):
        c = f.campaign
        item = c.offers[slot]
        if item is None or c.money < item.price:
            raise _error("目标已售出或线索不足。")
        if item.item_type == 1 and len(c.jokers) >= c.max_jokers:
            raise _error("知情者已满，未发送购买。")
        if item.item_type == 3 and len(c.consumables) >= 2:
            raise _error("印章已满，未发送购买。")
        self._click(f, 'buy', slot, item.price)

        def bought(updated):
            new = updated.campaign
            if (new.phase != 'shop' or new.money != c.money-item.price
                    or new.offers != c.offers[:slot] + (None,) + c.offers[slot+1:]):
                return False
            if item.item_type == 1:
                def ids(state):
                    return [(j.id, j.edition) for j in state.jokers]
                return (ids(new) == ids(c) + [(item.item_id, item.edition)]
                        and new.eternal == c.eternal + (item.eternal,))
            if item.item_type == 2:
                k = PLANET_TARGET[item.item_id]
                return new.levels[k] == c.levels[k]+1
            return new.consumables == c.consumables + (item,)

        return self.read(c.round_id, accept=bought)

    def _sell(self, f, slot, seal=False):
        c = f.campaign
        if not seal and c.eternal[slot]:
            raise _error("不能出售宿命知情者。")
        j = None if seal else c.jokers[slot]
        item = c.consumables[slot] if seal else Offer(1,j.id,j.edition)
        self._click(f, 'seal' if seal else 'joker', slot, item.sale)
        self._click(f, 'sell_seal' if seal else 'sell', slot, item.sale)
        def sold(updated):
            new = updated.campaign
            if new.money != c.money+item.sale or new.offers != c.offers:
                return False
            if seal:
                return new.consumables == c.consumables[:slot] + c.consumables[slot+1:]
            return new.jokers == c.jokers[:slot] + c.jokers[slot+1:]
        return self.read(c.round_id, accept=sold)

    def shop(self, stamp):
        rid = int(stamp.split('|')[2])
        f = self.read(rid)
        if f.stamp != stamp:
            raise _error("商店实例已变。")
        for _ in range(64):
            self._account_for_stones(f)
            c = f.campaign
            self.live.log(dict(event='shop', rid=rid, money=c.money, cost=c.refresh_cost,
                               joker_limit=c.max_jokers, eternal=c.eternal,
                               items=[(x.item_type,x.item_id,x.edition,x.price) if x else None for x in c.offers],
                               jokers=[j.id for j in c.jokers], seals=[t.item_id for t in c.consumables]))
            op, slot, other, _ = self._choose(f, 0)
            if op == market.PASS:
                break
            if op == market.REFRESH:
                self._click(f,'refresh', price=c.refresh_cost)
                f = self.read(rid, accept=lambda n: n.campaign.money == c.money-c.refresh_cost and
                              n.campaign.refresh_cost == c.refresh_cost+1)
            elif op in (market.BUY, market.REPLACE):
                if op == market.REPLACE:
                    f = self._sell(f,other)
                f = self._buy(f,slot)
            elif op in (market.SELL, market.SELL_SEAL):
                f = self._sell(f,slot,op==market.SELL_SEAL)
            else:
                raise _error("未知商店动作。")
        else:
            raise _error("商店操作过多。")
        op, slot, other, _ = self._choose(f, 1)
        if op == market.SWAP:
            self.swap(f,slot,other)
        elif op != market.PASS:
            raise _error("未知调序动作。")

    def swap(self, f, slot, other):
        # Use adjacent moves so insertion and exchange semantics coincide.
        lo, hi = sorted((slot, other))
        if lo == hi or not 0 <= lo < hi < len(f.campaign.jokers):
            raise _error("无效的调序位置。")
        self.live._check()
        status = probe_service(self.live.target)
        if status.get("ok"):
            move = self._drag
        elif status.get("code") == "pointer_incompatible":
            move = self._panel_move
        else:
            raise _error("无法确认虚拟指针状态。")
        for j in range(hi, lo, -1):
            f = move(f, j, j-1)
        for j in range(lo+1, hi):
            f = move(f, j, j+1)
        return f

    def _panel_move(self, f, src, dst):
        c = f.campaign
        before = list(zip(c.jokers, c.eternal, strict=True))
        if before[src] == before[dst]:
            return f
        expected = before.copy()
        expected[src], expected[dst] = expected[dst], expected[src]
        self.live._ready(query.panel_move(f.raw, src, dst))
        self.live._request(query.panel_move(f.raw, src, dst, send=True), write=True)
        def confirmed(updated):
            new = updated.campaign
            return (updated.stamp == f.stamp and new.offers == c.offers and new.money == c.money
                    and new.consumables == c.consumables and new.refresh_cost == c.refresh_cost
                    and list(zip(new.jokers, new.eternal, strict=True)) == expected)
        after = self.read(c.round_id, accept=confirmed, timeout=5)
        self.live._ready(query.panel_move(after.raw, src, dst))
        self.live.log(dict(event="drag", backend="card_panel", rid=c.round_id, src=src, dst=dst,
                           before=[j.id for j in c.jokers], after=[j.id for j in after.campaign.jokers]))
        return after

    def _drag(self, f, src, dst):
        c = f.campaign
        target = self.live.target
        expected = list(zip(c.jokers, c.eternal))
        expected[src], expected[dst] = expected[dst], expected[src]
        if expected[src] == expected[dst]:
            return f
        def points():
            raw = self.live._request(query.positions(f.raw))
            if raw.startswith("wait/"):
                return None
            rows = raw.split(';')
            coords = []
            for i, row in enumerate(rows):
                number, jid, x, y, w, h = map(float, row.split(','))
                if number != i+1 or jid != c.jokers[i].id or w < 4 or h < 4:
                    raise _error("知情者位置不匹配。")
                coords.append((round(x+w*.35),round(y+h*(.18 if i == min(src,dst) else .78))))
            if len(coords) != len(expected) or coords[src] == coords[dst]:
                raise _error("无法确认调序起点或终点。")
            return coords[src], coords[dst]
        deadline = monotonic() + 3
        previous = None
        while monotonic() < deadline:
            current = points()
            if current is not None and current == previous:
                start, end = current
                break
            previous = current
            sleep(.045)
        else:
            raise _error("调序位置仍在移动。")
        pid = target.binding.pid
        for point in (start,end):
            self.live._check()
            reply = PointerGesture('hit', *point).send(pid)
            if not reply.get('ok') or not reply.get('path_count') or reply.get('modal_count'):
                raise _error("知情者按钮被遮挡。")
        if (start,end) != points():
            raise _error("调序位置仍在移动。")
        self.live._check()
        result = PointerGesture('drag', *start, *end, duration_ms=860).send(pid)
        self.live.log(dict(event="drag", src=src, dst=dst, handled=result.get("up_handled")))
        return self.read(c.round_id, accept=lambda u:
                         u.campaign.money == c.money and u.campaign.offers == c.offers and
                         list(zip(u.campaign.jokers, u.campaign.eternal)) == expected, timeout=4)

    def _observation(self, s, frame):
        return Observation(**vars(s), deck_counts=frame.counts, exposed=self.exposed,
                           played=tuple(self.played.items()), previous_kind=self.previous_kind,
                           marked_played=self.marked_played)

    def before_hand(self, stamp, s):
        if self.fast_animation and self.initial_speed is None:
            self._sync_speed(stamp, 2)
        if self.observer:
            self.observer.before_hand(stamp, s)
        f = self.read(s.round_id)
        if f.stamp != stamp or f.mask != '0'*len(s.hand):
            raise _error("牌桌状态已变。")
        self._account_for_stones(f, s)
        obs = self._observation(s, f)
        self.last = obs
        self.last_frame = f
        if not f.campaign.consumables:
            return False
        op, slot, _, mask = self._choose(f, 2, obs)
        if op == market.PASS:
            return False
        if op != market.USE or mask >> len(s.hand):
            raise _error("印章决策无效。")
        selection = ['0'] * len(s.hand)
        for i in range(len(s.hand)):
            if mask & (1<<i):
                self.live._click(stamp, 'pick', ''.join(selection), index=i+1)
                selection[i]='1'
        ready = self.read(s.round_id)
        if (ready.stamp != stamp or ready.mask != ''.join(selection) or
                ready.campaign.consumables != f.campaign.consumables):
            raise _error("使用印章前的选择不符。")
        self._click(ready, 'seal', slot)
        self._click(ready, 'use', slot)
        seals = f.campaign.consumables
        after = self.read(s.round_id, accept=lambda updated:
                  updated.campaign.consumables == seals[:slot]+seals[slot+1:] and
                  '1' not in updated.mask)
        updated = _snapshot(after.stamp)
        self._account_for_stones(after, updated)
        self.live.log(dict(event="seal_used", round_id=s.round_id, sku=seals[slot].item_id,
                           money_before=s.money, money_after=updated.money))
        self.last = self._observation(updated, after)
        self.last_frame = after
        return True

    def decide(self, s):
        if self.last is None or self.last != self._observation(s, self.last_frame):
            raise _error("牌桌决策过期。")
        ranked = self.policy.hands(self.last, self.last_frame.campaign)
        m = ranked[0][0]
        if self.fast_animation and self.initial_speed == 1 and m.op == "play":
            level, index = divmod(s.round_id, 100)
            final = index == len(ROOMS[level].targets)
            winning = s.score + m.points >= s.target
            if (final and winning) or (s.hands == 1 and (final or not winning)):
                self._sync_speed(self.last_frame.stamp, 1)
        if self.observer:
            self.observer.hand(self.last_frame, ranked)
        self.live.log(dict(event="prediction", op=m.op, points=m.points, kind=m.kind, slots=m.slots,
                            deck_counts=self.last.deck_counts, played=self.last.played,
                            previous_kind=self.last.previous_kind, marked_played=self.last.marked_played))
        # There is no next decision unless the UI confirms the hand was spent.
        self.exposed += tuple(s.hand[i] for i in m.action[1])
        if m.action[0] == "play":
            self.played[m.kind] = self.played.get(m.kind, 0) + 1
            self.previous_kind = m.kind
            self.marked_played += sum(bool(s.hand[i].buff) for i in m.action[1])
        return m.action
