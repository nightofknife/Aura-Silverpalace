"""Replay a trained market actor against the Python campaign referee.

The native actor sees the public observation only. All inventory and card
changes pass through Campaign, independently of the native training simulator.
"""
from collections import Counter
from dataclasses import replace
from hashlib import sha256
from math import comb
from pathlib import Path

import numpy as np

from tools.red_vine_native.runtime import ACTOR, SIZE, VERSION, runtime
from .policy import MODEL as PLAY_MODEL


MODEL = PLAY_MODEL.with_name("red_vine_market.npz")
PASS, REFRESH, BUY, SELL, SELL_SEAL, REPLACE, SWAP, USE = range(8)
_NAMES = ("pass", "refresh", "buy", "sell", "sell_seal", "replace", "swap", "use")

# Exactly the counters that the scorer reads from the previous play.
_GROWING_CHIPS = frozenset((22, 28, 58, 61, 65))
_GROWING_MULT = frozenset((54, 56, 62, 71))
_GROWING_FACTOR = frozenset((16, 23, 38, 47, 55, 58, 66, 68))


def _view(c, state):
    """Layout of learn.cpp::decide. No ordered deck, draw pile or RNG state."""
    s = c if state is None else state
    hand = () if state is None else state.hand
    counts = Counter(card.buff for card in c.deck) if state is None else dict(s.deck_counts)
    if len(hand) > 30 or len(c.eternal) != len(s.jokers) or len(c.offers) not in (0, 4):
        raise ValueError("Invalid market inventory")
    data = [c.level_id, c.round_index, len(c.room.targets), c.max_jokers, c.refresh_cost,
            s.target, 0 if state is None else s.score, s.money, s.hands, s.discards,
            0 if state is None else s.deck_count]
    data.extend(s.levels[k] for k in range(4, 13))
    data.extend(counts.get(i, 0) for i in range(9))

    def append_item(item):
        data.extend((0, 0, 0, 0) if item is None else
                    (item.item_type, item.item_id, item.edition, item.eternal))

    for item in c.offers or (None,) * 4:
        append_item(item)
    data.append(len(c.consumables))
    for item in c.consumables:
        append_item(item)
    data.append(len(s.jokers))
    for j, eternal in zip(s.jokers, c.eternal):
        if not 1 <= j.id <= 72 or not 1 <= j.edition <= 5:
            raise ValueError("Unknown informant")
        # Some UI counters are the previous play's conditional payout. The
        # referee derives them again from the new selection or the deck size.
        # Only persistent growth belongs in the model's inventory features.
        chips = j.chips if j.id in _GROWING_CHIPS else 0
        mult = j.mult if j.id in _GROWING_MULT else 0
        factor = j.factor if j.id in _GROWING_FACTOR else 1
        data.extend((j.id, j.edition, chips, mult, factor, eternal))
    data.append(len(hand))
    for card in hand:
        if not 1 <= card.number <= 14 or not 1 <= card.suit <= 4:
            raise ValueError("Invalid seal target")
        data.extend((card.number, card.suit, card.buff, card.edition, card.seal, card.buff_value, card.extra))
    exposed = getattr(state, 'exposed', ())
    # An optional tail preserves old replay views. The three public counters
    # affect extra discards (50), upgrades (52) and consecutive plays (53).
    played = dict(getattr(s, "played", ()))
    previous = getattr(s, "previous_kind", 0)
    marked = getattr(s, "marked_played", 0)
    if exposed or played or previous or marked:
        data.append(len(exposed))
        for card in exposed:
            data.extend((card.number, card.suit, card.buff, card.edition, card.seal, card.buff_value, card.extra))
    if played or previous or marked:
        data.extend((previous, marked))
        data.extend(played.get(i, 0) for i in range(4, 13))
    view = np.asarray(data, dtype=np.float64)
    if not np.isfinite(view).all():
        raise ValueError("Non-finite market observation")
    return view


def _apply(campaign, env, slot, mask):
    """Map visible slots to compact persistent IDs, preserving equal copies.

    RoundEnv keeps tombstones for destroyed cards. Campaign removes them.
    A copy increases the persistent deck but never enters this round's pile.
    """
    if mask < 0 or mask >> len(env.held):
        raise ValueError("Invalid seal target mask")
    sku = campaign.consumables[slot].item_id
    state = env.state
    campaign.deck = env.deck
    campaign.money, campaign.jokers = state.money, state.jokers
    compact = {index: i for i, index in enumerate(i for i, card in enumerate(env.cards) if card is not None)}
    visible = tuple(compact[i] for i in env.held)
    clicked = [i for i in range(len(visible)) if mask & (1 << i)]
    campaign.use(slot, [visible[i] for i in clicked], hand_indices=visible)
    if sku == 18:
        for i in clicked:
            env.cards[env.held[i]] = None
        env.held = [i for i in env.held if env.cards[i] is not None]
    elif sku == 16:
        env.cards.extend(campaign.deck[len(compact):])
    else:
        for i in clicked:
            env.cards[env.held[i]] = campaign.deck[visible[i]]
    env.state = replace(state, money=campaign.money, jokers=campaign.jokers)
    env._draw()  # Refill removed slots and reorder displayed cards before the next decision.


