"""Strict decoder for a single tick of movable, player-blocking components."""

from __future__ import annotations

import re
from math import cos, dist, hypot, isfinite, radians, sin

from .environment_query import LEGACY_BUDGET, MAX_REPLY_BUDGET, NearbyQuery

SCHEMA = "silver_nearby_colliders.v1"
_QUERY_MODES = {1, 3, 5}
_TRAILER_MARGIN = 600


class SceneError(ValueError):
    """A missing or inconsistent observation must not be used as free space."""


def _number(text, lo=-1e9, hi=1e9):
    value = float(text)
    if not isfinite(value) or not lo <= value <= hi:
        raise SceneError("bad_measurement")
    return value


def _integer(text, lo=0, hi=2**31 - 1):
    value = int(text)
    if not lo <= value <= hi:
        raise SceneError("bad_integer")
    return value


def _xyz(text):
    items = text.split(",")
    if len(items) != 3:
        raise SceneError("bad_xyz")
    return [_number(v) for v in items]


def _key(text):
    if not re.fullmatch(r"[0-9a-f]{1,8}", text):
        raise SceneError("bad_object_id")
    return text


def _axes(angles):
    """World directions of local X, Y and Z for an Unreal rotator, in degrees."""
    p, y, r = map(radians, angles)
    cp, cy, cr, sp, sy, sr = cos(p), cos(y), cos(r), sin(p), sin(y), sin(r)
    return (
        (cp * cy, cp * sy, sp),
        (sr * sp * cy - cr * sy, sr * sp * sy + cr * cy, -sr * cp),
        (-cr * sp * cy - sr * sy, sr * cy - cr * sp * sy, cr * cp),
    )


def _rotate(axes, v):
    return [sum(k * d for k, d in zip(v, row)) for row in zip(*axes)]


def _round(v, n=3):
    return [round(k, n) for k in v]


def _box(center, axes, half, source):
    if len(half) != 3 or min(half) <= 0:
        raise SceneError("bad_box")
    extent = [sum(abs(k * d) for k, d in zip(half, row)) for row in zip(*axes)]
    return {
        "kind": "box",
        "source": source,
        "center_cm": _round(center),
        "half_extent_cm": _round(half),
        "axes": [_round(v, 7) for v in axes],
        "aabb_half_cm": _round(extent),
    }


def _capsule(center, axis, rad, half, source):
    if not 0 < rad <= half:
        raise SceneError("bad_capsule")
    return {
        "kind": "capsule",
        "source": source,
        "center_cm": _round(center),
        "axis": _round(axis, 7),
        "radius_cm": rad,
        "half_height_cm": half,
        "aabb_half_cm": _round(rad + (half - rad) * abs(k) for k in axis),
    }


def _sphere(center, radius, source):
    if radius <= 0:
        raise SceneError("bad_sphere")
    return {
        "kind": "sphere",
        "source": source,
        "center_cm": _round(center),
        "radius_cm": radius,
        "aabb_half_cm": [radius] * 3,
    }


