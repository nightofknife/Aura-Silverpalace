"""All-action afterstate values. The input contains no draw order or policy labels."""
from functools import lru_cache
from math import log1p
from pathlib import Path
from typing import NamedTuple

import numpy as np

from .env import context, reward, subsets
from .campaign_data import ROOMS
from .score import rank
from .scoring_batch import evaluate

MODEL = Path(__file__).resolve().parents[5] / "tools/red_vine_native/teachers/red_vine_q.npz"
VERSION = 3
GAMMA = .985
NEXT_ROUND = .35
# Layout of describe(): reward and scale, then dynamic counts, held-card
# aggregates, public round information, hand levels and effect indicators.
_HAND = slice(2, 22)
_TARGET, _PILE = 22, 24
_CHIPS, _MULT, _FACTOR = 26, 27, 28
_BEST, _NEXT = 30, 31


class Choice(NamedTuple):
    op: str
    slots: tuple[int, ...]
    points: int
    kind: int = 0
    growth: tuple = (0, 0, 0)

    @property
    def action(self):
        return self.op, self.slots


@lru_cache(maxsize=12)
def _discards(n):
    return tuple(Choice("discard", slots, 0) for slots in subsets(n))


def candidates(s):
    """Keep every modelled legal play and discard. No top-k or heuristic draw filter."""
    if not s.hand or s.hands <= 0 or s.score >= s.target:
        raise ValueError("Terminal observation")
    plays = [Choice("play", slots, points, kind, growth) for slots, kind, points, growth in
             evaluate(s.hand, s.levels, s.jokers, with_growth=True, **context(s))]
    if not plays:
        raise ValueError("No supported play")
    if s.discards and s.deck_count:
        plays.extend(_discards(len(s.hand)))
    return plays


def greedy(s):
    """Evaluation baseline only."""
    return max(candidates(s), key=lambda m: m.points).action


@lru_cache(maxsize=12)
def _masks(n):
    slots = subsets(n)
    mask = np.ones((len(slots), n), dtype=np.float32)
    for i, indices in enumerate(slots):
        mask[i, indices] = 0
    return mask, {indices: i for i, indices in enumerate(slots)}


def _retained(s):
    # Aggregates of visible cards left in hand after each possible selection.
    keep, _ = _masks(len(s.hand))
    card = np.zeros((len(s.hand), 26), dtype=np.float32)
    for i, c in enumerate(s.hand):
        if c.buff != 8:
            card[i, rank(c) - 2] = 1
            card[i, 13:17] = 1 if c.buff == 3 else 0
            card[i, c.suit + 12] = 1
        card[i, 17:] = (min(rank(c), 11) / 50, 11 <= c.number <= 13, c.buff == 1, c.buff == 2,
                        c.buff == 3, c.buff == 4, c.buff == 5, c.buff == 8, c.edition >= 2)
    held = keep @ card
    freq = held[:, :13]
    present = (freq > 0).astype(np.float32)
    run = np.concatenate((present[:, -1:], present), axis=1)
    cumulative = np.cumsum(run, axis=1)
    runs = cumulative[:, 4:].copy()
    runs[:, 1:] -= cumulative[:, :-5]
    suit = np.sort(held[:, 13:17], axis=1)
    return np.column_stack((keep.sum(1)/10, freq.max(1)/4, (freq >= 2).sum(1)/4,
                            runs.max(1)/5, suit[:, 2:]/5, held[:, 17:])).astype(np.float32)


