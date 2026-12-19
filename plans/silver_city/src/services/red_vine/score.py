"""Offline red-vine hand evaluator. Indices are zero-based displayed hand slots.

Effects which require a missing state or unsupported rule are reported in
Score.unsupported. Never use an approximate result as a guaranteed win.
"""
from dataclasses import dataclass, replace
from math import floor
from random import Random


@dataclass(frozen=True, slots=True)
class Card:
    number: int
    suit: int
    buff: int = 0
    edition: int = 0
    seal: int = 0
    buff_value: float = 0
    extra: float = 0


@dataclass(frozen=True, slots=True)
class Joker:
    id: int
    edition: int = 1
    chips: float = 0
    mult: float = 0
    factor: float = 1


@dataclass(frozen=True, slots=True)
class Score:
    kind: int
    chips: float
    mult: float
    points: int
    jokers: tuple[Joker, ...]
    scoring: tuple[int, ...]
    unsupported: tuple[str, ...]
    base_chips: int
    base_mult: int
    destroyed: tuple[int, ...] = ()
    money_delta: int = 0
    random_effects: tuple[str, ...] = ()
    level_ups: tuple[int, ...] = ()
    buff_updates: tuple[tuple[int, int], ...] = ()
    extra_discards: int = 0


# C_BalatroHandsTable by Type: Score, GrowthScore, Rate, GrowthRate.
HANDS = {
    4: (100, 40, 10, 5),
    5: (80, 40, 8, 4),
    6: (60, 25, 6, 3),
    7: (50, 15, 6, 3),
    8: (40, 30, 4, 3),
    9: (40, 20, 3, 2),
    10: (40, 20, 2, 2),
    11: (30, 15, 2, 2),
    12: (10, 10, 1, 2),
}


def base_score(kind: int, level: int) -> tuple[int, int]:
    chips, dc, mult, dm = HANDS[kind]
    return chips + (level - 1) * dc, mult + (level - 1) * dm


def rank(card: Card) -> int:
    return 14 if card.number == 1 else card.number


def _straight(ranks, count, gap):
    if len(ranks) < count:
        return False
    # Ace may be high or low, never wrap K-A-2.
    if 14 in ranks:
        ranks = ranks | {1}
    if gap == 1 and len(ranks) == count:
        return max(ranks) - min(ranks) == count - 1
    run, last = 0, -10
    for n in sorted(ranks):
        run = run + 1 if n - last <= gap else 1
        if run >= count:
            return True
        last = n
    return False


def _classify(hand, slots, ids):
    groups = {}
    stones = []
    for i in slots:
        c = hand[i]
        if c.buff == 8:
            stones.append(i)
        else:
            groups.setdefault(rank(c), []).append(i)
    if not groups:
        return 12, slots
    size = len(slots) - len(stones)
    largest = max(map(len, groups.values()))
    flush = straight = False
    minimum = 4 if 18 in ids else 5
    if size >= minimum:
        suits = [_suit(hand[i], ids) for i in slots if hand[i].buff not in (3, 8)]
        flush = not suits or max(suits.count(x) for x in suits) + size - len(suits) >= minimum
        straight = _straight(groups.keys(), minimum, 2 if 29 in ids else 1)
    # Four Fingers can make a valid run using only four of the five
    # selected cards. In 30117 the off-run eight produced no chips and
    # did not count for the full-hand growth bonus. Include the union of
    # matching combinations if there are overlapping valid subsets.
    if minimum == 4 and size == 5 and (straight or flush) and largest < 4:
        participants = set()
        if straight:
            ranks = set(groups)
            if len(ranks) == 5:
                gap = 2 if 29 in ids else 1
                removable = [n for n in ranks if _straight(ranks - {n}, 4, gap)]
                if len(removable) == 1:
                    ranks.remove(removable[0])
            participants.update(i for n in ranks for i in groups[n])
        if flush:
            wild = size - len(suits)
            participants.update(i for i in slots if hand[i].buff == 3
                                or suits.count(_suit(hand[i], ids)) + wild >= 4)
        if straight or not (largest == 3 and len(groups) == 2):
            kind = 4 if straight and flush else 8 if straight else 7
            return kind, tuple(i for i in slots if i in participants)
    if straight and flush:
        return 4, slots
    if largest >= 4:
        kind = 5
    elif largest == 3 and len(groups) == 2 and size == 5:
        return 6, slots
    elif flush:
        return 7, slots
    elif straight:
        return 8, slots
    elif largest == 3:
        kind = 9
    elif largest == 2:
        kind = 10 if size - len(groups) >= 2 else 11
    else:
        kind = 12
    if kind == 12:
        keep = {groups[max(groups)][0]}
    else:
        keep = {i for g in groups.values() if len(g) == largest for i in g}
    return kind, tuple(i for i in slots if i in keep or i in stones)