def _mesh_part(text, origin, axes, scale):
    kind, *items = text.split(",")
    data = [_number(v, -1e6, 1e6) for v in items]

    def place(offset):
        return [p + scale * k for p, k in zip(origin, _rotate(axes, offset))]

    if kind == "P" and len(data) == 9 and scale == 1:
        # Bone-space capsule transformed by the live socket pose. The offset
        # is already in world axes, only the component origin was subtracted.
        index = _integer(items[0], 1, 32)
        center = [p + k / 10 for p, k in zip(origin, data[1:4])]
        length = hypot(*data[4:7])
        if not 998 <= length <= 1002:
            raise SceneError("invalid_capsule_axis")
        axis = [k / length for k in data[4:7]]
        return {**_capsule(center, axis, data[7] / 10, data[8] / 10, "physics_asset"), "body_index": index}
    if kind == "h" and len(data) == 6:
        # Compact local min/max for meshes with many parts, rounded outwards.
        data = [k / 10 for k in data] + [0.0, 0.0, 0.0, 1.0, 1.0, 1.0]
        kind = "H"
    if kind == "H" and len(data) == 12:
        # A separate local box for each convex hull. Do not fill the gaps
        # between parts, or claim the box reproduces a slanted convex face.
        a, b, t, s = data[:3], data[3:6], data[6:9], data[9:]
        center = place([k + (lo + hi) * m / 2 for lo, hi, k, m in zip(a, b, t, s)])
        half = [(hi - lo) * scale * m / 2 for lo, hi, m in zip(a, b, s)]
        return _box(center, axes, half, "mesh_convex_box")
    if kind == "S" and len(data) == 4:
        return _sphere(place(data[:3]), data[3] * scale, "mesh_simple_sphere")
    if kind == "B" and len(data) == 9:
        # FKBoxElem sizes are full dimensions, in contrast with UBoxComponent.
        box_axes = [_rotate(axes, v) for v in _axes(data[3:6])]
        return _box(place(data[:3]), box_axes, [k * scale / 2 for k in data[6:]], "mesh_simple_box")
    if kind == "C" and len(data) == 8:
        axis = _rotate(axes, _axes(data[3:6])[2])
        return _capsule(
            place(data[:3]), axis, data[6] * scale, (data[6] + data[7] / 2) * scale, "mesh_simple_capsule"
        )
    raise SceneError("bad_mesh_part")


def _shape(raw, origin, rotation):
    if raw.startswith("G,"):
        header, *parts = raw.split(";")
        if not 1 <= len(parts) <= 64:
            raise SceneError("bad_mesh_count")
        scale = _number(header[2:], 1e-6, 1e4)
        axes = _axes(rotation)
        bodies = [_mesh_part(part, origin, axes, scale) for part in parts]
        if len(bodies) == 1:
            return bodies[0]
        return {"kind": "compound", "source": "mesh", "parts": bodies}
    kind, *items = raw.split(",")
    data = [_number(k) for k in items]
    if kind == "V":
        return _box(origin, _axes(rotation), data, "traffic_collision_extent")
    if kind == "B":
        return _box(origin, _axes(rotation), data, "component")
    if kind == "C" and len(data) == 2:
        return _capsule(origin, _axes(rotation)[2], *data, "component")
    if kind == "S" and len(data) == 1:
        return _sphere(origin, data[0], "component")
    if kind == "A" and len(data) == 6 and min(data[3:]) >= 0 and max(data[3:]) > 0:
        # A render/component envelope is only an estimate of the collision body.
        return {
            "kind": "bounds",
            "source": "component_bounds",
            "center_cm": data[:3],
            "aabb_half_cm": data[3:],
        }
    raise SceneError("bad_shape")


def _type(row):
    _, actor, typ, profile, channel, enabled, mobility, to_player, from_player = row
    mode = _integer(enabled)
    if mode not in _QUERY_MODES or mobility != "2" or to_player != "2" or from_player != "2":
        raise SceneError("unexpected_filter_result")
    return {
        "actor_class": actor,
        "component_class": typ,
        "profile": profile,
        "object_channel": _integer(channel, 0, 31),
        "collision_enabled": mode,
        "movable": True,
        "blocks_player": True,
    }


def _component(row, types, player):
    _, tag, owner, key, pos, rot, velocity, shape = row
    spec = types[_integer(tag, 1, len(types)) - 1]
    if owner == player["id"]:
        raise SceneError("self_in_result")
    location, angles = _xyz(pos), _xyz(rot)
    geometry = _shape(shape, location, angles)
    return dict(
        **spec,
        owner_id=_key(owner),
        component_id=_key(key),
        origin_cm=location,
        rotation_pyr_deg=angles,
        native_velocity_cm_s=None if velocity == "-" else _xyz(velocity),
        shape=geometry,
    )


