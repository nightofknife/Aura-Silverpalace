"""Decode a same-tick public PC scene, player and movable blocker query."""

from __future__ import annotations

from math import atan2, degrees, dist, hypot, isfinite
from zipfile import BadZipFile

from .environment_query import ROAD_COMPONENT, TRAM_PREFIXES
from .environment_scene import SCHEMA, SceneError, _axes, _box, _capsule, _sphere
from .environment_tracking import ColliderTracker
from .traffic_map import load_traffic_map


QUERY = {"items": [
    {"method": "scene.get", "args": {}},
    {"method": "player.get", "args": {}},
    {"method": "collision.nearby", "args": {"radius_cm": 2500, "max_dz_cm": 1000, "limit": 64}},
]}
_BOX = QUERY["items"][-1]["args"]
# PC .19, 2059 BodyMesh samples across seven rail lines: the component
# center was 239.64–244.32 cm above the spline. The world AABB half-height
# grew to 370.89 cm on grades. Only the reference point uses this offset.
_TRAM_CENTER_TO_RAIL_CM = 240.


def _check(condition, reason):
    if not condition:
        raise SceneError(reason)


def _number(value):
    _check(type(value) in (int, float) and abs(value) < 1e9 and isfinite(value), "invalid_value")
    return value


def _xyz(values):
    _check(isinstance(values, (list, tuple)) and len(values) == 3, "invalid_xyz")
    return [_number(v) for v in values]


def _name(value):
    _check(isinstance(value, str) and 0 < len(value) < 1024, "invalid_identifier")
    return value


def _component(row):
    _check(isinstance(row, dict) and row.get("movable_blocker", True) is True
           and row.get("identity_status", "resolved") == "resolved", "unknown_blocking_identity")
    _check(type(row["approximate"]) is bool, "missing_precision")
    kind = row["shape"]
    position, rotation = _xyz(row["center_cm"]), _xyz(row["angles_deg"])
    if kind == "capsule":
        shape = _capsule(position, _axes(rotation)[2], _number(row["radius_cm"]),
                         _number(row["half_height_cm"]), "public_capsule")
    elif kind == "sphere":
        shape = _sphere(position, _number(row["radius_cm"]), "public_sphere")
    elif kind in ("box", "oriented_box", "obb"):
        shape = _box(position, _axes(rotation), _xyz(row["half_cm"]), "public_box")
    elif kind == "world_aabb":
        half = _xyz(row["half_cm"])
        _check(min(half) >= 0 and max(half) > 0, "invalid_bounds")
        shape = dict(kind="bounds", source="public_world_aabb", center_cm=position, aabb_half_cm=half)
    else:
        raise SceneError("unsupported_shape")

    actor = _name(row["owner_class"])
    # collision.nearby already filters for bilateral blocking. Its public
    # reply has no object channel, so this label only selects pawn geometry.
    pawn = kind == "capsule" and any(k in actor for k in ("NPC", "Character", "Pawn"))
    name = row.get("component_name")
    return dict(component_id=_name(row["component_oid"]), owner_id=_name(row["owner_oid"]),
                component_class=_name(row["component_class"]), actor_class=actor,
                component_name="" if name in (None, "") else _name(name),
                movable=True, blocks_player=True, object_channel=2 if pawn else None,
                profile="public_movable_blocker", origin_cm=position, rotation_pyr_deg=rotation,
                shape=shape, approximate=row["approximate"] or kind == "world_aabb",
                native_velocity_cm_s=_xyz(row["velocity_cm_s"]))


def _player(row):
    _check(row["player_controlled"] is True and row["local_pawn"] is True, "player_not_controlled")
    feet, center = _xyz(row["feet_cm"]), _xyz(row["center_cm"])
    radius, half = _number(row["capsule_radius_cm"]), _number(row["capsule_half_height_cm"])
    _check(0 < radius <= half and dist([*feet[:2], feet[2] + half], center) <= 4,
           "invalid_player_capsule")
    return dict(id=_name(row["oid"]), feet_cm=feet, center_cm=center, radius_cm=radius,
                half_height_cm=half, velocity_cm_s=_xyz(row["velocity_cm_s"]),
                yaw_deg=_xyz(row["rotation_deg"])[1])


