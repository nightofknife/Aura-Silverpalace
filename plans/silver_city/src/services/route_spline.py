"""Continuous 12 m ground route shared by the PC planner and route actor.

Coordinates are world XYZ in centimetres. Station is horizontal distance,
including on grades. No temporal filtering or traffic decisions live here.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import hypot, isfinite

import numpy as np

HORIZON_CM = 1200.0
_GRID = np.arange(0.0, HORIZON_CM + 1.0, 5.0)
_FORWARD = np.minimum(np.arange(len(_GRID)) + 9, len(_GRID) - 1)
_BACK = np.maximum(np.arange(len(_GRID)) - 9, 0)
_KNOTS = np.pad(np.linspace(0.0, HORIZON_CM, 10), 3, mode="edge")
_GREVILLE = np.array([_KNOTS[i+1:i+4].mean() for i in range(12)])
_GAUSSIAN = np.exp(-0.5 * (np.arange(-20, 21) / 5.0) ** 2)
_GAUSSIAN /= _GAUSSIAN.sum()


def _basis(u):
    """Cox-de Boor basis for twelve control points with clamped cubic knots."""
    b = np.zeros((len(u), len(_KNOTS) - 1))
    indices = np.searchsorted(_KNOTS, u, side="right") - 1
    b[np.arange(len(u)), np.minimum(indices, 11)] = 1.0
    for degree in (1, 2, 3):
        left = _KNOTS[:-degree]
        span = _KNOTS[degree:] - left
        # A repeated knot has zero support in the previous basis.
        weight = (u[:, None] - left) / np.where(span > 0, span, 1.0)
        b = weight[:, :-1] * b[:, :-1] + (1.0 - weight[:, 1:]) * b[:, 1:]
    return b


_STATION_BASIS = _basis(_GRID)
_DECODE_BASIS = _basis(np.arange(0.0, HORIZON_CM + 1.0, 2.0))


def _adaptive_basis(xyz):
    # The measured 12 m profile uses two 45 cm chords and a 25 cm Gaussian.
    # Truncated approaches use the same 240 intervals over the shorter route.
    forward = xyz[_FORWARD] - xyz
    back = xyz - xyz[_BACK]
    x, y, z = forward.T
    a, b, c = back.T
    yaw = np.arctan2(x*b - y*a, x*a + y*b)
    pitch = np.arctan2(z, np.hypot(x, y)) - np.arctan2(c, np.hypot(a, b))
    bend = np.degrees(np.hypot(yaw, 0.7 * pitch))
    bend[[0, -1]] = 0.0
    smooth = np.convolve(np.pad(bend, 20, mode="symmetric"), _GAUSSIAN, mode="valid")
    density = 1.0 - 4.0 * np.expm1(-smooth / 12.0)
    mass = np.empty_like(density)
    mass[0] = 0.0
    np.cumsum(density[1:] + density[:-1], out=mass[1:])
    mass *= HORIZON_CM / mass[-1]
    # Smooth the inverse density before fitting. The decoder can use fixed
    # knots, so no per-frame density table or extra model inputs are needed.
    station = _STATION_BASIS @ np.interp(_GREVILLE, mass, _GRID)
    return _basis(np.interp(_GRID[::2], station, _GRID))


def _fit(xyz, adaptive):
    basis = _adaptive_basis(xyz) if adaptive else _STATION_BASIS[::2]
    mid = basis[:, 1:-1]
    # Fit relative coordinates every 10 cm. The two endpoints are exact.
    target = xyz[::2] - xyz[0] - basis[:, -1:] * (xyz[-1] - xyz[0])
    control = np.empty((12, 3))
    control[0], control[-1] = xyz[0], xyz[-1]
    control[1:-1] = np.linalg.solve(mid.T @ mid, mid.T @ target) + xyz[0]
    return control


@dataclass(frozen=True, eq=False)
class RouteSpline:
    control_cm: np.ndarray
    length_cm: float
    remaining_cm: float
    offset_cm: np.ndarray
    correcting: bool

    def sample(self, distances_cm):
        """Decode XYZ at horizontal stations, clamping past the last sample."""
        distances = np.asarray(distances_cm, dtype=float)
        if distances.ndim != 1 or not np.isfinite(distances).all():
            raise ValueError("Expected a finite vector of route distances")
        if self.length_cm == 0.0:
            return np.repeat(self.control_cm[-1:], len(distances), axis=0)
        xyz = _DECODE_BASIS @ self.control_cm
        dx, dy = np.diff(xyz[:, :2], axis=0).T
        arc = np.empty(len(xyz))
        arc[0] = 0.0
        np.cumsum(np.hypot(dx, dy), out=arc[1:])
        # Match the route endpoints even when rounding a bend shortens it.
        arc *= self.length_cm / arc[-1]
        arc[-1] = self.length_cm
        return np.column_stack([np.interp(distances, arc, v) for v in xyz.T])


def fit_window(snapshot, station, feet):
    """Encode up to 12 m from the current projection onto the local path.

    The local path supplies the actual remaining distance to the global goal.
    A short-lived observer window must continue onto the route beyond its seam.
    """
    remaining = float(snapshot.remaining(station, feet))
    if not isfinite(remaining) or remaining < 0.0:
        raise ValueError("Invalid local route remaining distance")
    length = min(HORIZON_CM, remaining)
    if length > remaining - getattr(snapshot, "tail_cm", 0.0) + 1e-6:
        raise ValueError("Local route ended before the requested window")
    distances = _GRID * (length / HORIZON_CM)
    distances[-1] = length
    raw, residual = snapshot.view(station, feet, distances)
    xyz = np.asarray(raw, dtype=float)
    offset = np.array(residual, dtype=float)
    if (xyz.shape != (len(distances), 3) or offset.shape != (3,)
            or not np.isfinite(xyz).all() or not np.isfinite(offset).all()):
        raise ValueError("Invalid local route coordinates")
    # Projection onto the last segment can leave a sub-micron residual.
    if length <= 1e-6:
        length = 0.0
    elif np.array_equal(xyz[-1, :2], xyz[-2, :2]):
        raise ValueError("Local route ended before the requested window")
    # Include the existing cross-track recovery in what the planner checks.
    # A post-fit offset in the actor would move it off the checked curve.
    error = hypot(offset[0], offset[1])
    join = min(length, 140.0 + 1.4 * error)
    correcting = error > 12.0 and join > 50.0
    if correcting:
        strength = min(1.0, (error - 12.0) / 40.0)
        blend = strength * np.maximum(0.0, 1.0 - distances / join) ** 2
        xyz = xyz.copy()
        xyz[:, :2] += blend[:, None] * offset[:2]
    if length == 0.0:
        control = np.repeat(xyz[-1:], 12, axis=0)
    else:
        control = _fit(xyz, getattr(snapshot, "adaptive", True))
    control.flags.writeable = offset.flags.writeable = False
    return RouteSpline(control, length, remaining, offset, correcting)