def _intents(data):
    # The manager slot is a row number for this tick. It is never a track ID.
    if data in ("empty", "full", "unavailable"):
        return {"traffic_intents": [], "intent_status": data}
    result = []
    try:
        for index, raw in enumerate(data.split(";"), start=1):
            slot, distance, speed, target, movement, state, motion, turn, config = raw.split(",")
            if _integer(slot, 1, 60) != index:
                raise SceneError("bad_fleet_slot")
            result.append(dict(slot=index, distance_cm=_number(distance, 0),
                               speed_cm_s=_number(speed, 0, 10000), target_speed_cm_s=_number(target, 0, 10000),
                               movement_index=_integer(movement, -1), reservation_state=_integer(state, 0, 255),
                               motion_status=_integer(motion, 0, 255), turn_status=_integer(turn, 0, 255),
                               config_id=_integer(config)))
    except (SceneError, ValueError, OverflowError):
        # Losing even one row can turn an ambiguous association into a false
        # unique match. Keep all collision measurements and drop all intents.
        return {"traffic_intents": [], "intent_status": "invalid"}
    return {"traffic_intents": result, "intent_status": "ready"}


def _budget_coverage(payload, fields, query, candidates, omitted, intent_full):
    """Report known byte losses. Uninspected candidates have unknown geometry."""
    _, _, unchecked, missing, required = fields
    unchecked, missing, required = map(_integer, (unchecked, missing, required))
    limit = 1536 if query.include_intents else 384
    if unchecked != max(0, candidates - limit) or unchecked + missing != omitted:
        raise SceneError("count_mismatch")
    emitted = payload.rfind("\nB1|") + 1  # include the last body line feed
    budget = query.reply_budget_bytes
    if (not 0 < emitted <= budget or len(payload) - emitted > _TRAILER_MARGIN
            or (required <= budget if missing or intent_full else required != emitted)):
        raise SceneError("byte_count_mismatch")
    reasons = []
    if unchecked:
        reasons.append("candidate_limit")
    if missing:
        reasons.append("reply_budget")
    if intent_full:
        reasons.append("intent_budget")
    return {
        "reply_budget_bytes": budget,
        "used_bytes": emitted,
        "required_bytes": required,
        "missing_bytes": required - emitted,
        "unchecked_candidates": unchecked,
        "omitted_components": missing,
        "truncation_reasons": reasons,
    }


