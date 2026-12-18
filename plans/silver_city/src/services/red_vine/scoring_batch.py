"""Score every legal play, omitting unsupported outcomes.

The deterministic case uses a subset table. Each entry extends an already
scored smaller selection by one card. Stateful or unsupported combinations
take the normal evaluator path, which is also the differential test oracle.
"""
from functools import lru_cache
from math import floor

from .env import subsets
from .score import HANDS, _card_score, base_score, rank, score


_STRAIGHTS = frozenset([sum(1 << n for n in (14, 2, 3, 4, 5))] +
                       [31 << start for start in range(2, 11)])
# These two IDs change the minimum card count or straight rule.
_FAST = frozenset(range(1, 73)) - {18, 29}


def _end_effects(jokers, levels, ctx):
    """Compile invariant chips and ordered multiplier operations once per hand.

    Do not combine factors. A growth joker can appear on either side of an
    additive one, and one ULP of error can change the rounded score.
    """
    chips = 0
    ops = []
    discards = ctx.get("discards_left", 4)
    counts = ctx.get("deck_counts")
    for j in jokers:
        k = j.id
        if k in (5, 6, 7):
            ops.append((k, (8, 12, 10)[k - 5]))
        elif k in (16, 23, 38, 55, 66, 68):
            if j.factor != 1:
                ops.append(("*", j.factor))
        elif k in (22, 28, 58, 61, 65):
            chips += j.chips
            if k == 58 and j.factor != 1:
                ops.append(("*", j.factor))
        elif k == 24:
            chips += 25 * discards
        elif k == 36 and discards >= 2:
            ops.append(("+", 15))
        elif k == 37:
            chips += 25 * counts.get(8, 0)
        elif k == 40:
            ops.append(("+", 3 * len(jokers)))
        elif k == 42 and ctx.get("hands_left", 4) == 1:
            ops.append(("*", 3))
        elif k == 44:
            marked = sum(n for buff, n in counts.items() if buff)
            ops.append(("*", 1 + 0.15 * (marked // 2)))
        elif k == 47:
            ops.append((k, j.factor))
        elif k == 51:
            ops.append(("+", 2 * sum(levels.get(i, 1) for i in HANDS)))
        elif k in (54, 56, 62, 71):
            ops.append((k, j.mult))
        elif k == 63:
            ops.append((k, 15))
        elif k == 67:
            ops.append(("+", 10 * max(0, 52 - sum(counts.values()))))
        elif k == 69:
            ops.append(("*", 1 + 0.3 * sum(1 for b, n in counts.items() if b and n)))
        elif k == 72:
            ops.append((k, 0))
        if j.edition == 2:
            chips += 50
        elif j.edition == 3:
            ops.append(("+", 10))
        elif j.edition == 4:
            ops.append(("*", 1.5))
    return chips, ops


@lru_cache(maxsize=12)
def _masks(n):
    pairs = []
    for slots in subsets(n):
        bit = 1 << slots[-1]
        mask = sum(1 << i for i in slots)
        pairs.append((slots, mask, mask ^ bit, slots[-1], bit))
    return pairs


def _card_delta(card, ids):
    # Scoring the same card adds chips and applies an affine transformation
    # m -> m * scale + offset. Two probes capture all per-card trigger orders.
    chips, offset, _, _ = _card_score(card, ids, 0, 0)
    scale = _card_score(card, ids, 0, 1)[1] - offset
    return chips, offset, scale


def _growth(jokers, result):
    return (sum(b.chips-a.chips for a,b in zip(jokers, result.jokers)),
            sum(b.mult-a.mult for a,b in zip(jokers, result.jokers)),
            sum(b.factor-a.factor for a,b in zip(jokers, result.jokers)))


def evaluate(hand, levels, jokers, *, with_growth=False, **ctx):
    """Yield (zero-based slots, hand Type, points) in canonical subset order."""
    ids = tuple(j.id for j in jokers)
    n = len(hand)
    if (n > 11 or ctx.get("rng") is not None or any(
            j.id not in _FAST or not 0 <= j.edition <= 5 for j in jokers)
            or ctx.get("deck_counts") is None and any(i in (37, 44, 67, 69) for i in ids)
            or any(not 0 <= c.buff < 8 or c.seal or not 0 <= c.edition <= 5 for c in hand)
            or 52 in ids and ctx.get("played") is None):
        for slots in subsets(n):
            result = score(hand, slots, levels, jokers, **ctx)
            if not result.unsupported:
                row = slots, result.kind, result.points
                yield row + (_growth(jokers, result),) if with_growth else row
        return

    base = {k: base_score(k, levels.get(k, 1)) for k in HANDS}
    # Pair, trips, and two-pair awards are cumulative for full houses.
    shape_bonus = [0] * 13
    for k in (5, 6, 9, 10, 11):
        a = 50 * ids.count(10)
        if k in (5, 6, 9):
            a += 80 * ids.count(11)
        if k in (6, 10):
            a += 60 * ids.count(12)
        shape_bonus[k] = a
    # A flush or straight can trigger additional ordered hand effects.
    special = any(j in (8, 9, 13, 14, 19, 28, 30, 61) for j in ids)
    chips_bonus, ops = _end_effects(jokers, levels, ctx)
    unscored = 20 * ids.count(64)
    marked = sum(1 << i for i, c in enumerate(hand) if c.buff) if 47 in ids or 72 in ids else 0
    per_level = 15 * ids.count(59)
    distinct = 60 * ids.count(60)
    splash = 15 in ids
    merged = 20 in ids
    ranks = [1 << rank(c) for c in hand]
    suits = [0 if c.buff == 3 else 1 << ((c.suit + 1) // 2 if merged else c.suit) for c in hand]
    equal = [sum(1 << i for i, r in enumerate(ranks) if r == v) for v in ranks]
    steel = sum(1 << i for i, c in enumerate(hand) if c.buff == 5)
    deltas = [_card_delta(c, ids) for c in hand]
    # Kept separately so an unscored kicker does not change its parent's
    # rank, suit, or participation when evaluating a larger subset.
    size = 1 << n
    rmask, smask, scoring = [0] * size, [0] * size, [0] * size
    chips, mult, kinds = [0] * size, [0] * size, [12] * size
    scale = [1] * size
    for slots, mask, prev, i, bit in _masks(n):
        r = rmask[mask] = rmask[prev] | ranks[i]
        s = smask[mask] = smask[prev] | suits[i]
        dc, dm, factor = deltas[i]
        chips[mask] = chips[prev] + dc
        scale[mask] = scale[prev] * factor
        mult[mask] = mult[prev] * factor + dm
        kind, active = kinds[prev], scoring[prev]
        same = prev & equal[i]
        if same:
            count = same.bit_count()
            if count == 4:
                continue  # five of a kind
            if (count == 1 and kind == 9) or (count == 2 and kind == 10):
                kind, active = 6, mask
            elif count >= 2:
                kind, active = (5 if count == 3 else 9), same | bit
            elif kind == 11:
                kind, active = 10, active | same | bit
            else:
                kind, active = 11, same | bit
        elif kind == 12 and ranks[i] > rmask[prev]:
            active = bit
        shape = kind
        if len(slots) == 5:
            if s.bit_count() <= 1:
                if kind == 6:
                    continue  # flush house
                if kind != 5:
                    kind, active = (4 if r in _STRAIGHTS else 7), mask
            elif r in _STRAIGHTS:
                kind, active = 8, mask
            if special and kind in (4, 5, 7, 8):
                result = score(hand, slots, levels, jokers, **ctx)
                if not result.unsupported:
                    row = slots, kind, result.points
                    yield row + (_growth(jokers, result),) if with_growth else row
                continue
        kinds[mask], scoring[mask] = kind, active
        if splash:
            active = mask
        participants = active.bit_count()
        spare = len(slots) - participants
        a, b = base[kind]
        a += chips[active] + chips_bonus + shape_bonus[shape] + spare * unscored + per_level * levels.get(kind, 1)
        if distinct and participants > 1 and rmask[active].bit_count() == participants:
            a += distinct
        b = b * scale[active] + mult[active]
        if steel:
            b *= 1.5 ** (steel & ~mask).bit_count()
        dm_perm = df_perm = 0
        for op, value in ops:
            if op == "+":
                b += value
            elif op == "*":
                b *= value
            elif op == 56:
                b += value + 4 * spare
                dm_perm += 4 * spare
            elif op == 54:
                b += value + (8 if shape != 12 else 0)
                dm_perm += 8 if shape != 12 else 0
            elif op == 62:
                b += value + (4 if participants == 5 else 0)
                dm_perm += 4 if participants == 5 else 0
            elif op == 71:
                b += value + (10 if spare == 2 else 0)
                dm_perm += 10 if spare == 2 else 0
            elif op == 72:
                plain = (active & ~marked).bit_count()
                a += 3 * plain
                b += 2 * plain
            elif op == 47:
                b *= value + 0.1 * (marked & mask).bit_count()
                df_perm += 0.1 * (marked & mask).bit_count()
            elif ((op == 63 and participants == 2) or (op == 5 and shape != 12)
                  or (op == 6 and shape in (5, 6, 9)) or (op == 7 and shape in (6, 10))):
                b += value
        row = slots, kind, floor(a * b + 1e-8)
        yield row + ((0, dm_perm, df_perm),) if with_growth else row
