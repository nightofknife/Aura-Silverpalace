"""Offline scoring experiment for the two observed hands of 红藤秘弈, round 10415.

The five informants, their order and the hand levels are fixed to this recording.
No bridge access. Only rank-distinct 连环 and 同族 candidates are evaluated.
"""
from dataclasses import dataclass
from itertools import combinations


@dataclass(frozen=True)
class Card:
    number: int
    suit: int
    buff: int = 0
    edition: int = 0


@dataclass(frozen=True)
class Play:
    slots: tuple[int, ...]
    name: str
    chips: int
    mult: int

    @property
    def score(self):
        return self.chips * self.mult


# Display order after each deal. Slot numbers start at 1 in the UI controller.
OPENING = (
    Card(13, 3), Card(11, 4, 2), Card(9, 1, 1), Card(8, 3),
    Card(7, 3), Card(6, 2), Card(5, 4), Card(4, 1),
)
REFILL = (
    Card(13, 3), Card(13, 4, 6), Card(12, 4), Card(11, 4, 2),
    Card(10, 2), Card(7, 4, 0, 2), Card(4, 1), Card(3, 2),
)
AFTER_DISCARD = (
    Card(13, 4, 6), Card(12, 1, 0, 2), Card(12, 4), Card(11, 4, 2),
    Card(10, 1, 2), Card(8, 4, 5), Card(7, 4, 0, 2), Card(3, 3),
)


def best_five(hand, full_hand_mult):
    """Score the observed build. Skip unsupported combinations instead of guessing."""
    plays = []
    for slots in combinations(range(1, len(hand) + 1), 5):
        cards = [hand[i - 1] for i in slots]
        ranks = {c.number for c in cards}
        if len(ranks) != 5 or min(ranks) < 2 or max(ranks) > 13:
            continue
        straight = max(ranks) - min(ranks) == 4
        flush = len({c.suit for c in cards}) == 1
        if straight == flush:  # Neither, or a separate straight flush category.
            continue
        if any(c.buff not in (0, 1, 2, 5, 6) or c.edition not in (0, 2) for c in cards):
            continue
        if any(c.buff == 5 and i not in slots for i, c in enumerate(hand, 1)):
            continue  # Held 蛰伏 multiplier not tested.
        name, chips, mult = ("同族", 110, 18) if flush else ("连环", 40, 4)
        for c in cards:
            triggers = 2 if c.number >= 11 else 1  # 安可
            chips += triggers * (min(10, c.number) + (30 if c.buff == 2 else 0))
            chips += 50 if c.edition == 2 else 0
            mult += triggers * ((4 if c.buff == 1 else 0) + (3 if c.suit == 1 else 0))
        # 饱和集 grows before scoring. 公信之冠 counts eight Lv1 and one Lv5.
        mult += full_hand_mult + 4 + 2 * (8 + 5)
        plays.append(Play(slots, name, chips, mult))
    return max(plays, key=lambda p: p.score, default=None)


def discard_for_flush(hand):
    """Keep a unique four-card suit in this eight-card example."""
    suits = [c.suit for c in hand]
    targets = {s for s in suits if suits.count(s) == 4}
    if len(hand) != 8 or len(targets) != 1:
        return None
    return tuple(i for i, c in enumerate(hand, 1) if c.suit not in targets)


if __name__ == "__main__":
    first = best_five(OPENING, 52)
    second = best_five(AFTER_DISCARD, 56)
    print(first, first.score)
    print("弃牌", discard_for_flush(REFILL))
    print(second, second.score)
    print("合计", first.score + second.score, "/ 32000")
