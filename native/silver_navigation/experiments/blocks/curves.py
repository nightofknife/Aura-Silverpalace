"""Create shared stems and tangent branches. All distances are centimetres."""

from dataclasses import dataclass
import csv
import math

import numpy as np
from scipy.ndimage import gaussian_filter1d
from ground import dists, interpolate


def arc(x):
    return np.r_[0.0, dists(x).cumsum()]


def at(line, s, u):
    return np.stack([np.interp(u, s, v) for v in line.T], axis=-1)


def horizontal(v):
    f = np.hypot(*v[:2])
    return np.r_[v[:2] / max(1e-7, f), 0.0]


def cubic(a, b, u, v, length):
    # One shared tangent at the split, then curve out to a point on the host.
    angle = math.acos(np.clip(np.dot(u, v), -1.0, 1.0))
    handle = min(0.86 * length, 2 / 3 * length * (1 + math.tan(angle * 0.25) ** 2) ** -1)
    k = max(10, math.ceil(length / 10))
    t = np.linspace(0.0, 1.0, k + 1)[:, None]
    return (
        (1 - t) ** 3 * a
        + 3 * t * (1 - t) ** 2 * (a + handle * u)
        + 3 * (1 - t) * t**2 * (b - handle * v)
        + t**3 * b
    )


def smooth(p, sigma):
    # Extend before filtering so that the endpoints do not drift off their
    # candidate portal or terminal. The two ends are trimmed for turn fitting.
    step = 25
    q = interpolate(p, step)
    n = min(len(q) - 1, max(1, round(3 * sigma / step)))
    v = np.vstack((2 * q[0] - q[n:0:-1], q, 2 * q[-1] - q[-2 : -2 - n : -1]))
    return gaussian_filter1d(v, sigma / step, axis=0, truncate=3.0)[n:-n]


@dataclass
class Host:
    name: str
    p: np.ndarray
    parts: list

    def __post_init__(self):
        self.s = arc(self.p)

    @property
    def length(self):
        return self.s[-1]

    def tie(self, u):
        i = min(np.searchsorted(self.s, u, side="right") - 1, len(self.s) - 2)
        i = max(i, 0)
        record = dict(host=self.name, station=float(u))
        if self.parts:
            edge, start = self.parts[i]
            record.update(edge=int(edge), offset=float(u - start))
        return record

    def pos(self, u):
        return at(self.p, self.s, u)

    def direction(self, u):
        return horizontal(self.pos(u + 22) - self.pos(u - 22))


def primary(net):
    e = net.edges
    index = {(int(e[i]["start"]), int(e[i]["end"])): i for i in np.flatnonzero(e["kind"] == 0)}
    sides = {}
    with (net.directory / "street-sides.csv").open(encoding="ascii") as data:
        for row in csv.DictReader(data):
            sides.setdefault((row["strip"], row["side"]), []).append(int(row["node"]))

    def chain(name, ids):
        p, parts, length = [], [], 0.0
        for edge in ids:
            line = net.line(edge)
            if not p:
                p.append(line[0])
            assert np.linalg.norm(p[-1] - line[0]) < 0.1
            parts.extend([(edge, length)] * (len(line) - 1))
            length += dists(line).sum()
            p.extend(line[1:])
        return Host(name, np.array(p), parts)

    for (strip, side), nodes in sides.items():
        ids = []
        for a, b in zip(nodes, nodes[1:]):
            if a == b:
                continue
            if (a, b) in index:
                ids.append(index[a, b])
            elif ids:
                yield chain(f"S{strip}.{side}.{ids[0]}", ids)
                ids = []
        if ids:
            yield chain(f"S{strip}.{side}.{ids[0]}", ids)
    for i in np.flatnonzero((e["kind"] > 0) & (e["kind"] < 3) & (e["start"] < e["end"])):
        yield chain("J" + str(i), [i])


