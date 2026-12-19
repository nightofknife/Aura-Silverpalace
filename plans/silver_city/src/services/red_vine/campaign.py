"""Offline red-vine run, including the boundaries between individual rounds.

Use Campaign(level_id, seed) to get starting conditions. After scoring a round,
pass the updated deck, balance and growing informants to finish_round. At the
shop call buy/refresh/sell, then next_round. All slot arguments are zero based.
No account rewards or stamina are simulated.

Known approximations: seeded slot-specific shop rolls (pass offers for replays),
interest of one per five clues up to five, no interest for role 4, and immediate
use of drinks. First-time tutorial shops and server-side unlocks are not inferred.
At the hell boundary, next_round means choosing to continue.
"""
from dataclasses import replace
from random import Random

from .campaign_data import Offer, PLANET_TARGET, ROOMS, initial_deck, roll_shop
from .score import Card, HANDS, new_joker


def _slot(seq, i):
    if type(i) is not int or not 0 <= i < len(seq):
        raise ValueError("Invalid slot")
    return seq[i]


def _offers(items):
    items = tuple(items)
    if len(items) != 4 or not all(isinstance(o, Offer) for o in items):
        raise ValueError("Expected four shop offers")
    return items


def _grow(joker, *, chips=0, factor=0):
    return replace(joker, chips=joker.chips + chips, factor=joker.factor + factor)


