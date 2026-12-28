"""Nearby PC collision components, independent of the long range traffic query."""
from __future__ import annotations

from dataclasses import dataclass, replace
from math import atan2, cos, degrees, dist, hypot, radians, sin

import numpy as np

from .environment_query import NearbyQuery, ROAD_COMPONENT, TRAM_PREFIXES
from .traffic_forecast import TRACKING_MARGIN_CM, TrafficBody, _extent


OBSTACLE_QUERY = NearbyQuery(2500, obstacles_only=True, height_pad_cm=320)
ASCENT_CLASS = "BP_InteractableActorRapidAscent_C"
# PC 1.0.0.41 at the north church: the same two patrol actors transitioned
# into these battle characters at their recorded capsule positions. Do not
# exempt general Pawn objects, plot NPCs or an arbitrary class ending in NPC.
ENEMY_CLASSES = frozenset({"PatrolNPC", "SPCharacterAI"})


@dataclass(frozen=True)
class Obstacle(TrafficBody):
    """An oriented rectangle or a rounded segment in XY, with world-space Z limits."""
    rounding: float
    velocity: tuple
    component_id: str
    actor_class: str
    source: str
    approach: tuple | None = None

    def current_gap(self, player):
        x, y, z, yaw = self.poses[0]
        px, py, pz = player["feet_cm"]
        w, h, low, high = self.extent
        if pz >= z+high or pz+2*player["half_height_cm"] <= z+low:
            return None
        c, s = cos(radians(yaw)), sin(radians(yaw))
        u = abs((px-x)*c+(py-y)*s)-w+self.rounding
        v = abs((py-y)*c-(px-x)*s)-h+self.rounding
        return hypot(max(0., u), max(0., v))+min(0., max(u, v))-self.rounding-player["radius_cm"]

    def clearances(self, xyz, seconds, radius, height):
        return self.forecast(xyz, seconds, radius, height, slack_s=0.)

    def forecast(self, xyz, seconds, radius, height, *, slack_s):
        x, y, z, yaw = self.poses[0]
        w, h, low, high = self.extent
        c, s = cos(radians(yaw)), sin(radians(yaw))
        dx, dy, dz = xyz[..., 0]-x, xyz[..., 1]-y, xyz[..., 2]-z
        pad = TRACKING_MARGIN_CM
        if self.approach is not None and not self.speed:
            # Only the final centimetres of a verified approach need a
            # smaller tracking reserve. Both solid radii remain intact.
            gx, gy, reserve, reach = self.approach
            fraction = np.minimum(1., np.hypot(xyz[..., 0]-gx, xyz[..., 1]-gy)/reach)
            pad = reserve + (pad-reserve)*fraction**2
        if self.speed > 1:
            # Linear motion is credible only briefly. Cover timing error while
            # crossing, and refresh the observation before the next stride.
            t = np.clip(seconds, 0., 1.5)
            dx -= self.velocity[0]*t
            dy -= self.velocity[1]*t
            dz -= self.velocity[2]*t
            pad += np.minimum(100., self.speed*(slack_s+.18*t))
        u = np.abs(c*dx+s*dy)-w+self.rounding
        v = np.abs(c*dy-s*dx)-h+self.rounding
        gap = (np.hypot(np.maximum(0., u), np.maximum(0., v))
               + np.minimum(0., np.maximum(u, v))-self.rounding-radius)
        return np.where((dz < high) & (dz+height > low), gap-pad, np.inf)


def _part(shape, fallback_yaw, rotating):
    """Keep the horizontal projection of a tilted capsule or oriented box."""
    aabb = shape["aabb_half_cm"]
    if shape["kind"] in ("capsule", "sphere"):
        r = shape["radius_cm"]
        ax, ay, _ = shape.get("axis", (0., 0., 1.))
        run = (shape.get("half_height_cm", r)-r)*hypot(ax, ay)
        if rotating and run:
            r, run = r+run, 0.
        return run+r, r, r, degrees(atan2(ay, ax))
    if shape["kind"] == "bounds":
        width, depth = aabb[:2]
        yaw = 0.
    else:
        yaw = fallback_yaw
        c, s = cos(radians(yaw)), sin(radians(yaw))
        width, depth = _extent(shape, c, s), _extent(shape, -s, c)
    if rotating:
        r = hypot(width, depth)
        return r, r, r, 0.
    return width, depth, 0., yaw


