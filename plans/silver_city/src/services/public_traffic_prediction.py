"""Separate confidence in stopped motion from precision of public vehicle bounds."""

from __future__ import annotations

from dataclasses import dataclass
from math import dist, hypot

import numpy as np

from .traffic_forecast import TRACKING_MARGIN_CM
from .traffic_prediction import TrafficPredictor


# Match PredictedBody's unknown-geometry margin and stopped-car restart model.
# Public AABBs do not establish a direction, so expansion is omnidirectional.
STATIONARY_MARGIN_CM = TRACKING_MARGIN_CM + 48.


@dataclass(frozen=True)
class _Still:
    first: float
    last: float
    seq: int
    n: int
    baseline: tuple

    @property
    def confirmed(self):
        return self.n >= 7 and self.last - self.first >= .55


def _stationary(parts, vehicle, body):
    """Require consistent zeros across the entire car or tram, including its doors."""
    if (vehicle["geometry"] != "component_bounds" or not vehicle["trend"]
            or vehicle["state"] != "stationary" or body.speed > 1. or body.speed_pending
            or hypot(*vehicle["trend"]["velocity_cm_s"]) > 1.):
        return False
    if body.kind == "tram" and sum(c["component_name"] == "BodyMesh" for c in parts) != 1:
        return False
    return all(c["shape"]["kind"] == "bounds" and c["motion"]["state"] == "stationary"
               and hypot(*c["native_velocity_cm_s"]) <= 1. and c["motion"]["speed_cm_s"] <= 1.
               for c in parts)


class StationaryBounds:
    """A stopped, still approximate vehicle. Preserve the entire predicted envelope.

    The planner may search around the obstacle when its *motion* is resolved.
    The wrapped predictor retains its original uncertainty flag, geometry pads,
    lane alternatives and timing allowances for every clearance test.
    """

    motion_stable = True
    approximate_geometry = True
    uncertain = False
    margin_cm = STATIONARY_MARGIN_CM

    def __init__(self, original, parts):
        self.original = original
        centers = np.asarray([c["shape"]["center_cm"] for c in parts], dtype=float)
        halves = np.asarray([c["shape"]["aabb_half_cm"] for c in parts], dtype=float)
        low, high = (centers - halves).min(axis=0), (centers + halves).max(axis=0)
        self.world_center_cm = (low + high) * .5
        self.world_half_cm = (high - low) * .5

    def __getattr__(self, key):
        # During a snapshot copy the wrapper may not yet have an original.
        return getattr(object.__getattribute__(self, "original"), key)

    @staticmethod
    def restart_padding_cm(seconds, slack_s=0.):
        t = np.minimum(np.maximum(np.asarray(seconds), 0.) + slack_s, 2.15)
        return 43. * t * t

    def distances(self, xyz, radius):
        delta = np.abs(np.asarray(xyz)[..., :2] - self.world_center_cm[:2]) - self.world_half_cm[:2]
        outside = np.linalg.norm(np.maximum(delta, 0.), axis=-1)
        return outside + np.minimum(delta.max(axis=-1), 0.) - radius

    def current_gap(self, player):
        """Raw gap to the observed footprint, excluding prediction and restart pads."""
        point = player["feet_cm"]
        dz = point[2] - self.world_center_cm[2]
        if dz > self.world_half_cm[2] or dz + 2 * player["half_height_cm"] < -self.world_half_cm[2]:
            return None
        return float(self.distances(point, player["radius_cm"]))

    def forecast(self, xyz, seconds, radius, height, *, slack_s=0.):
        base = self.original.forecast(xyz, seconds, radius, height, slack_s=slack_s)
        reserve = self.margin_cm + self.restart_padding_cm(seconds, slack_s)
        risk = self.distances(xyz, radius) - reserve
        dz = np.asarray(xyz)[..., 2] - self.world_center_cm[2]
        half = self.world_half_cm[2]
        return np.minimum(base, np.where((dz <= half + 8.) & (dz + height >= -half - 8.), risk, np.inf))

    def clearances(self, xyz, seconds, radius, height):
        return self.forecast(xyz, seconds, radius, height)

    def opening(self, xyz, player):
        """Check only the initial departure prefix, before clearing the static pad."""
        xy = np.vstack([player["feet_cm"], np.asarray(xyz, dtype=float)])[:, :2] - self.world_center_cm[:2]
        outside = xy - np.clip(xy, -self.world_half_cm[:2], self.world_half_cm[:2])
        gap = np.linalg.norm(outside, axis=1) - player["radius_cm"]
        if gap[0] <= 0 or len(gap) < 2 or gap[-1] < gap[0] + 12.:
            return False
        # Distance to a convex rectangle is convex along a chord. Its initial
        # derivative excludes shortcuts through a corner between two samples.
        derivative = np.sum(outside[:-1] * np.diff(xy, axis=0), axis=1)
        return bool(np.all(derivative >= -1.e-6) and np.all(gap >= gap[0] - 1.e-6))


