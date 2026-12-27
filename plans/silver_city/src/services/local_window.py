"""Immutable PC walking geometry shared by the planner and the 20 Hz follower.

Global stations describe the unchanged reference walk. Horizontal arc lengths
are measured on the actual local geometry, including any lateral departure.
"""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass

import numpy as np


PREVIEW_CM = 3000.
COMMIT_CM = 1200.


def lengths(xyz):
    delta = np.diff(xyz[:, :2], axis=0)
    return np.r_[0., np.cumsum(np.hypot(delta[:, 0], delta[:, 1]))]


def at(samples, distances, xyz):
    return np.column_stack([np.interp(samples, distances, v) for v in xyz.T])


def project(stations, arc, xyz, station, feet):
    # Stay on the current arm at self intersections. An outward departure
    # may have several distinct points with the same reference station.
    if len(stations) == 1:
        return 0., np.asarray(feet)-xyz[0]
    lo = min(len(stations)-2, max(0, bisect_right(stations, station-95)-1))
    hi = max(lo+1, min(len(stations)-1, bisect_right(stations, station+95)))
    a, b = xyz[lo:hi], xyz[lo+1:hi+1]
    v = b-a
    diff = feet-a
    t = np.clip((v[:, 0]*diff[:, 0]+v[:, 1]*diff[:, 1]) /
                np.maximum(1e-6, v[:, 0]**2+v[:, 1]**2), 0., 1.)
    err = diff-v*t[:, None]
    i = int(np.argmin(err[:, 0]**2+err[:, 1]**2))
    start = arc[lo+i]+t[i]*(arc[lo+i+1]-arc[lo+i])
    return float(start), err[i]


@dataclass(frozen=True, eq=False)
class RollingWindow:
    revision: int
    version: int
    stations: np.ndarray
    arc: np.ndarray
    xyz: np.ndarray
    tail_cm: float
    adaptive: bool = True

    def _project(self, station, feet):
        return project(self.stations, self.arc, self.xyz, station, feet)

    def remaining(self, station, feet):
        start, _ = self._project(station, feet)
        return self.tail_cm + max(0., self.arc[-1]-start)

    def view(self, station, feet, distances):
        start, error = self._project(station, feet)
        return at(start+np.asarray(distances), self.arc, self.xyz), error


def rolling_window(revision, version, stations, arc, xyz, station, feet, tail_cm):
    """Cut on arc length, preserving corners and true distance beyond the seam."""
    start, _ = project(stations, arc, xyz, station, feet)
    stop = min(float(arc[-1]), start+PREVIEW_CM)
    # Keep a short history for a control tick just behind the observer.
    left = max(0, int(np.searchsorted(arc, start-320.))-1)
    right = int(np.searchsorted(arc, stop))
    distances = np.r_[arc[left:right], stop]
    path = np.vstack((xyz[left:right], at([stop], arc, xyz)))
    labels = np.r_[stations[left:right], np.interp(stop, arc, stations)]
    distances -= distances[0]
    for a in (labels, distances, path):
        a.flags.writeable = False
    return RollingWindow(revision, version, labels, distances, path,
                         float(max(0., tail_cm+arc[-1]-stop)))
