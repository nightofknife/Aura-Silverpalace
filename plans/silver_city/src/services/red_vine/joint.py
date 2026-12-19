"""One value network over dense and sparse action features, for every role."""

from math import comb
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from tools.red_vine_native.runtime import ACTOR, runtime
from tools.red_vine_native import arena
from .campaign_data import ROOMS
from .market import InventoryActions, _view, _NAMES
from .policy import candidates, describe, hand_values

MODEL = Path(__file__).with_name("red_vine_joint.npz")
V2_VERSION = "joint-value-2"
VERSION = arena.VERSION
SHAPES = ((53 + ACTOR + 6, 64), (64,), (64, 32), (32,), (32, 1), (1,), (2,))
SIZE = sum(int(np.prod(s)) for s in SHAPES) + 7


class JointPolicy(InventoryActions):
    def __init__(self, path=MODEL):
        with np.load(path, allow_pickle=False) as data:
            self.version = data["version"].item()
            if self.version not in ("joint-value-1", V2_VERSION, VERSION):
                raise ValueError("Unexpected joint model version")
            enabled = self.version != "joint-value-1"
            if self.version == arena.VERSION:
                strategy, attention = data["strategy"], data["attention"]
                self.search = arena.search_config(data.get("search"))
                if self.search is not None:
                    self.search.flags.writeable = False
                self.gain = float(data["gain"].item())
                if not 0 <= self.gain <= 4:
                    raise ValueError("Invalid Transformer gain")
            residual = data["residual"] if enabled else np.zeros(6, np.float32)
            if (
                residual.shape != (6,)
                or residual.dtype != np.float32
                or not np.isfinite(residual).all()
                or np.max(np.abs(residual)) > 5
                or np.max(np.abs(residual[4:])) > 0.25
            ):
                raise ValueError("Invalid residual weights")
            arrays = [data[key] for key in ("w0", "b0", "w1", "b1", "w2", "b2", "margin")]
        if any(
            a.shape != shape or a.dtype != np.float32 or not np.isfinite(a).all()
            for a, shape in zip(arrays, SHAPES, strict=True)
        ):
            raise ValueError("Invalid joint network")
        w, b, w1, b1, w2, b2, self.margin = arrays
        if np.any(self.margin < 0) or np.any(self.margin > 1):
            raise ValueError("Invalid scoring coefficients")
        # Row blocks of one first layer. Native code packs the dense rows
        # next to the trunk to share the optimized hand evaluator.
        self.net = np.concatenate(
            [
                x.ravel()
                for x in (
                    w[:53],
                    b,
                    w1,
                    b1,
                    w2,
                    b2,
                    w[53:],
                    self.margin,
                    np.array([enabled], np.float32),
                    residual,
                )
            ]
        )
        self.net.flags.writeable = False
        offset = 0

        def take(shape):
            nonlocal offset
            size = int(np.prod(shape))
            offset += size
            return self.net[offset - size : offset].reshape(shape)

        self.layers = [
            (take((53, 64)), take(b.shape)),
            (take(w1.shape), take(b1.shape)),
            (take(w2.shape), take(b2.shape)),
        ]
        self.margin = self.net[-9:-7]
        self.residual = self.net[-6:]
        self.packed = arena.pack(self.net, strategy, attention) if self.version == arena.VERSION else None

    def __call__(self, state):
        return self.hands(state)[0][0].action

    def _choose(self, campaign, phase, state=None):
        return self.inventory(campaign, phase, state)[0][0]

    def hands(self, state, campaign=None):
        if self.packed is None:
            return self.base_hands(state)
        level, index = divmod(state.round_id, 100)
        role = level // 100
        if campaign is None:
            bonus = min(5, sum(j.edition == 5 for j in state.jokers))
            campaign = SimpleNamespace(
                level_id=level,
                round_index=index,
                room=ROOMS[level],
                max_jokers=5 + (role == 2) - (role == 5) + bonus,
                refresh_cost=4,
                offers=(),
                consumables=(),
                eternal=(False,) * len(state.jokers),
            )
        if (level, index) != (campaign.level_id, campaign.round_index):
            raise ValueError("Inconsistent campaign and hand")
        view = _view(campaign, state)
        moves = candidates(state)
        rows = arena.decide(self.packed, view, 3, gain=self.gain, search=self.search, capacity=len(moves))
        values = {(int(row[0]), int(row[3])): (float(row[4]), i) for i, row in enumerate(rows)}
        ranked = []
        for move in moves:
            key = (8 if move.op == "play" else 9, sum(1 << i for i in move.slots))
            if key not in values:
                raise RuntimeError("Native policy omitted a legal action")
            logit, index = values.pop(key)
            ranked.append((move, logit, index))
        if values or not ranked or len(rows) != len(moves):
            raise RuntimeError("Native policy action set disagrees with referee")
        ranked.sort(key=lambda row: (-row[1], row[2]))
        ranked = [(move, logit) for move, logit, _ in ranked]
        chosen = rows[rows[:, 4].argmax()]
        if (ranked[0][0].points, ranked[0][0].kind) != (chosen[5], chosen[6]):
            raise RuntimeError("Native hand prediction disagrees with referee")
        return ranked

    def base_hands(self, state):
        moves = candidates(state)
        features = describe(state, moves)
        values = hand_values(features, self.layers)
        level, index = divmod(state.round_id, 100)
        weight = self.margin[int(index == len(ROOMS[level].targets))]
        points = np.array([m.points for m in moves], np.float64)
        won = points + state.score >= state.target
        values[won] += weight * np.log1p(points[won] / state.target).astype(np.float32)
        if self.version != "joint-value-1":
            w = self.residual
            drop = np.array([m.op == "discard" for m in moves])
            play = ~drop & ~won
            best = points.max()
            pressure = np.float32(max(0.0, 1.0 - best * state.hands / (state.target - state.score)))
            # 2 reward columns + 5 action columns + retained feature 13.
            values[drop] += w[4] * pressure + w[5] * features[drop, 20]
            if state.hands == 1 and drop.any():
                values[play] -= 4
            else:
                gain = np.array([m.growth for m in moves], np.float64)
                values[play] += w[0] * (points[play] / max(1.0, best) - 1.0).astype(np.float32)
                values[play] += (gain[play] / [50.0, 10.0, 0.3]).astype(np.float32) @ w[1:4]
        if not np.isfinite(values).all():
            raise ValueError("Invalid hand values")
        return sorted(zip(moves, map(float, values)), key=lambda row: row[1], reverse=True)

    def inventory(self, campaign, phase, state=None):
        if phase not in (0, 1, 2) or (phase == 2) != (state is not None):
            raise ValueError("Invalid decision phase")
        view = _view(campaign, state)
        cap = 128
        if state is not None:
            cap = 1 + len(campaign.consumables) * sum(comb(len(state.hand), k) for k in range(4))
        if self.packed is not None:
            rows = arena.decide(
                self.packed, view, phase, gain=self.gain, capacity=cap, search=self.search
            )
            ranked = [(tuple(map(int, row[:4])), float(row[4])) for row in rows]
            if any(not 0 <= m[0] < len(_NAMES) for m, _ in ranked):
                raise RuntimeError("Invalid inventory decision")
            return sorted(ranked, key=lambda row: row[1], reverse=True)
        moves = np.empty((cap, 4), np.int32)
        values = np.empty(cap, np.float32)
        n = runtime().joint_rank_v1(
            self.net.ctypes.data,
            self.net.size,
            view.ctypes.data,
            view.size,
            phase,
            moves.ctypes.data,
            values.ctypes.data,
            cap,
        )
        if not (
            1 <= n <= cap
            and np.isfinite(values[:n]).all()
            and ((moves[:n, 0] >= 0) & (moves[:n, 0] < len(_NAMES))).all()
        ):
            raise RuntimeError("Invalid joint ranking")
        return sorted(
            [(tuple(map(int, moves[i])), float(values[i])) for i in range(n)],
            key=lambda row: row[1],
            reverse=True,
        )