def _decode(payload, query):
    if (not isinstance(payload, str) or not payload.isascii()
            or len(payload) > MAX_REPLY_BUDGET + _TRAILER_MARGIN):
        raise SceneError("bad_packet")
    rows = [line.split("|") for line in payload.splitlines()]
    if rows and rows[0][0] == "X":
        raise SceneError(rows[0][1])
    if len(rows) < 2 or rows[0][0] not in ("N1", "N2", "N2V", "N3V", "N4V", "N3O", "N5") or rows[-1][0] != "Z":
        raise SceneError("incomplete_packet")
    budget = LEGACY_BUDGET
    trailer = None
    if rows[-2][0] == "B1":
        trailer = rows.pop(-2)
        budget = _integer(trailer[1], LEGACY_BUDGET + 1, MAX_REPLY_BUDGET)
    if len(payload) > budget + _TRAILER_MARGIN:
        raise SceneError("bad_packet")
    intent = rows[0][0] in ("N4V", "N5")
    near = _integer(rows[0].pop(), 100, 5000) if rows[0][0] == "N5" else 0
    obstacles = rows[0][0] == "N3O"
    pad = (_integer(rows[0].pop(), 0 if intent or obstacles else 1, 1000)
           if intent or obstacles or rows[0][0] == "N3V" else 0)
    extra = {}
    if intent:
        if len(rows[-2]) != 2 or rows[-2][0] != "I":
            raise SceneError("incomplete_packet")
        extra = _intents(rows.pop(-2)[1])
    (
        _,
        level,
        clock,
        me,
        base,
        anchor,
        velocity,
        yaw,
        radius,
        half,
        channel,
        profile,
        mode,
        width,
        channels,
        total,
    ) = rows[0]
    args = NearbyQuery(int(width), vehicles_only=rows[0][0].endswith("V"),
                       height_pad_cm=pad, include_intents=intent, obstacles_only=obstacles, obstacle_width_cm=near,
                       reply_budget_bytes=budget)
    if level != "SP_OW_Main" or (query is not None and args != query):
        raise SceneError("wrong_scope")
    channels = [_integer(k, 0, 31) for k in channels.split(",")]
    if sorted(set(channels)) != channels or _integer(mode) not in _QUERY_MODES:
        raise SceneError("bad_profile")
    half = _number(half, 1, 500)
    base = _xyz(base)
    feet = _xyz(anchor) if anchor != "-" else None
    if feet and dist(base, feet) > 3:
        raise SceneError("player_feet_mismatch")
    player = {
        "id": _key(me),
        "feet_cm": feet or base,
        "feet_source": "role" if feet else "capsule",
        "center_cm": base[:2] + [round(base[2] + half, 3)],
        "velocity_cm_s": _xyz(velocity),
        "radius_cm": _number(radius, 1, half),
        "half_height_cm": half,
        "yaw_deg": _number(yaw),
        "channel": _integer(channel, 0, 31),
        "profile": profile,
    }
    v2 = rows[0][0] != "N1"
    totals = rows[-1]
    other = _integer(totals.pop()) if args.vehicles_only or obstacles or near else 0
    repeated = _integer(totals.pop()) if v2 else 0
    _, sent, ignored, fixed, excluded, errors, omitted = totals
    sent, ignored, fixed, excluded, errors, omitted = map(
        _integer, (sent, ignored, fixed, excluded, errors, omitted)
    )
    coverage = {}
    if trailer:
        coverage = _budget_coverage(payload, trailer, args, _integer(total), omitted,
                                    extra.get("intent_status") == "full")
    types, components, keys = [], [], {}
    duplicates = 0
    for row in rows[1:-1]:
        if row[0] == "T":
            spec = _type(row[:-1] if v2 else row)
            if v2 and row[-1] != "-":
                spec["asset"] = row[-1]
            types.append(spec)
        elif row[0] == "C":
            item = _component(row, types, player)
            key = item["component_id"]
            if key in keys:
                if item != keys[key]:
                    raise SceneError("conflicting_component")
                duplicates += 1
                continue
            keys[key] = item
            components.append(item)
        else:
            raise SceneError("bad_record")
    if (len(components) + duplicates != sent or
            sent + ignored + fixed + excluded + errors + omitted + repeated + other != _integer(total)):
        raise SceneError("count_mismatch")
    issues = []
    if omitted or coverage.get("truncation_reasons"):
        issues.append("truncated")
    if errors:
        issues.append("component_errors")
    if not feet:
        issues.append("no_foot_reference")
    estimated = sum(c["shape"]["kind"] == "bounds" for c in components)
    convex = sum(
        part["source"] == "mesh_convex_box"
        for c in components
        for part in c["shape"].get("parts", (c["shape"],))
    )
    if estimated:
        issues.append("bounds_only")
    return {
        "schema": SCHEMA,
        **extra,
        "map_id": level,
        "game_s": _number(clock, 0),
        "player": player,
        "quality": "partial" if issues else "ready",
        "issues": issues,
        "coverage": {
            **coverage,
            "vehicles_only": args.vehicles_only,
            "obstacles_only": obstacles,
            "obstacle_width_cm": near,
            "other_excluded": other,
            "half_width_cm": args.half_width_cm,
            "z_min_cm": round(base[2] - pad, 3) if pad else base[2],
            "z_max_cm": round(base[2] + 2 * half + pad, 3),
            "object_queries": channels,
            "candidates": _integer(total),
            "nonblocking": ignored,
            "fixed": fixed,
            "self_excluded": excluded,
            "returned": len(components),
            "duplicate_hits": repeated + duplicates,
            "failed": errors,
            "omitted": omitted,
            "bounds_only": estimated,
            "convex_boxes": convex,
        },
        "components": components,
    }


def decode_scene(payload, query=None):
    """Decode one hardware-independent capture. Only a live reader checks freshness."""
    try:
        return _decode(payload, query)
    except SceneError:
        raise
    except (ValueError, TypeError, IndexError, OverflowError) as exc:
        raise SceneError("malformed_scene") from exc