class InventoryActions:
    """Apply legal decisions to the Python referee, shared by both evaluation paths."""

    def build(self, campaign):
        """Perform shop actions and a single reorder decision. Caller advances the round."""
        campaign._require("shop")
        actions = []
        for _ in range(257):
            op, slot, other, _ = self._choose(campaign, 0)
            if op == PASS:
                break
            if op == REFRESH:
                campaign.refresh()
            elif op == SELL:
                campaign.sell_joker(slot)
            elif op == SELL_SEAL:
                campaign.sell_consumable(slot)
            elif op in (BUY, REPLACE):
                if op == REPLACE:
                    campaign.sell_joker(other)
                campaign.buy(slot)
            else:
                raise RuntimeError("Unexpected shop action")
            actions.append(_NAMES[op])
        else:
            raise RuntimeError("Shop did not terminate")
        op, slot, other, _ = self._choose(campaign, 1)
        if op == SWAP:
            for field in ("jokers", "eternal"):
                items = list(getattr(campaign, field))
                items[slot], items[other] = items[other], items[slot]
                setattr(campaign, field, tuple(items))
            actions.append("swap")
        elif op != PASS:
            raise RuntimeError("Unexpected reorder action")
        return actions

    def use_seals(self, campaign, env):
        campaign._require("round")
        if env.done or env.state.round_id != campaign.round_id:
            raise ValueError("Inactive round for seal decisions")
        while campaign.consumables:
            op, slot, _, mask = self._choose(campaign, 2, env.state)
            if op == PASS:
                break
            if op != USE:
                raise RuntimeError("Unexpected seal action")
            _apply(campaign, env, slot, mask)
        return env.state


class Market(InventoryActions):
    """Deterministic argmax over the same actor and legal actions used in training."""

    def __init__(self, path=MODEL, log=None):
        with np.load(path, allow_pickle=False) as f:
            if f["version"].item() != VERSION or f["algorithm"].item() != "reinforce":
                raise ValueError("Incompatible market actor")
            if f["play_sha256"].item() != sha256(PLAY_MODEL.read_bytes()).hexdigest():
                raise ValueError("Market actor was trained with another play policy")
            weights = f["weights"]
            if weights.shape not in ((ACTOR,), (SIZE,), (6, SIZE)) or weights.dtype.kind != "f":
                raise ValueError("Invalid market weights")
            self.weights = np.ascontiguousarray(weights[..., :ACTOR], dtype=np.float32)
            if not np.isfinite(self.weights).all():
                raise ValueError("Non-finite market weights")
        self.log = log

    def _inputs(self, campaign, state):
        data = _view(campaign, state)
        actor = self.weights if self.weights.ndim == 1 else self.weights[campaign.role - 1]
        return actor, data

    def rank(self, campaign, phase, state=None):
        """Return all legal moves and raw logits, best first, without logging or acting.

        Phases are 0 (shop), 1 (reorder) and 2 (visible hand seals).
        """
        actor, data = self._inputs(campaign, state)
        native = runtime().market_rank_v1
        # Shops have at most 11 informants and four offers. Each seal can
        # additionally have every subset of up to three visible cards.
        capacity = 128
        if phase == 2 and state is not None:
            masks = sum(comb(len(state.hand), k) for k in range(4))
            capacity = 1 + len(campaign.consumables) * masks
        moves = np.empty((capacity, 4), dtype=np.int32)
        values = np.empty(capacity, dtype=np.float32)
        n = native(actor.ctypes.data, data.ctypes.data, data.size, phase,
                   moves.ctypes.data, values.ctypes.data, capacity)
        if (not 1 <= n <= capacity or not np.isfinite(values[:n]).all() or
                not ((moves[:n, 0] >= 0) & (moves[:n, 0] < len(_NAMES))).all()):
            raise RuntimeError("Invalid native market ranking")
        ranked = [(tuple(map(int, moves[i])), float(values[i])) for i in range(n)]
        return sorted(ranked, key=lambda pair: pair[1], reverse=True)

    def _choose(self, campaign, phase, state=None):
        actor, data = self._inputs(campaign, state)
        move = np.zeros(4, dtype=np.int32)
        value = np.zeros(1, dtype=np.float32)
        n = runtime().decide(actor.ctypes.data, data.ctypes.data, data.size, phase,
                             move.ctypes.data, value.ctypes.data)
        op, slot, other, mask = map(int, move)
        if n < 1 or not 0 <= op < len(_NAMES) or not np.isfinite(value[0]):
            raise RuntimeError("Invalid native market decision")
        if self.log is not None:
            self.log(dict(phase=phase, round_id=campaign.round_id, op=_NAMES[op], slot=slot,
                          other=other, mask=mask, logit=float(value[0]), options=n))
        return op, slot, other, mask
