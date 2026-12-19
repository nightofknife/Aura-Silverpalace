"""Seedable single-round simulator. Only public information is exposed to agents."""
from collections import Counter
from dataclasses import dataclass, replace
from functools import lru_cache
from itertools import combinations
from random import Random

from .score import Card, Joker, score, rank


@dataclass(frozen=True)
class Observation:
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
    played: tuple = ()
    deck_counts: tuple = ()
    previous_kind: int = 0
    marked_played: int = 0
    exposed: tuple[Card, ...] = ()


@lru_cache(maxsize=16)
def subsets(n):
    return tuple(slots for k in range(1, min(5, n) + 1) for slots in combinations(range(n), k))


def legal_actions(s):
    if s.score >= s.target or not s.hands or not s.hand:
        return
    for slots in subsets(len(s.hand)):
        yield "play", slots
        if s.discards and s.deck_count:
            yield "discard", slots


def context(s):
    return dict(hands_left=s.hands, discards_left=s.discards, money=s.money, deck_left=s.deck_count,
                played=dict(getattr(s, "played", ())), deck_counts=dict(getattr(s, "deck_counts", ())) or None,
                previous_kind=getattr(s, "previous_kind", 0), marked_played=getattr(s, "marked_played", 0))


def reward(s, points):
    """Normalized progress and first crossing bonus. No reward for a repeated win."""
    gain = min(points, s.target - s.score) / s.target
    return gain + (1 + 0.04 * (s.hands - 1) if s.score + points >= s.target else 0)


class RoundEnv:
    """reset(seed) -> observation. step((op, slots)) -> obs, reward, done, info.

    State across a campaign is passed by value. Card identity lives in indices
    so a copied card can be destroyed without deleting every equal card.
    """
    def __init__(self, *, deck, target, hands=4, discards=4, hand_limit=8,
                 levels=None, jokers=(), money=0, round_id=0, played=None):
        self.initial = tuple(deck)
        if min(target, hands, hand_limit, len(self.initial)) < 1 or min(discards, money) < 0:
            raise ValueError("Invalid round configuration")
        self.limit = hand_limit
        self.start = Observation((), {**dict.fromkeys(range(4, 13), 1), **(levels or {})},
                                 tuple(jokers), 0, target, hands, discards, money, round_id, 0,
                                 tuple((played or {}).items()))

    @classmethod
    def from_campaign(cls, campaign):
        return cls(played=getattr(campaign, "played", None), **{key: getattr(campaign, key) for key in
                      ('deck', 'target', 'hands', 'discards', 'hand_limit', 'levels',
                       'jokers', 'money', 'round_id')})

    @property
    def deck(self):
        return tuple(c for c in self.cards if c is not None)

    def reset(self, seed):
        self.rng = Random(seed)
        self.cards = list(self.initial)
        self.pile = list(range(len(self.cards)))
        self.rng.shuffle(self.pile)
        self.held = []
        self.done = False
        self.state = replace(self.start, levels=self.start.levels.copy())
        self._draw()
        return self.state

    def _draw(self):
        while self.pile and len(self.held) < self.limit:
            self.held.append(self.pile.pop())
        self.held.sort(key=lambda i: (-rank(self.cards[i]), self.cards[i].suit))
        self.state = replace(self.state, hand=tuple(self.cards[i] for i in self.held),
                             deck_count=len(self.pile),
                             deck_counts=tuple(Counter(c.buff for c in self.deck).items()))

    def step(self, action):
        s = self.state
        op, slots = action
        if (self.done or op not in ('play', 'discard') or not 1 <= len(slots) <= 5
                or any(type(i) is not int or not 0 <= i < len(s.hand) for i in slots)
                or len(set(slots)) != len(slots) or (op == 'discard' and not (s.discards and self.pile))):
            raise ValueError("Illegal or stale round action")
        result = None
        if op == "play":
            result = score(s.hand, slots, s.levels, s.jokers, **context(s), rng=self.rng)
            if result.unsupported:
                raise ValueError(f"Unmodelled score effects: {result.unsupported}")
            levels, history = s.levels.copy(), dict(s.played)
            history[result.kind] = history.get(result.kind, 0) + 1
            for kind in result.level_ups:
                levels[kind] = levels.get(kind, 1) + 1
            for i, buff in result.buff_updates:
                self.cards[self.held[i]] = replace(s.hand[i], buff=buff)
            for i in result.destroyed:
                self.cards[self.held[i]] = None
            self.state = replace(s, score=s.score + result.points, hands=s.hands - 1,
                                 jokers=result.jokers, money=s.money + result.money_delta,
                                 levels=levels, played=tuple(history.items()), previous_kind=result.kind,
                                 discards=s.discards + result.extra_discards,
                                 marked_played=s.marked_played + sum(bool(s.hand[i].buff) for i in slots))
        else:
            ids = [j.id for j in s.jokers]
            faces = len(slots) if 31 in ids else sum(s.hand[i].number in (11, 12, 13)
                                                   and s.hand[i].buff != 8 for i in slots)
            bonus = 5 * ids.count(25) if sum(bool(s.hand[i].buff) for i in slots) >= 2 else 0
            jokers = tuple(replace(j, chips=j.chips + 5 * faces) if j.id == 22 else j for j in s.jokers)
            self.state = replace(s, discards=s.discards - 1, jokers=jokers, money=s.money + bonus)
        exposed = tuple(self.cards[self.held[i]] for i in slots if self.cards[self.held[i]] is not None)
        self.state = replace(self.state, exposed=s.exposed + exposed)
        self.held = [idx for i, idx in enumerate(self.held) if i not in slots]
        won = self.state.score >= s.target
        self.done = won or self.state.hands == 0 or not (self.held or self.pile)
        if self.done:
            self.state = replace(self.state, hand=tuple(self.cards[i] for i in self.held),
                                 deck_counts=tuple(Counter(c.buff for c in self.deck).items()))
        else:
            self._draw()
        return self.state, reward(s, self.state.score - s.score), self.done, {"won": won, "result": result}