def proof(surface, line, radius=140.0):
    # The static junction ABI accepts at most 5000 vertices. A longer
    # proposal can still be reached incrementally via shorter parent links.
    if not 2 <= len(line) <= 5000 or dists(line).min() < 0.03:
        return
    evidence = []
    for spline in (line, line[::-1]):
        delta = spline[1] - spline[0]
        test = surface.curve(spline, math.degrees(math.atan2(delta[1], delta[0])))
        if not test:
            return
        m = test["metrics"]
        if (
            m["lane_cm"] > 0.0
            or m["terrain_cost_cm"] > 100.0
            or m["margin_cm"] < 25.0
            or m["min_radius_cm"] < radius
        ):
            return
        evidence.append(test)
    a, b = evidence
    fwd = np.asarray(a["walk"]["points"])
    rev = np.asarray(b["walk"]["points"])[::-1]
    if np.max(np.abs(fwd - rev)) > 1.0:
        return
    return dict(
        line=fwd,
        length=a["metrics"]["length_cm"],
        radius=min(q["metrics"]["min_radius_cm"] for q in evidence),
        clearance=min(q["metrics"]["margin_cm"] for q in evidence),
        faces=[q["corridor"] for q in evidence],
    )


def merit(section):
    return min(480, section["radius"]) + min(120, section["clearance"]) * 1.4


def taps(surface, p, host, station, budget):
    # p starts on the host and points inward. Fit both turns at the same
    # branch point, reserving a continuous central section for the next tap.
    s = arc(p)
    options = []
    for trim in (585.0, 460.0, 350.0, 260.0, 190.0, 140.0):
        if trim > budget:
            continue
        a = at(p, s, trim)
        u = horizontal(at(p, s, trim - 22.0) - at(p, s, trim + 22.0))
        arms = []
        for sign in (-1, 1):
            best = None
            for gain in (1.0, 1.32, 0.74, 1.6):
                j = station + sign * gain * trim
                if j < 0 or j > host.length:
                    continue
                b = host.pos(j)
                v = host.direction(j) * sign
                if u @ v < -0.84 or (b - a) @ u < 0.16 * trim or (b - a) @ v < 0.16 * trim:
                    continue
                q = cubic(a, b, u, v, trim * math.sqrt(gain))
                part = proof(surface, q)
                if part and (not best or merit(part) > merit(best)):
                    best = dict(part, tie=host.tie(j), direction=sign)
                if best and best["radius"] >= 450 and best["clearance"] >= 56.7:
                    break
            if best:
                arms.append(best)
        if arms:
            rank = len(arms) * 1000 + min(map(merit, arms))
            options.append((rank, trim, arms))
            if rank >= 2600:
                break
    if options:
        return max(options, key=lambda q: q[0])[1:]


def fit(surface, guide, start, end):
    options = []
    for sigma in (290.0, 200.0, 145.0, 95.0, 62.0, 44.0):
        curve = smooth(guide, sigma)
        s = arc(curve)
        if s[-1] < 650:
            continue
        # Reject before fitting tangents if a mid-block bend cuts a building.
        if not proof(surface, curve, 85.0):
            continue
        cap = min(620.0, (s[-1] - 250.0) / (2 if end else 1))
        head = taps(surface, curve, *start, cap)
        if not head:
            continue
        tail = taps(surface, curve[::-1], *end, cap) if end else (0.0, [])
        if not tail:
            continue
        lo, hi = head[0], s[-1] - tail[0]
        mid = np.vstack((at(curve, s, lo), curve[(s > lo + 8) & (s < hi - 8)], at(curve, s, hi)))
        stem = proof(surface, mid)
        if not stem:
            continue
        arms = head[1] + tail[1]
        for e in arms:
            e["tip"] = 0 if any(e is a for a in head[1]) else 1
        # Each maneuver is valid in isolation and across its internal seam.
        # A new arm must never invalidate a previously accepted exit.
        valid = []
        for a in arms:
            line = mid if a["tip"] == 0 else mid[::-1]
            jump = np.vstack((a["line"][::-1], line[1:]))
            if proof(surface, jump, 135.0):
                valid.append(a)
        if not any(a["tip"] == 0 for a in valid) or end and not any(a["tip"] == 1 for a in valid):
            continue
        rank = 1000 * len(valid) + merit(stem) + 0.25 * min(map(merit, valid))
        options.append((rank, stem, valid))
        if len(valid) == (4 if end else 2) and merit(stem) > 510:
            break
    if options:
        return max(options, key=lambda q: q[0])[1:]