def describe(s, moves, *, lookahead=True):
    """Each row holds reward, maximum discounted continuation scale, and NN features."""
    kept = _retained(s)
    _, lookup = _masks(len(s.hand))
    n = len(moves)
    frame = np.empty((n, 7), dtype=np.float32)
    idx = []
    for i, m in enumerate(moves):
        idx.append(lookup[m.slots])
        h = s.hands - (m.op == "play")
        d = s.discards - (m.op == "discard")
        left = max(0, s.target - s.score - m.points) / s.target
        more = left > 0 and h > 0 and s.deck_count + len(s.hand) > len(m.slots)
        frame[i] = (reward(s, m.points), (left + 1 + .04*(h-1)) if more else 0.,
                    h / 4, d / 4, left, left / max(1, h), len(m.slots) / 5)
    room = ROOMS.get(s.round_id // 100)
    index = s.round_id % 100
    extra = bool(lookahead and room and index < len(room.targets))
    # These are state descriptors, not weights or bonuses assigned to actions.
    common = [log1p(s.target)/13, s.money/50, s.deck_count/52, len(s.jokers)/5,
              sum(j.chips for j in s.jokers)/300, sum(j.mult for j in s.jokers)/100,
              sum(j.factor - 1 for j in s.jokers)/5, s.round_id//10000/6,
              max(m.points for m in moves)/s.target, float(extra)]
    common.extend(s.levels.get(i, 1)/5 for i in range(4, 13))
    jids = {j.id for j in s.jokers}
    common.extend(float(k in jids) for k in (18, 20, 22, 23, 24, 29, 31, 34, 36, 42, 54, 56, 62, 71))
    x = np.column_stack((frame, kept[idx],
                         np.broadcast_to(np.asarray(common, np.float32), (n, len(common)))))
    # Permanent scoring attributes after the action are inputs to the network,
    # never a bonus to the reward.
    if jids & {22, 28, 47, 54, 56, 61, 62, 71}:
        x[:, _CHIPS:_FACTOR+1] += np.asarray([m.growth for m in moves], np.float32) / [300, 100, 5]
    if 22 in jids:
        for i, m in enumerate(moves):
            if m.op == 'discard':
                faces = sum(31 in jids or (11 <= s.hand[k].number <= 13 and s.hand[k].buff != 8)
                            for k in m.slots)
                x[i, _CHIPS] += 5 * faces / 300
    if extra:
        # At a round boundary there are no retained cards. The next deal is
        # unknown. Include only the public target, levels and persistent stats.
        win = frame[:, 4] == 0
        x[frame[:, 1] > 0, 1] += NEXT_ROUND * 2.2
        x[win, 1] = NEXT_ROUND * 2.2
        x[win, _HAND] = 0
        x[win, _TARGET] = log1p(room.targets[index])/13
        x[win, _PILE] = 1.
        x[win, _BEST:_NEXT+1] = 0.
        if 23 in jids and s.discards >= 3:
            x[win, _FACTOR] += .3/5
    return x


def hand_values(x, layers):
    """Evaluate identical observations once to retain first-legal tie order."""
    rows = np.ascontiguousarray(x)
    keys = rows.view(np.dtype((np.void, rows.shape[1] * rows.itemsize))).ravel()
    _, first, inverse = np.unique(keys, return_index=True, return_inverse=True)
    return Policy.predict(rows[first], layers)[inverse]


class Policy:
    """Model-based Q(s,a) = environment reward + gamma * learned afterstate value."""
    def __init__(self, path=MODEL):
        with np.load(path, allow_pickle=False) as f:
            if int(f["version"]) != VERSION:
                raise ValueError("Incompatible red vine policy")
            if str(f["algorithm"]) != "monte_carlo_control":
                raise ValueError("Unexpected red vine training algorithm")
            self.layers = [(f[f"w{i}"], f[f"b{i}"]) for i in range(3)]
        if not all(np.isfinite(x).all() for pair in self.layers for x in pair):
            raise ValueError("Non-finite policy")

    @staticmethod
    def predict(x, layers):
        y = x[:, 2:]
        for i, (w, b) in enumerate(layers):
            y = y @ w + b
            if i < 2:
                y = np.maximum(y, 0)
        return x[:, 0] + GAMMA * x[:, 1] / (1 + np.exp(-np.clip(y[:, 0], -40, 40)))

    def values(self, x):
        return hand_values(x, self.layers)

    def _evaluate(self, s):
        moves = candidates(s)
        values = self.values(describe(s, moves))
        if not np.isfinite(values).all():
            raise ValueError("Non-finite action values")
        return moves, values

    def rank(self, s):
        """Return every (Choice, Q value), descending with legal order on ties."""
        moves, values = self._evaluate(s)
        return sorted(zip(moves, map(float, values)), key=lambda pair: pair[1], reverse=True)

    def select(self, s):
        moves, values = self._evaluate(s)
        return moves[int(values.argmax())]

    def __call__(self, s):
        return self.select(s).action