def _check_slots(hand, slots):
    if not 1 <= len(slots) <= 5 or len(set(slots)) != len(slots):
        raise ValueError("Select 1 to 5 distinct hand slots")
    if min(slots) < 0 or max(slots) >= len(hand):
        raise ValueError("Invalid hand slot")


def recognize(hand, slots, jokers=()):
    """Return (configuration Type, participating displayed slots)."""
    _check_slots(hand, slots)
    slots = tuple(sorted(slots))
    ids = {j.id for j in jokers}
    kind, scoring = _classify(hand, slots, ids)
    return kind, slots if 15 in ids else scoring


def _suit(card, ids):
    return (card.suit + 1) // 2 if 20 in ids else card.suit


def new_joker(id: int, edition: int = 1) -> Joker:
    return Joker(id, edition, chips={58: 20, 61: 50}.get(id, 0), mult=5 if id == 56 else 0)


_SUIT_ID = {1: 3, 2: 2, 3: 1, 4: 4}

# The first group is handled before the end-of-hand phase. The second group
# changes the campaign (discard, hand limit, round start/end), not this play.
_PRE_SCORED = frozenset((1, 2, 3, 4, 15, 18, 20, 26, 27, 29, 31, 32, 33, 34, 35, 45, 46))
_CAMPAIGN = frozenset((17, 21, 25, 39, 43, 48, 49, 70))


def _matching_suits(cards, ids):
    """Largest matching suit, counting a wild card once and stones never."""
    suits = [_suit(c, ids) for c in cards if c.buff not in (3, 8)]
    return max((suits.count(s) for s in suits), default=0) + sum(c.buff == 3 for c in cards)


def _contains(hand, slots, ids):
    # Pair, trips and two pair are "contains", not just primary type.
    cards = [hand[i] for i in slots if hand[i].buff != 8]
    ranks = [rank(c) for c in cards]
    counts = [ranks.count(r) for r in set(ranks)]
    minimum = 4 if 18 in ids else 5
    return (max(counts, default=0) >= 2, max(counts, default=0) >= 3,
            sum(n >= 2 for n in counts) >= 2,
            _straight(set(ranks), minimum, 2 if 29 in ids else 1),
            _matching_suits(cards, ids) >= minimum)


def _edition(chips, mult, value):
    if value == 2:
        chips += 50
    elif value == 3:
        mult += 10
    elif value == 4:
        mult *= 1.5
    return chips, mult