def obstacles(scene):
    """Never combine children across a gap or count the car/tram a second time."""
    traffic = {k for v in scene.get("vehicles", ()) for k in v["component_ids"]}
    for item in scene["components"]:
        if (item.get("blocks_player") is not True or item.get("movable") is not True
                or item.get("actor_class") in ENEMY_CLASSES
                or item["component_id"] in traffic or item["component_class"] == ROAD_COMPONENT
                or (item.get("asset") or "").startswith(TRAM_PREFIXES)):
            continue
        motion = item.get("motion") or {}
        velocity = motion.get("velocity_cm_s") if motion.get("state") == "moving" else None
        if motion.get("state") in ("uncertain", "new", "discontinuity"):
            velocity = item.get("native_velocity_cm_s")
        velocity = tuple(velocity or (0., 0., 0.))
        speed = hypot(*velocity)
        if speed <= 1:
            velocity, speed = (0., 0., 0.), 0.
        turning = abs(motion.get("yaw_rate_deg_s") or 0.) > 10.
        shape = item["shape"]
        for i, part in enumerate(shape.get("parts", (shape,))):
            w, h, rounding, yaw = _part(part, item["rotation_pyr_deg"][1], turning)
            half = part["aabb_half_cm"][2]
            center = part["center_cm"]
            pose = (*center, yaw)
            kind = "pawn" if part["kind"] == "capsule" and item["object_channel"] == 2 else "object"
            track = (motion.get("track_id", item["component_id"]), i)
            yield Obstacle(kind, track, (w, h, -half, half), (pose,)*3, speed, False,
                           rounding, velocity, item["component_id"], item["actor_class"], part["source"])


def approach_obstacles(bodies, scene, action, end):
    """Match one stationary ascent body by class, location and floor. No interaction authority."""
    if not action or action["kind"] != "SMRapidAscent":
        return bodies
    center = action["aim_xyz_cm"][:2]
    floor = action["trigger"]["feet_cm"][2]
    if dist(end[:2], center) >= action["trigger_radius_cm"] or abs(end[2]-floor) > 45:
        return bodies
    matched = [o for o in bodies if o.actor_class == ASCENT_CLASS
               and dist(o.poses[0][:2], center) <= 2 and abs(o.poses[0][2]-floor) <= 95]
    if len(matched) != 1:
        return bodies
    body = matched[0]
    if body.speed or body.source != "mesh_simple_capsule" or body.rounding != body.extent[0]:
        return bodies
    item = next(c for c in scene["components"] if c["component_id"] == body.component_id)
    if ((item.get("motion") or {}).get("state") != "stationary"
            or dist(item["origin_cm"][:2], center) > 2 or abs(item["origin_cm"][2]-floor) > 45):
        return bodies
    gap = body.current_gap(dict(scene["player"], feet_cm=end))
    if gap is None or not 0 < gap < TRACKING_MARGIN_CM:
        return bodies
    approach = (*end[:2], gap*.5, action["trigger_radius_cm"])
    return tuple(replace(o, approach=approach) if o is body else o for o in bodies)


def contact_detail(bodies, scene, component_id, path):
    """Publish the currently conflicting shape with its actual ground gaps."""
    body = next((o for o in bodies if o.component_id == component_id), None)
    if body is None:
        return None
    player = scene["player"]
    end = path.points_cm[-1]
    gap = body.current_gap(dict(player, feet_cm=end))
    # A device is stationary world equipment even though the component is
    # marked movable. An ordinary navigation request cannot enter a solid
    # centre, or implicitly turn into permission to press an interaction key.
    occupied = False
    if (body.actor_class == ASCENT_CLASS and body.source == "mesh_simple_capsule"
            and gap is not None and gap < -path.radius_cm and not body.speed):
        item = next(c for c in scene["components"] if c["component_id"] == component_id)
        occupied = ((item.get("motion") or {}).get("state") == "stationary"
                    and abs(item["origin_cm"][2] - end[2]) <= 45)
    detail = dict(actor_class=body.actor_class, component_id=component_id, extent_cm=body.extent,
                  center_cm=body.poses[0][:3], gap_cm=body.current_gap(player), end_gap_cm=gap,
                  occupied_goal=occupied)
    # Expose a world-aligned exclusion margin only for a stationary box.
    # A following trip may use it to reject another endpoint inside this box.
    if (body.kind == "object" and body.source == "public_world_aabb" and not body.speed
            and not body.rounding and not body.poses[0][3] and gap is not None and gap < TRACKING_MARGIN_CM
            and any(c["component_id"] == component_id and (c.get("motion") or {}).get("state") == "stationary"
                    for c in scene["components"])):
        detail["stationary_box_pad_cm"] = player["radius_cm"] + TRACKING_MARGIN_CM
    return detail


class NearbyObstacles:
    """Only complete observations are published. No second read or stale cache."""

    def __init__(self):
        self.frames = self.enemies = 0
        self.visible, self.minimum_gap = {}, {}

    def sample(self, scene):
        self.frames += 1
        self.enemies += sum(item.get("actor_class") in ENEMY_CLASSES for item in scene["components"])
        result = tuple(obstacles(scene))
        self.observe(result, scene["player"])
        return result

    def observe(self, bodies, player):
        for body in bodies:
            kind = body.kind
            gap = body.current_gap(player)
            if gap is not None:
                self.visible[kind] = self.visible.get(kind, 0)+1
                self.minimum_gap[kind] = min(self.minimum_gap.get(kind, float("inf")), round(gap, 2))

    def report(self):
        return dict(frames=self.frames, enemy_components_skipped=self.enemies,
                    samples=self.visible.copy(), minimum_gap_cm=self.minimum_gap.copy())
