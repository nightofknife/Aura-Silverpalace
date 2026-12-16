"""Sample an ordered ground path in the camera's coordinate frame. No game access."""

from __future__ import annotations

from bisect import bisect_right
from math import cos, radians, sin

import numpy as np

# Keep the same number of points and exactly the same near field in all comparisons.
WINDOWS_CM = {
    8: (50, 100, 150, 200, 300, 400, 500, 600, 700, 800),
    12: (50, 100, 150, 200, 300, 400, 600, 800, 1000, 1200),
    16: (50, 100, 150, 200, 300, 400, 700, 1000, 1300, 1600),
}


class RouteWindow:
    """The only observation passed to the learned route model is a 10 by 3 array.

    Origin at the player's feet. Axes are the measured camera's forward,
    right and up directions. Repeated goal samples encode a truncated route.
    The ordered active leg disambiguates crossings.
    """

    def __init__(self, horizon_m, *, correct=False):
        self.distances = WINDOWS_CM[horizon_m]
        self.legs = None
        self.aim_error = None
        self.remaining = 0.0
        self.correct = correct
        self.correcting = False
        self.corrections = self.corrected_frames = 0
        self.outside_frames = 0

    def sample(self, obs, legs, pitch, *, progress=None, corridor_cm=120.0):
        if self.legs is not legs:
            self.legs = legs
            self.ends = []
            s = 0.0
            for segment in legs:
                s += segment.length
                self.ends.append(s)
        x, y, z = obs.feet_cm
        az = radians(obs.motion.yaw)
        el = radians(pitch)
        c, s, cp, sp = cos(az), sin(az), cos(el), sin(el)
        i = obs.waypoint - 1
        if progress is None:  # Legacy demonstrations, sampled in the teacher's ordered frame.
            origin = self.ends[i] - max(0.0, legs[i].project(obs.feet_cm)[0])
        else:
            origin = progress.station
        self.remaining = self.ends[-1] - origin
        # Rejoin on a smooth local curve. The offset and its derivative both
        # vanish at the merge, even if the merge spans several short edges.
        ex = ey = strength = join = 0.0
        if progress is not None and not obs.arrived and self.correct:
            error = progress.error
            ex, ey, _ = progress.error_xyz
            deadband = min(12.0, 0.1 * corridor_cm)
            strength = min(1.0, max(0.0, (error - deadband) / 40.0))
            join = min(self.remaining, self.distances[-1], 140.0 + 1.4 * error)
            self.outside_frames += int(error > corridor_cm)
        enabled = strength > 0 and join > self.distances[0]
        self.corrections += int(enabled and not self.correcting)
        self.corrected_frames += int(enabled)
        self.correcting = enabled
        out = np.empty((len(self.distances), 3), dtype=np.float32)
        for k, d in enumerate(self.distances):
            station = min(origin + d, self.ends[-1])
            i = min(len(legs) - 1, bisect_right(self.ends, station, lo=i))
            leg = legs[i]
            left = self.ends[i] - station
            dx = leg.target[0] - x - left * leg.axis[0]
            dy = leg.target[1] - y - left * leg.axis[1]
            dz = leg.height_at(left) - z
            if enabled and d < join:
                blend = strength * (1.0 - d / join) ** 2
                dx += blend * ex
                dy += blend * ey
            along = c * dx + s * dy
            out[k, 0] = cp * along + sp * dz
            out[k, 1] = -s * dx + c * dy
            out[k, 2] = cp * dz - sp * along
        return out