def _card_score(c, ids, chips, mult, i=0, rng=None, random_effects=None):
    """Resolve one participating card, including repeats and its edition."""
    earnings = lucky = 0
    n = 0 if c.buff == 8 else rank(c)
    face = 11 <= n <= 13 or 31 in ids
    odd = n in (14, 3, 5, 7, 9)
    even = n in (2, 4, 6, 8, 10)
    count = 1 + (ids.count(34) if face else 0)
    count += (ids.count(26) if odd else 0) + (ids.count(27) if even else 0)
    printed = 50 if not n else 11 if n == 14 else min(10, n)
    for _ in range(count):
        chips += printed + c.extra
        if c.buff == 1:
            mult += c.buff_value or 4
        elif c.buff == 2:
            chips += 30
        elif c.buff == 4:
            mult *= 2
        elif c.buff == 7:
            if random_effects is not None:
                random_effects.append(f"lucky:{i}")
            if rng and rng.random() < 0.2:
                mult += 20
                lucky += 1
            if rng and rng.random() < 0.07:
                earnings += 20
                lucky += 1
        for jid in ids:
            if jid in _SUIT_ID and n:
                suit = _SUIT_ID[jid]
                if c.buff == 3 or c.suit == suit or (20 in ids and (c.suit + 1)//2 == (suit + 1)//2):
                    mult += 3
            elif jid == 32 and face:
                chips += 30
            elif jid == 33 and face:
                mult += 6
            elif jid == 35 and n in (12, 13):
                mult *= 2
            elif jid == 45 and even:
                mult += 4
            elif jid == 46 and odd:
                chips += 31
    if c.edition > 1:
        chips, mult = _edition(chips, mult, c.edition)
    return chips, mult, earnings, lucky


def score(hand: tuple[Card, ...], slots: tuple[int, ...], levels: dict[int, int],
          jokers: tuple[Joker, ...], *, hands_left=4, discards_left=4, money=0,
          deck_left=0, played=None, rng: Random | None = None, deck_counts=None,
          marked_played=0, previous_kind=0) -> Score:
    """Resolve one play using pre-play counters, without changing inputs.

    No RNG means a no-proc sample, not an expected value. Pass a seeded Random to
    sample random outcomes. deck_counts contains the full deck by enhancement
    (including 0 for plain cards). played maps hand Type to prior play count.
    """
    _check_slots(hand, slots)
    slots = tuple(sorted(slots))
    ids = tuple(j.id for j in jokers)
    kind, scoring = _classify(hand, slots, ids)
    if 15 in ids:
        scoring = slots
    # In 20106 and 20112 the upgrade is logged before the base chips.
    # A no-proc preview still uses the level visible before playing.
    random_effects, level_ups = [], []
    for _ in range(ids.count(41)):
        random_effects.append("joker:41")
        if rng and rng.random() < 0.25:
            level_ups.append(kind)
    if level_ups:
        levels = {**levels, kind: levels.get(kind, 1) + len(level_ups)}
    level = levels.get(kind, 1)
    base_chips, base_mult = base_score(kind, level)
    chips, mult = base_chips, base_mult
    unsupported, destroyed = [], []
    updates = []
    earnings = lucky = extra_discards = 0
    contains = None
    if len(scoring) == 5 and kind in (5, 6):
        # No corresponding base-score row exists in C_BalatroHandsTable.
        if len({rank(hand[i]) for i in slots if hand[i].buff != 8}) == 1 and all(
                hand[i].buff != 8 for i in slots):
            unsupported.append("five_of_a_kind")
        elif kind == 6 and _matching_suits([hand[i] for i in slots], ids) == 5:
            unsupported.append("flush_house")
    for i in slots:
        card = hand[i]
        if card.seal:
            unsupported.append(f"seal:{card.seal}")
        if not 0 <= card.buff <= 8:
            unsupported.append(f"buff:{card.buff}")
        if not 0 <= card.edition <= 5:
            unsupported.append(f"edition:{card.edition}")
    # Per-card phase. An encore repeats printed chips and the enhancement.
    for i in scoring:
        c = hand[i]
        chips, mult, coins, hits = _card_score(c, ids, chips, mult, i, rng, random_effects)
        earnings += coins
        lucky += hits
        if c.buff == 4:
            random_effects.append(f"glass:{i}")
            if rng and rng.random() < 0.25:
                destroyed.append(i)
    for i, c in enumerate(hand):
        if c.buff == 5 and i not in slots:
            mult *= 1.5

    # End-of-hand phase. Growth occurs before the affected joker scores.
    after = []
    for j in jokers:
        effect = j.id
        if effect == 62:
            if len(scoring) == 5:
                j = replace(j, mult=j.mult + 4)
            mult += j.mult
        elif effect == 51:
            mult += 2 * sum(levels.get(k, 1) for k in HANDS)
        elif effect == 66:
            if destroyed:
                lost = sum(31 in ids or 11 <= rank(hand[i]) <= 13 for i in destroyed)
                j = replace(j, factor=j.factor + 0.3 * lost)
            mult *= j.factor
        elif effect in _PRE_SCORED or effect in _CAMPAIGN:
            pass
        elif 5 <= effect <= 14 or effect in (19, 28, 30, 54, 61):
            if contains is None:
                contains = _contains(hand, slots, ids)
            pair, _, _, straight, flush = contains
            if 5 <= effect <= 9 and contains[effect - 5]:
                mult += (8, 12, 10, 12, 10)[effect - 5]
            elif 10 <= effect <= 14 and contains[effect - 10]:
                chips += (50, 80, 60, 60, 60)[effect - 10]
            elif effect == 19 and flush:
                mult *= 2
            elif effect == 28:
                if straight:
                    j = replace(j, chips=j.chips + 15)
                chips += j.chips
            elif effect == 30 and straight:
                mult *= 3
            elif effect == 54:
                if pair:
                    j = replace(j, mult=j.mult + 8)
                mult += j.mult
            elif effect == 61:
                if straight and _matching_suits([hand[i] for i in slots], ids) >= 3:
                    j = replace(j, chips=j.chips + 50)
                chips += j.chips
        elif effect in (16, 23, 38, 55):
            mult *= j.factor
        elif effect == 22:
            chips += j.chips
        elif effect == 24:
            chips += 25 * discards_left
        elif effect == 36 and discards_left >= 2:
            mult += 15
        elif effect in (37, 44, 67, 69):
            if deck_counts is None:
                unsupported.append(f"deck_counts:{effect}")
            elif effect == 37:
                chips += 25 * deck_counts.get(8, 0)
            elif effect == 44:
                marked = sum(n for buff, n in deck_counts.items() if buff)
                mult *= 1 + 0.15 * (marked // 2)
            elif effect == 67:
                mult += 10 * max(0, 52 - sum(deck_counts.values()))
            else:
                mult *= 1 + 0.3 * sum(1 for buff, n in deck_counts.items() if buff and n)
        elif effect == 40:
            mult += 3 * len(jokers)
        elif effect == 41:
            pass  # Already applied before base_score. Edition still scores here.
        elif effect == 42 and hands_left == 1:
            mult *= 3
        elif effect == 47:
            consume = [(i, 0) for i in slots if hand[i].buff and i not in destroyed]
            if consume:
                updates.extend(consume)
                j = replace(j, factor=j.factor + 0.1 * len(consume))
            mult *= j.factor
        elif effect == 50:
            extra_discards += (marked_played % 2 + sum(bool(hand[i].buff) for i in slots)) // 2
        elif effect == 52 and kind == 10:
            if played is None:
                unsupported.append("played:52")
            elif (played.get(10, 0) + 1) % 4 == 0:
                level_ups.append(10)
        elif effect == 53 and kind == previous_kind == 12:
            earnings += 7
        elif effect == 56:
            j = replace(j, mult=j.mult + 4 * (len(slots) - len(scoring)))
            mult += j.mult
        elif effect == 57 and kind == 12:
            for i in scoring:
                if not hand[i].buff:
                    random_effects.append(f"joker:57:{i}")
                    if rng:
                        updates.append((i, rng.randint(1, 8)))
        elif effect == 58:
            chips += j.chips
            mult *= j.factor
        elif effect == 59:
            chips += 15 * level
        elif effect == 60 and len(scoring) >= 2:
            if len({rank(hand[i]) for i in scoring if hand[i].buff != 8}) == len(scoring):
                chips += 60
        elif effect == 63 and len(scoring) == 2:
            mult += 15
        elif effect == 64:
            chips += 20 * (len(slots) - len(scoring))
        elif effect == 65:
            if destroyed:
                j = replace(j, chips=j.chips + 20 * len(destroyed))
            chips += j.chips
        elif effect == 68:
            if lucky:
                j = replace(j, factor=j.factor + 0.2 * lucky)
            mult *= j.factor
        elif effect == 71:
            if len(slots) - len(scoring) == 2:
                j = replace(j, mult=j.mult + 10)
            mult += j.mult
        elif effect == 72:
            # PlainCards counts each participating unenhanced card once, after repeats.
            plain = sum(not hand[i].buff for i in scoring)
            chips += 3 * plain
            mult += 2 * plain
        elif not 1 <= effect <= 72:
            unsupported.append(f"joker:{effect}")
        if not 0 <= j.edition <= 5:
            unsupported.append(f"joker_edition:{j.edition}")
        if j.edition > 1:
            chips, mult = _edition(chips, mult, j.edition)
        after.append(j)
    return Score(kind, chips, mult, floor(chips * mult), tuple(after), scoring,
                 tuple(unsupported), base_chips, base_mult, tuple(destroyed), earnings,
                 tuple(random_effects), tuple(level_ups), tuple(updates), extra_discards)