def _components(packet, player):
    _check(packet["scope"] == "collision_box" and packet["complete"] is True
           and packet["scan_limited"] is False and isinstance(packet["rows"], list)
           and all(type(packet[k]) is int for k in ("failed", "omitted", "matched"))
           and packet["failed"] == packet["omitted"] == 0
           and packet["matched"] == len(packet["rows"]) <= _BOX["limit"], "truncated")
    parts = [_component(row) for row in packet["rows"]]
    _check(len({c["component_id"] for c in parts}) == len(parts), "duplicate_component")
    _check(not any(c["owner_id"] == player["id"] for c in parts), "self_collision")
    return parts


def _groups(components):
    # One road manager can own several cars. Tram chassis and doors from
    # the same actor, in contrast, must be enclosed by one continuous hull.
    trams = {}
    for item in components:
        if item["component_class"] == ROAD_COMPONENT:
            yield "road", [item]
        elif (item["actor_class"].startswith("BP_TramBase")
              or item["component_name"].startswith(TRAM_PREFIXES)):
            trams.setdefault(item["owner_id"], []).append(item)
    for parts in trams.values():
        parts.sort(key=lambda c: (c["component_name"] != "BodyMesh", c["component_id"]))
        yield "tram", parts


def _rail_yaw(position):
    """Accept a heading for a newly visible tram only on a unique directed rail."""
    try:
        graph = load_traffic_map()
    except (OSError, ValueError, KeyError, IndexError, BadZipFile):
        return None
    hits = {f.lane: f for yaw in (0, 90, 180, -90) for f in graph.locate("tram", position, yaw)}
    if len(hits) != 1:
        return None
    key, fix = next(iter(hits.items()))
    lane = graph.lanes[key]
    delta = lane.sample(fix.s + 12) - lane.sample(fix.s - 12)
    return degrees(atan2(delta[1], delta[0]))


def _motion(kind, lead, position, now, prior):
    # An AABB's zero Euler angles cannot identify a heading. Prefer measured
    # travel, or consistent native road velocity. Rail components can report
    # zero native velocity throughout a trip.
    velocity = source = None
    dt = now - prior[0] if prior else 0.
    if .005 <= dt <= .3:
        delta = [(a - b) / dt for a, b in zip(position, prior[1])]
        if hypot(*delta) < 2200:
            velocity, source = delta, "displacement"
    native = lead["native_velocity_cm_s"]
    if (kind == "road" and 12 < hypot(*native[:2]) < 2200 and
            (velocity is None or dist(velocity[:2], native[:2]) <= max(150., .48 * hypot(*velocity[:2])))):
        velocity, source = native, "component"
    moving = velocity is not None and hypot(*velocity[:2]) > 12.
    yaw = degrees(atan2(velocity[1], velocity[0])) if moving else prior[2] if prior else None
    if yaw is None and kind == "tram":
        yaw = _rail_yaw(position)
    if yaw is None and lead["shape"]["kind"] == "box":
        yaw = lead["rotation_pyr_deg"][1]
    trend = None
    if moving or (velocity is not None and lead["motion"]["state"] == "stationary"):
        trend = dict(velocity_cm_s=velocity if moving else [0., 0., 0.],
                     velocity_source=source, yaw_rate_deg_s=0., window_s=dt)
    return yaw, trend


