"""Read the joined network for geometry reports. No planner or character dependencies."""

from __future__ import annotations
from pathlib import Path
import struct

import numpy as np

KINDS = ("sidewalk", "turn", "fork", "crossing", "block", "dense", "link")
NODE = np.dtype([("p", "<f8", (3,)), ("face", "<u4"), ("first", "<u4")])
SPAN = np.dtype(
    [(s, "<u4") for s in "start end kind source area arm first count face faces visit visits".split()]
    + [
        (s, "<f8")
        for s in "entry exit length room seconds radius lane road along across skew terrain rotation price".split()
    ]
)
LABEL = np.dtype([("node", "<u4"), ("next", "<u4"), ("gate", "<u4"), ("cost", "<f4")])


class NetworkData:
    def __init__(self, directory):
        self.file = Path(directory) / "network.bin"
        with self.file.open("rb") as f:
            magic, inputs, layer, self.world, self.graph, self.street, self.digest, *counts = (
                struct.unpack("<8s32s32s4Q12I", f.read(152))
            )
        if magic != b"SCNWK003":
            raise ValueError("Unknown network header")
        self.layer, self.inputs = layer.hex(), inputs.hex()
        n, e, k, c, h, x, t, labels, m, self.branches, self.primary, self.alternatives = counts
        self.faces_count = m
        offset = 152

        def take(dtype, *shape):
            nonlocal offset
            size = int(np.prod(shape)) * np.dtype(dtype).itemsize
            data = (
                np.memmap(self.file, mode="r", dtype=dtype, shape=shape, offset=offset)
                if size
                else np.empty(shape, dtype=dtype)
            )
            offset += size
            return data

        self.nodes = take(NODE, n)
        self.edges = take(SPAN, e)
        self.knots = take("<f8", k, 3)
        self.samples = take("<f8", h)
        self.occupancy = take("<f8", x, 2)
        self.offsets = take("<u4", k)
        self.refs = take("<u4", c)
        self.turn_index = take("<u4", e + 1)
        self.turns = take("<u4", t)
        self.lookup = take("<u4", 2 * m + 1)
        self.access = take(LABEL, labels)
        self.potentials = take("<u4", n, 16)
        self.reach = take("u1", e)
        if offset != self.file.stat().st_size:
            raise ValueError("Incomplete network data")

    def line(self, i):
        a = self.edges[i]
        return self.knots[a["first"] : a["first"] + a["count"]]

    def labels(self, face, tail):
        i = int(face) + int(tail) * self.faces_count
        return self.access[self.lookup[i] : self.lookup[i + 1]]

    def next(self, i):
        return self.turns[self.turn_index[i] : self.turn_index[i + 1]]
