"""Numerical PVE, item and shop parameters observed on 2026-12-18.

The 23 level IDs share eight distinct P_BalatroPVEFieldTable sequences.
The first two slots use the mixed drop pool. The other two draw from
the drink and seal subsets, respectively (observed on 2026-12-19).
"""
from dataclasses import dataclass
from random import Random

from .score import Card


@dataclass(frozen=True, slots=True)
class Room:
    targets: tuple[int, ...]
    shop_id: int
    reward: int
    hell_start: int = 0
    discard_penalty: int = 0


_common = (150, 225, 300, 1000, 1500, 2000, 3000, 4500, 6000, 7000)
_four = _common + (10500, 14000, 16000, 24000, 32000, 35000, 52500, 70000, 75000, 112500)
_five = (
    150, 225, 300, 1100, 1650, 2200, 3500, 5250, 7000, 8000,
    12000, 16000, 20000, 30000, 40000, 43000, 64500, 86000, 95000, 142500,
)
_six = _five + (190000, 210000)
_seven = _six + (315000, 420000)
_eight = (
    150, 225, 300, 1500, 2250, 3000, 4000, 6000, 8000, 10000, 15000, 20000,
    25000, 37500, 50000, 60000, 90000, 120000, 110000, 165000, 220000, 230000, 345000, 460000,
)
ROOMS = {
    101: Room((120,) + _common[1:6], 100, 4),
    102: Room(_common[:8], 100, 4),
    103: Room(_common, 100, 4),
    104: Room(_four, 100, 3, 13),
    105: Room(_five, 100, 3, 13),
    106: Room(_six, 106, 3, 13),
    107: Room(_seven, 107, 3, 15, 1),
    108: Room(_eight, 108, 3, 15, 1),
}
ROOMS.update({100 * role + i: ROOMS[105 + i] for role in range(2, 7) for i in (1, 2, 3)})


def initial_deck(role: int) -> tuple[Card, ...]:
    """No faces for role 3. Two sets of moon and feather for role 6."""
    if role not in range(1, 7):
        raise ValueError("Invalid role")
    suits = (1, 4, 1, 4) if role == 6 else (1, 2, 3, 4)
    return tuple(Card(rank, suit) for rank in range(1, 11 if role == 3 else 14) for suit in suits)


# One-based SKU IDs. Joker prices vary only by base price and edition.
_PRICES = (0, 5, 5, 5, 5, 3, 4, 5, 4, 4, 3, 4, 4, 4, 4, 3, 6, 6, 7,
           8, 7, 7, 6, 8, 5, 5, 8, 6, 5, 7, 8, 5, 4, 5, 6, 8, 5,
           6, 7, 6, 4, 5, 6, 6, 7, 4, 4, 7, 4, 4, 4, 6, 7, 4, 5,
           5, 8, 8, 8, 5, 3, 5, 5, 4, 3, 6, 8, 6, 6, 8, 6, 6, 5)
_SURCHARGE = (0, 0, 2, 3, 5, 5)
_TAROT_BUY = (0, 3, 3, 3, 4, 2, 2, 2, 2, 3, 3, 3, 3, 5, 6, 7, 5, 3, 3)
_TAROT_SELL = (0, 1, 1, 1, 3, 1, 1, 1, 1, 1, 1, 1, 1, 2, 3, 3, 2, 1, 1)
PLANET_TARGET = (0, 11, 9, 6, 5, 7, 8, 10, 4, 12)


@dataclass(frozen=True, slots=True)
class Offer:
    """item_type is 1 for informants, 2 for drinks and 3 for seals."""
    item_type: int
    item_id: int
    edition: int = 0
    eternal: bool = False

    def __post_init__(self):
        if self.item_type not in (1, 2, 3) or not 1 <= self.item_id <= (0, 72, 9, 18)[self.item_type]:
            raise ValueError("Invalid SKU")
        if self.item_type == 1:
            if not 1 <= self.edition <= 5:
                raise ValueError("Informant editions start at 1")
        elif self.edition or self.eternal:
            raise ValueError("Unexpected consumable edition or tag")

    @property
    def price(self) -> int:
        if self.item_type == 1:
            return _PRICES[self.item_id] + _SURCHARGE[self.edition]
        return 3 if self.item_type == 2 else _TAROT_BUY[self.item_id]

    @property
    def sale(self) -> int:
        if self.eternal:
            raise ValueError("Eternal informants cannot be sold")
        return _TAROT_SELL[self.item_id] if self.item_type == 3 else self.price // 2


# P_BalatroShopDropTable, sorted by (Type, SkuID). Tarot 16 has no mixed drop.
_SKUS = ([(1, i) for i in range(1, 73)] + [(2, i) for i in range(1, 10)] +
         [(3, i) for i in range(1, 19) if i != 16])
_WEIGHTS = (
    128, 128, 128, 128, 128, 128, 128, 128, 128, 128, 128, 128, 128, 128, 128, 57, 128, 57,
    71, 57, 57, 57, 89, 128, 128, 57, 57, 128, 57, 71, 71, 128, 128, 71, 89, 128,
    57, 57, 57, 128, 57, 57, 57, 57, 128, 128, 57, 128, 128, 128, 57, 57, 57, 128,
    128, 71, 71, 89, 57, 128, 128, 128, 128, 128, 57, 89, 57, 57, 71, 57, 57, 128,
) + (159,) * 9 + (83, 83, 83, 72) + (83,) * 12 + (114,)
_EDITION_WEIGHTS = (8130, 800, 560, 300, 210)
_ETERNAL = {100: 0, 106: .1, 107: .2, 108: .3}
_POOLS = ((0, len(_SKUS)), (0, len(_SKUS)), (72, 81), (81, len(_SKUS)))


def roll_shop(rng: Random, shop_id: int, owned=()) -> tuple[Offer, ...]:
    """Condition the two mixed offers on not repeating an owned informant."""
    items = []
    excluded = set(owned)
    for lo, hi in _POOLS:
        kind, sku = rng.choices(_SKUS[lo:hi], weights=_WEIGHTS[lo:hi], k=1)[0]
        while kind == 1 and sku in excluded:
            kind, sku = rng.choices(_SKUS[lo:hi], weights=_WEIGHTS[lo:hi], k=1)[0]
        if kind == 1:
            excluded.add(sku)
            edition = rng.choices(range(1, 6), weights=_EDITION_WEIGHTS)[0]
            eternal = rng.random() < _ETERNAL[shop_id]
            items.append(Offer(kind, sku, edition, eternal))
        else:
            items.append(Offer(kind, sku))
    return tuple(items)