class SceneDecoder:
    """Maintain only consecutive observations from this game and scene epoch."""

    def __init__(self, pid, epoch, version=None):
        self.pid, self.epoch, self.version = pid, epoch, version
        self.tracker = ColliderTracker()
        self.seq = 0
        self.last_seq = None
        self._previous = {}

    def reset(self):
        self.tracker.reset()
        self._previous.clear()

    def decode(self, meta, rows, *, age_ms=0.):
        self.seq += 1
        try:
            return self._decode(meta, rows, age_ms)
        except SceneError as exc:
            if str(exc) != "clock_not_advanced":
                self.reset()
            raise
        except (KeyError, TypeError, ValueError, IndexError, OverflowError) as exc:
            self.reset()
            raise SceneError("invalid_public_packet") from exc

    def _decode(self, meta, rows, age_ms):
        _check(meta["game_pid"] == self.pid and meta["scene_epoch"] == self.epoch, "session_changed")
        sequence = meta["sample_seq"]
        _check(type(sequence) is int and (self.last_seq is None or sequence > self.last_seq), "stale_sequence")
        if self.last_seq is not None and sequence != self.last_seq + 1:
            self.reset()
        self.last_seq = sequence
        scene, pawn, packet = rows
        now = _number(scene["time_s"])
        ages = (_number(age_ms), _number(meta["sample_age_ms"]))
        _check(0 <= min(ages) and max(ages) <= 150, "delayed_sample")
        _check(meta["map"] == scene["map"] == "SP_OW_Main" and abs(now - _number(meta["time_s"])) < .001,
               "map_or_clock_changed")
        _check(scene["paused"] is False, "paused")
        player = _player(pawn)
        parts = _components(packet, player)
        issues = ["bounds_only"] if any(c["approximate"] for c in parts) else []
        sample = dict(seq=self.seq, public_seq=sequence, generation=self.epoch,
                      client_version=self.version, age_ms=round(max(ages), 3))
        coverage = dict(half_width_cm=_BOX["radius_cm"], height_pad_cm=_BOX["max_dz_cm"], complete=True)
        result = dict(schema=SCHEMA, quality="partial" if issues else "ready", issues=issues,
                      player=player, components=parts, map_id=scene["map"], game_s=now,
                      traffic_intents=[], intent_status="unavailable", coverage=coverage, sample=sample)
        self.tracker.update(result, session=(self.pid, self.epoch, self.version))
        self._vehicles(result)
        return result

    def _vehicles(self, scene):
        current, vehicles = {}, []
        now = scene["game_s"]
        for kind, parts in _groups(scene["components"]):
            lead = parts[0]
            motion = lead["motion"]
            track = motion["track_id"]
            position = list(lead["origin_cm"])
            if kind == "tram":
                # The full, slope-dependent box remains in the collider. The
                # predictor derives its top and bottom relative to this pivot.
                calibrated = (lead["component_name"] == "BodyMesh" and lead["actor_class"] == "BP_TramBase_C"
                              and lead["component_class"] == "StaticMeshComponent"
                              and lead["shape"]["kind"] == "bounds")
                position[2] -= _TRAM_CENTER_TO_RAIL_CM if calibrated else lead["shape"]["aabb_half_cm"][2]
            yaw, trend = _motion(kind, lead, position, now, self._previous.get(track))
            current[track] = (now, position, yaw)
            geometry = "component_bounds" if any(c["approximate"] for c in parts) else "collision"
            if kind == "tram" and lead["component_name"] != "BodyMesh":
                geometry = "tram_parts_only"
                if geometry not in scene["issues"]:
                    scene["issues"].append(geometry)
                    scene["quality"] = "partial"
            vehicles.append(dict(kind=kind, track_id=track, origin_cm=position,
                                 yaw_deg=0. if yaw is None else yaw, heading_known=yaw is not None,
                                 geometry=geometry, component_ids=[c["component_id"] for c in parts],
                                 state=motion["state"], trend=trend,
                                 closing_xy_cm_s=motion.get("closing_xy_cm_s")))
        self._previous = current
        scene["vehicles"] = vehicles