def is_stationary_bounds(body):
    return isinstance(body, StationaryBounds)


class PublicTrafficPredictor(TrafficPredictor):
    """Keep lane and rail prediction active. Promote only fresh, stable bounds."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._still = {}
        self._stable_frames = self._departure_frames = 0
        self._stable_samples = self._departure_samples = 0
        self.last = []

    def update(self, scene, bodies):
        predicted = super().update(scene, bodies)
        self.last = []
        old, self._still = self._still, {}
        if not predicted:
            return predicted
        sample = scene["sample"]
        now, seq = scene["game_s"], sample["seq"]
        parts = {c["component_id"]: c for c in scene["components"]}
        vehicles = {v["track_id"]: v for v in scene["vehicles"]}
        confirmed = departures = 0
        for i, body in enumerate(predicted):
            vehicle = vehicles[body.track]
            components = [parts[k] for k in vehicle["component_ids"]]
            gap = None
            if _stationary(components, vehicle, body):
                ids = tuple((c["component_id"], c["motion"]["track_id"]) for c in components)
                key = scene["map_id"], sample["generation"], body.kind, body.track, ids
                bounds = tuple(x for c in components for x in (*c["origin_cm"], *c["shape"]["aabb_half_cm"]))
                prior = old.get(key)
                if (prior and 0. < now - prior.last <= .24 and prior.seq + 1 == seq
                        and dist(prior.baseline, bounds) <= .5):
                    still = _Still(prior.first, now, seq, prior.n + 1, prior.baseline)
                else:
                    still = _Still(now, now, seq, 1, bounds)
                self._still[key] = still
                if still.confirmed:
                    candidate = StationaryBounds(body, components)
                    observed = candidate.current_gap(scene["player"])
                    # An existing intersection is never a safe departure.
                    if observed is not None and observed > 0.:
                        predicted[i] = body = candidate
                        gap = observed
            if gap is None:
                gap = body.current_gap(scene["player"])
            stable = is_stationary_bounds(body)
            near = stable and gap <= STATIONARY_MARGIN_CM
            confirmed += int(stable)
            departures += int(near)
            self.last.append(dict(track=body.track, group=body.kind, lane=body.lane, branches=body.paths,
                                  speed=round(body.speed, 2), motion_stable=stable,
                                  approximate_geometry=vehicle["geometry"] != "collision",
                                  stationary_departure=near, approximate_gap_cm=gap, extent=body.extent))
        self._stable_frames += int(confirmed > 0)
        self._departure_frames += int(departures > 0)
        self._stable_samples += confirmed
        self._departure_samples += departures
        return predicted

    def report(self):
        return dict(super().report(), stationary_bounds_frames=self._stable_frames,
                    stationary_departure_frames=self._departure_frames,
                    stationary_bounds_samples=self._stable_samples, stationary_departure_samples=self._departure_samples)
