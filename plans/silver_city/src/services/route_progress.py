"""Monotone XY projection along a connected 3D route, including self intersections."""

from bisect import bisect_right
from math import dist, hypot


class RouteProgress:
    def __init__(self, legs):
        self.legs = legs
        self.ends = []
        self.station = 0.0
        for leg in legs:
            self.ends.append((self.ends[-1] if self.ends else 0.0) + leg.length)
        self.total = self.ends[-1]
        self.previous = legs[0].start
        self.slow_origin = None
        self.mean_weight = self.error_sum = 0.0
        self.error = 0.0
        self.error_xyz = (0.0, 0.0, 0.0)

    def project(self, feet):
        # A global nearest point can jump to the other arm of an eight.
        # Normally bound the search by this tick's horizontal travel.
        travel = dist(self.previous[:2], feet[:2])
        high = self.station + 2.0 * travel
        if self.slow_origin is not None and travel:
            # After cutting inside a bend, we can already be moving parallel
            # to the outgoing edge while the incoming projection barely moves.
            # Use the net displacement since that started, never elapsed time
            # or accumulated jitter. Keep the same local search cap.
            origin_s, origin_xy = self.slow_origin
            high = max(high, origin_s + 2.0 * dist(origin_xy, feet[:2]))
        high = min(self.total, self.station + 600.0, high)
        last = len(self.legs) - 1
        first = min(last, bisect_right(self.ends, self.station))
        best = float("inf")
        matched = self.station
        for i in range(first, last + 1):
            leg = self.legs[i]
            end = self.ends[i]
            start = end - leg.length
            if start > high:
                break
            left, _, _ = leg.project(feet)
            s = min(high, end, max(start, self.station, end - left))
            d = end - s
            dx = feet[0] - leg.target[0] + d * leg.axis[0]
            dy = feet[1] - leg.target[1] + d * leg.axis[1]
            gap = hypot(dx, dy)
            if gap < best:
                matched, best = s, gap
                self.error_xyz = (dx, dy, feet[2] - leg.height_at(d))
        if travel:
            if matched - self.station >= 0.5 * travel:
                self.slow_origin = None
            elif self.slow_origin is None:
                self.slow_origin = self.station, tuple(self.previous[:2])
        self.previous = feet
        self.station = matched
        self.error = best
        self.mean_weight += travel
        self.error_sum += best * travel
        return min(last, bisect_right(self.ends, matched))