class Campaign:
    """One run. No implicit carry-over of state when starting a new level."""

    def __init__(self, level_id=104, seed=0, *, round_index=1, deck=None, money=None,
                 jokers=(), levels=None, eternal=(), consumables=(), drinks_used=0, played=None,
                 joker_limit=None):
        if level_id not in ROOMS:
            raise ValueError("Unknown level")
        self.room = ROOMS[level_id]
        if not 1 <= round_index <= len(self.room.targets):
            raise ValueError("Round is outside this level")
        self.level_id = level_id
        self.role = level_id // 100
        self.round_index = round_index
        self.rng = Random(seed)
        self.money = (15 if self.role == 1 else 5) if money is None else money
        self.deck = initial_deck(self.role) if deck is None else tuple(deck)
        self.jokers = tuple(jokers)
        self._base_slots = 5 + (self.role == 2) - (self.role == 5)
        if joker_limit is not None:
            # A live shop reports the current total, including owned bonuses.
            if type(joker_limit) is not int or not 1 <= joker_limit <= 11:
                raise ValueError("Invalid informant capacity")
            self._base_slots = joker_limit - self._slot_bonus()
        self.eternal = tuple(eternal) if eternal else (False,) * len(self.jokers)
        self.levels = dict.fromkeys(HANDS, 1)
        self.levels.update(levels or {})
        self.drinks_used = drinks_used
        self.played = dict(played or {})
        self.consumables = tuple(consumables)
        self.offers = ()
        self.refresh_cost = 4
        self.phase = "round"
        self.last_hands_left = None
        if not self.deck or self.money < 0 or self.drinks_used < 0:
            raise ValueError("Invalid starting deck or balance")
        if self.levels.keys() != HANDS.keys() or min(self.levels.values()) < 1:
            raise ValueError("Invalid hand levels")
        if len(self.consumables) > 2 or any(o.item_type != 3 for o in self.consumables):
            raise ValueError("Invalid seal inventory")
        if len(self.eternal) != len(self.jokers):
            raise ValueError("Missing informant tags")
        for j in self.jokers:
            Offer(1, j.id, j.edition)
        if len(self.jokers) > self.max_jokers:
            raise ValueError("Too many informants")

    @property
    def round_id(self):
        return 100 * self.level_id + self.round_index

    @property
    def target(self):
        return self.room.targets[self.round_index - 1]

    @property
    def in_hell(self):
        return 0 < self.room.hell_start <= self.round_index

    def _count(self, sku):
        return sum(j.id == sku for j in self.jokers)

    @property
    def hands(self):
        return 4 - (self.role == 2) - self._count(70)

    @property
    def discards(self):
        return 4 - self.room.discard_penalty + 3 * self._count(21) + self._count(49)

    @property
    def hand_limit(self):
        return 8 + 2 * (self.role == 5) + 2 * self._count(70) + self._count(48) - self._count(21)

    @property
    def max_jokers(self):
        return self._base_slots + self._slot_bonus()

    def _slot_bonus(self):
        return min(5, sum(j.edition == 5 for j in self.jokers))

    def _require(self, phase):
        if self.phase != phase:
            raise ValueError(f"Expected {phase}, got {self.phase}")

    def finish_round(self, score, hands_left, *, discards_left=None, money=None, deck=None,
                     jokers=None, offers=None, held=(), levels=None, played=None):
        """Return the clue bonus. Inputs precede end-of-round effects.

        Pass held for retained gold cards. Updated jokers must preserve slot order
        and identity so that eternal tags cannot migrate. The round ID advances
        before shopping, as observed in the 10415 -> 10416 transition.
        """
        self._require("round")
        if not 0 <= hands_left < self.hands or score < 0:
            raise ValueError("Invalid score or remaining plays")
        if self.role == 4 or self._count(23):
            if discards_left is None:
                raise ValueError("Remaining discards are required for this build")
        if discards_left is not None and discards_left < 0:
            raise ValueError("Negative discards")
        final_money = self.money if money is None else money
        final_jokers = self.jokers if jokers is None else tuple(jokers)
        final_levels = {**self.levels, **(levels or {})}
        if final_money < 0 or final_levels.keys() != HANDS.keys() or min(final_levels.values()) < 1:
            raise ValueError("Invalid money or hand levels")
        if [(j.id, j.edition) for j in final_jokers] != [(j.id, j.edition) for j in self.jokers]:
            raise ValueError("Unexpected inventory change during round")
        if offers is not None:
            offers = _offers(offers)
        self.money = final_money
        self.last_hands_left = hands_left
        self.jokers = final_jokers
        self.levels = final_levels
        if played is not None:
            self.played = dict(played)
        if deck is not None:
            self.deck = tuple(deck)
        if score < self.target:
            self.phase = "lost"
            return 0
        bonus = self.room.reward + hands_left
        # 401 still pays the regular unused-hand bonus. Its ability adds
        # another clue per unused hand and discard in place of interest.
        bonus += hands_left + discards_left if self.role == 4 else min(self.money // 5, 5)
        bonus += 3 * sum(c.buff == 6 for c in held)
        bonus += 4 * self._count(17) + self.drinks_used * self._count(43)
        first_play = hands_left == self.hands - 1
        if not first_play:
            bonus += 3 * self._count(55)
        self.jokers = tuple(
            _grow(j, factor=.3) if j.id == 23 and discards_left >= 3 else
            _grow(j, factor=.1) if j.id == 55 and first_play else j
            for j in self.jokers
        )
        self.money += bonus
        if self.round_index == len(self.room.targets):
            self.phase = "won"
        else:
            self.round_index += 1
            self.phase = "shop"
            self.refresh_cost = 4
            self.offers = offers if offers is not None else self._roll()
        return bonus

    def next_round(self):
        self._require("shop")
        for _ in range(self._count(39)):
            # Mixed rank/suit under the stone is a simulation assumption.
            self.deck += (Card(self.rng.randint(1, 13), self.rng.randint(1, 4), buff=8),)
            self.jokers = tuple(_grow(j, factor=.2) if j.id == 38 else j for j in self.jokers)
        self.offers = ()
        self.phase = "round"

    def _roll(self):
        return roll_shop(self.rng, self.room.shop_id, (j.id for j in self.jokers))

    def refresh(self, *, offers=None):
        self._require("shop")
        if self.money < self.refresh_cost:
            raise ValueError("Insufficient clues")
        self.offers = _offers(offers) if offers is not None else self._roll()
        self.money -= self.refresh_cost
        self.refresh_cost += 1
        self.jokers = tuple(_grow(j, chips=20, factor=.1) if j.id == 58 else j for j in self.jokers)

    def buy(self, slot):
        """Bought slots remain empty until the next refresh."""
        self._require("shop")
        item = _slot(self.offers, slot)
        if item is None or self.money < item.price:
            raise ValueError("Sold or insufficient clues")
        if item.item_type == 1:
            # Only the inventory before purchase grants space (10616, 5/5).
            if len(self.jokers) >= self.max_jokers:
                raise ValueError("No informant slot")
            self.jokers += (new_joker(item.item_id, item.edition),)
            self.eternal += (item.eternal,)
        elif item.item_type == 2:
            self.levels[PLANET_TARGET[item.item_id]] += 1
            self.drinks_used += 1
        else:
            if len(self.consumables) >= 2:
                raise ValueError("No seal slot")
            self.consumables += (item,)
        self.money -= item.price
        self.offers = self.offers[:slot] + (None,) + self.offers[slot + 1:]

    def sell_joker(self, slot):
        self._require("shop")
        j = _slot(self.jokers, slot)
        self.money += Offer(1, j.id, j.edition, self.eternal[slot]).sale
        self.jokers = self.jokers[:slot] + self.jokers[slot + 1:]
        self.eternal = self.eternal[:slot] + self.eternal[slot + 1:]

    def sell_consumable(self, slot):
        self._require("shop")
        self.money += _slot(self.consumables, slot).sale
        self.consumables = self.consumables[:slot] + self.consumables[slot + 1:]

    def use(self, slot, targets=(), *, hand_indices=()):
        """Apply a seal using indices in the persistent deck, among visible cards only.

        The caller owns the current hand and draw piles. Rebuild their indices
        after a removal. Copies are appended to the deck.
        """
        self._require("round")
        sku = _slot(self.consumables, slot).item_id
        indices = set(targets)
        if len(indices) != len(targets) or not indices.issubset(hand_indices):
            raise ValueError("Invalid hand selection")
        cards = [_slot(self.deck, i) for i in targets]
        limit = {1: 2, 2: 2, 4: 0, 5: 3, 6: 3, 7: 3, 8: 3, 18: 2}.get(sku, 1)
        if not int(limit > 0) <= len(cards) <= limit:
            raise ValueError("Invalid number of targets")
        if sku == 4:
            # Observed 7 -> 14, 56 -> 76 and two consecutive uses 73 -> 93 -> 113.
            self.money += min(self.money, 20)
        elif sku == 16:
            self.deck += tuple(cards)
            self.jokers = tuple(_grow(j, factor=.2) if j.id == 38 else j for j in self.jokers)
        elif sku == 18:
            if len(indices) == len(self.deck):
                raise ValueError("Cannot destroy the last card")
            faces = len(cards) if self._count(31) else sum(11 <= c.number <= 13 and c.buff != 8 for c in cards)
            self.jokers = tuple(
                _grow(j, chips=20 * len(cards)) if j.id == 65 else
                _grow(j, factor=.3 * faces) if j.id == 66 else j for j in self.jokers
            )
            self.deck = tuple(c for i, c in enumerate(self.deck) if i not in indices)
        else:
            if 5 <= sku <= 8:
                changes = {"suit": (3, 4, 2, 1)[sku - 5]}
            elif 13 <= sku <= 15:
                changes = {"edition": sku - 11}
            else:
                buff = {1: 1, 2: 2, 3: 3, 9: 8, 10: 5, 11: 4, 12: 6, 17: 7}[sku]
                changes = {"buff": buff, "buff_value": 4 if buff == 1 else 0}
            self.deck = tuple(replace(c, **changes) if i in indices else c for i, c in enumerate(self.deck))
        self.jokers = tuple(_grow(j, factor=.1) if j.id == 16 else j for j in self.jokers)
        self.consumables = self.consumables[:slot] + self.consumables[slot + 1:]
