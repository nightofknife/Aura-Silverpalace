"""Frame-to-frame motion of selected PC colliders. No extrapolation or background polling."""

from __future__ import annotations

from dataclasses import dataclass
from math import atan2, degrees, hypot

from .environment_scene import SceneError
from .environment_vehicles import vehicles


@dataclass(frozen=True)
class _Last:
    position: tuple
    yaw: float
    still: int
    track_id: int
    start: tuple
    start_yaw: float
    interval: float


def _key(item):
    return (
        item["owner_id"],
        item["component_id"],
        item["component_class"],
        item["actor_class"],
        item["profile"],
        item.get("asset"),
        item["shape"]["kind"],
    )


def _trend(item, prior, dt, player_center, player_velocity, next_id):
    # Pivots do not fluctuate with animation or a rotating mesh's world AABB.
    pos = tuple(item["origin_cm"])
    yaw = item["rotation_pyr_deg"][1]
    if prior is not None:
        delta = [a - b for a, b in zip(pos, prior.position)]
        shift = hypot(*delta)
    if prior is None or shift > max(500.0, 12000.0 * dt):
        state = "new" if prior is None else "discontinuity"
        return _Last(pos, yaw, 0, next_id, pos, yaw, 0.0), {"state": state, "track_id": next_id}
    v = [d / dt for d in delta]
    turn = ((yaw - prior.yaw + 180) % 360 - 180) / dt
    translating = shift > max(0.05, dt)
    rotating = abs(turn) > max(1.0, 0.05 / dt)
    still = 0 if translating or rotating else prior.still + 1
    reported = item["native_velocity_cm_s"]
    if translating:
        state = "moving"
    elif rotating:
        state = "rotating"
    elif reported is not None and hypot(*reported) > 1:
        state = "uncertain"
        still = 0
    else:
        state = "stationary" if still >= 2 else "settling"
    offset = [a - b for a, b in zip(pos[:2], player_center[:2])]
    distance = hypot(*offset)
    closing = None
    if distance > 0.1:
        closing = sum((player_velocity[j] - v[j]) * offset[j] for j in range(2)) / distance
    direction = degrees(atan2(v[1], v[0])) % 360 if translating and hypot(*v[:2]) > 1 else None
    return _Last(pos, yaw, still, prior.track_id, prior.position, prior.yaw, dt), {
        "track_id": prior.track_id,
        "state": state,
        "dt_s": round(dt, 6),
        "velocity_cm_s": [round(k, 2) for k in v],
        "speed_cm_s": round(hypot(*v), 2),
        "heading_deg": round(direction, 2) % 360 if direction is not None else None,
        "yaw_rate_deg_s": round(turn, 2),
        "closing_xy_cm_s": round(closing, 2) if closing is not None else None,
    }


class ColliderTracker:
    """Two intervals at most. IDs last only for one uninterrupted component track."""

    def __init__(self):
        self._next_id = 1
        self.reset()

    def reset(self):
        self._scope = self._clock = self._center = None
        self._last = {}

    def update(self, scene, *, session=None):
        """Annotate an individually decoded scene. Never carry unseen contacts forward."""
        if scene["quality"] not in ("ready", "partial"):
            self.reset()
            raise SceneError("no_current_scene")
        player, clock = scene["player"], scene["game_s"]
        scope = (session, scene["map_id"], player["id"])
        if scope != self._scope:
            self.reset()
        dt = clock - self._clock if self._clock is not None else None
        if dt is not None and dt <= 0:
            if dt < 0:
                self.reset()
                raise SceneError("clock_reset")
            raise SceneError("clock_not_advanced")
        center = tuple(player["center_cm"])
        ego = None
        if dt is None or dt > 0.5 or dt < 0.005:
            self._last.clear()
        elif self._last:
            ego = [(a - b) / dt for a, b in zip(center, self._center)]
            if hypot(*ego) > 12000:
                self._last.clear()
        selected = {}
        for item in scene["components"]:
            key = _key(item)
            selected[key], item["motion"] = _trend(item, self._last.get(key), dt, center, ego, self._next_id)
            if selected[key].track_id == self._next_id:
                self._next_id += 1
        scene["vehicles"] = vehicles(scene["components"], self._last, _key, dt)
        if any(v["geometry"] == "tram_parts_only" for v in scene["vehicles"]):
            # World streaming can expose just the door proxy. A complete packet
            # alone cannot establish space around a partially represented tram.
            scene["quality"] = "partial"
            if "tram_parts_only" not in scene["issues"]:
                scene["issues"].append("tram_parts_only")
        self._scope, self._clock, self._center, self._last = scope, clock, center, selected
        return scene
