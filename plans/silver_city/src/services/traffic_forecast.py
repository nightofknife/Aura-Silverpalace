"""Short-horizon traffic occupancy in the PC world. All coordinates are centimetres."""
from __future__ import annotations

from dataclasses import dataclass
from math import cos, hypot, radians, sin

import numpy as np

from .environment_vehicles import predict_vehicle


TRACKING_MARGIN_CM = 38.


def _extent(part, u, v):
    # Project a box or a capsule onto the vehicle's own longitudinal and lateral axes.
    if "axes" in part and "half_extent_cm" in part:
        return sum(abs(u*a[0]+v*a[1])*h for a, h in zip(part["axes"], part["half_extent_cm"]))
    if "half_height_cm" in part and "axis" in part:
        a = part["axis"]
        return part["radius_cm"] + abs(u*a[0]+v*a[1])*(part["half_height_cm"]-part["radius_cm"])
    half = part["aabb_half_cm"]
    return abs(u)*half[0]+abs(v)*half[1]


def _envelope(vehicle, components):
    """Keep a solid outer hull around a tram, including its doors, even on a bend."""
    yaw = radians(vehicle["yaw_deg"])
    c, s = cos(yaw), sin(yaw)
    x, y, z = vehicle["origin_cm"]
    front = side = 0.
    low, high = float("inf"), -float("inf")
    for cid in vehicle["component_ids"]:
        shape = components[cid]["shape"]
        for part in shape.get("parts", (shape,)):
            px, py, pz = part["center_cm"]
            dx, dy = px-x, py-y
            front = max(front, abs(c*dx+s*dy) + _extent(part, c, s))
            side = max(side, abs(-s*dx+c*dy) + _extent(part, -s, c))
            h = part["aabb_half_cm"][2]
            low, high = min(low, pz-h-z), max(high, pz+h-z)
    if vehicle["geometry"] == "tram_parts_only":
        # Incomplete streaming is not evidence of a gap through the carriage.
        # Enlarge to at least the rounded-up dimensions of the sampled railway bus.
        front, side = max(front, 760.), max(side, 225.)
        low, high = min(low, -60.), max(high, 560.)
    return front, side, low, high


@dataclass(frozen=True)
class TrafficBody:
    kind: str
    track: int
    extent: tuple
    poses: tuple
    speed: float
    uncertain: bool

    def moving_out(self, player):
        """The pawn must already be opening lateral separation on its own side."""
        x, y, _, yaw = self.poses[0]
        px, py, _ = player["feet_cm"]
        vx, vy, _ = player["velocity_cm_s"]
        c, s = cos(radians(yaw)), sin(radians(yaw))
        side = c*(py-y)-s*(px-x)
        return abs(side) > 10 and (c*vy-s*vx)*(1 if side > 0 else -1) > 65

    def current_gap(self, player):
        x, y, z, yaw = self.poses[0]
        px, py, pz = player["feet_cm"]
        front, side, low, high = self.extent
        if pz > z+high or pz+2*player["half_height_cm"] < z+low:
            return None
        c, s = cos(radians(yaw)), sin(radians(yaw))
        dx, dy = px-x, py-y
        return hypot(max(0., abs(c*dx+s*dy)-front), max(0., abs(c*dy-s*dx)-side))-player["radius_cm"]

    def clearances(self, xyz, seconds, radius, height):
        """Signed horizontal clearance at corresponding player times, after uncertainty."""
        # Interpolate through measured prediction intervals. Farther out, use the
        # last tangent for early warnings only, then resample on the next tick.
        start, near, far = self.poses
        t = np.minimum(seconds, 2.)
        a, b = np.minimum(t/.2, 1.), np.maximum((t-.2)/.3, 0.)

        def axis(k):
            return start[k] + (near[k]-start[k])*a + (far[k]-near[k])*b

        yaw = np.radians(axis(3))
        c, s = np.cos(yaw), np.sin(yaw)
        dx, dy = xyz[..., 0]-axis(0), xyz[..., 1]-axis(1)
        z = xyz[..., 2] - axis(2)
        half_x, half_y, low, high = self.extent
        across = np.abs(-s*dx+c*dy)-half_y
        along = np.abs(c*dx+s*dy)-half_x
        # Signed distance distinguishes clearing a corner from waiting in the
        # centre of an oncoming tram, even when both forecasts overlap.
        gap = (np.hypot(np.maximum(0., along), np.maximum(0., across))
               + np.minimum(0., np.maximum(along, across)) - radius)
        pad = TRACKING_MARGIN_CM + min(self.speed/350., 1.)*np.minimum(t*90., 85.)
        if self.uncertain:
            pad = pad + 48.
        return np.where((z <= high+8.) & (z+height >= low-8.), gap-pad, np.inf)


def bodies(scene):
    """Do not merge different cars on the same manager. A new track has no historic trend."""
    objects = {c["component_id"]: c for c in scene["components"] if c["blocks_player"]}
    for v in scene["vehicles"]:
        if not v["component_ids"] or any(k not in objects for k in v["component_ids"]):
            continue
        start = (*v["origin_cm"], v["yaw_deg"])
        trend = v.get("trend")
        poses = [start]
        for dt in (.2, .5):
            if not trend:
                poses.append(start)
            else:
                p = predict_vehicle(v, dt)
                delta = (p["yaw_deg"]-start[3]+180) % 360-180
                poses.append((*p["origin_cm"], start[3]+delta))
        yield TrafficBody(v["kind"], v["track_id"], _envelope(v, objects), tuple(poses),
                          hypot(*trend["velocity_cm_s"][:2]) if trend else 0.,
                          not trend or v["geometry"] != "collision")
