"""Main-world quick travel selection. Pure geometry and route scores, no live input."""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from functools import lru_cache
import json
from math import dist, isfinite
from pathlib import Path

from .interaction_landing import _xyz

ATLAS = Path(__file__).resolve().parents[2] / "data/collection-atlas/coordinates.json"


@dataclass(frozen=True)
class FastTravelOptions:
    # Whole operation, from requesting the map through restored world control.
    seconds: float = 12.5
    min_saving: float = 1.5
    point_ids: tuple[int, ...] | None = None

    def __post_init__(self):
        valid = all(type(x) in (int, float) and isfinite(x) for x in (self.seconds, self.min_saving))
        if not valid or self.seconds <= 0 or self.min_saving < 0:
            raise ValueError("Expected a positive travel time and a nonnegative saving, in seconds")
        ids = self.point_ids
        if ids is not None and (not isinstance(ids, tuple) or any(type(i) is not int or i <= 0 for i in ids)
                                or len(set(ids)) != len(ids)):
            raise ValueError("Expected distinct pin IDs")


@dataclass(frozen=True)
class Pin:
    id: int
    block_id: int
    district: str
    zone: str
    marker_cm: tuple
    unlocked: bool | None = None
    spawn_cm: tuple | None = None
    yaw: float | None = None
    feet_cm: tuple | None = None
    surface: int | None = None

    def summary(self):
        return asdict(self)


@lru_cache(maxsize=1)
def atlas():
    """Known ordinary pins only. Subworld pins, task warps and save points are not destinations."""
    rows = json.loads(ATLAS.read_bytes())["points"]
    result = []
    for row in rows:
        if (row.get("layer") != "landmarks" or row.get("world_id") != 100 or row.get("npc_type") != 106
                or row.get("template_id") != 241406001 or not row.get("sequence_id")
                or row.get("client_block_id") != row.get("block_id")):
            continue
        ident, block = row["id"], row["block_id"]
        if (type(ident) is not int or ident <= 0 or type(block) is not int or block // 10**9 != 100
                or not _xyz(row["xyz_cm"])):
            raise ValueError("Invalid world pin")
        result.append(Pin(ident, block, row["district"], row["zone"], tuple(row["xyz_cm"])))
    if not result or len(result) != len({p.id for p in result}):
        raise ValueError("Empty or ambiguous pin catalog")
    return tuple(sorted(result, key=lambda p: p.id))


def unpack(text, pins):
    """A torn list is unusable. An individual disagreement is unknown, never locked or available."""
    header, *rows = text.split("|")
    if header not in ("ready", "busy") or len(rows) != len(pins):
        raise ValueError("Incomplete quick travel list")
    result = []
    for pin, row in zip(pins, rows):
        fields = row.split(",")
        if fields[0] != str(pin.id):
            raise ValueError("Unexpected point identity")
        if fields[1:] in (["0"], ["?"]):
            result.append(replace(pin, unlocked=False if fields[1] == "0" else None))
            continue
        if len(fields) != 6 or fields[1] != "1":
            raise ValueError("Malformed quick travel state")
        x, y, z, yaw = map(float, fields[2:])
        if not _xyz((x, y, z)) or not isfinite(yaw) or abs(yaw) > 180:
            raise ValueError("Invalid pin transform")
        result.append(replace(pin, unlocked=True, spawn_cm=(x, y, z), yaw=yaw))
    return header == "ready", tuple(result)


def project(planner, pin):
    """The engine provides a spawn transform, not a feet position. Do not snap through floors."""
    if planner.info["map_id"] != "SP_OW_Main" or pin.unlocked is not True or not _xyz(pin.spawn_cm):
        return None
    # Most PC spawns are about one capsule half-height above the walking
    # mesh. Some are already at ground level. Require support at exactly XY.
    column = planner.surfaces(pin.spawn_cm, snap_z_cm=140)
    if column.get("status") != "ok":
        return None
    nearby = [c for c in column["candidates"] if -140 <= c["offset_cm"][2] <= 30]
    if not nearby or any(abs(c["feet_cm"][2]-nearby[0]["feet_cm"][2]) > 5 for c in nearby):
        return None
    hit = planner.locate(nearby[0]["feet_cm"])
    if hit.get("status") != "ok" or hit["surface"] not in {c["surface"] for c in nearby}:
        return None
    return replace(pin, feet_cm=tuple(hit["feet_cm"]), surface=hit["surface"])


def choose(planner, origin, goal, pins, *, options, heading, travel, check, allowed=None, direct=None):
    """Compare a direct walk to at most one teleport plus a complete route to the same XYZ.

    A real direct plan may be kept. Preview origins are never installed as the
    active route. Return the chosen pin, any reusable direct plan, and evidence.
    """
    timed = options["route_style"] == "fastest"
    fee = travel.seconds
    rows = []
    feasible = []
    for pin in pins:
        if pin.unlocked is not True or travel.point_ids is not None and pin.id not in travel.point_ids:
            continue
        check()
        placed = project(planner, pin)
        if placed and dist(origin, placed.feet_cm) <= 150:
            rows.append(dict(point_id=pin.id, status="already_near"))
        elif placed:
            feasible.append(placed)
        else:
            rows.append(dict(point_id=pin.id, status="no_unique_floor"))
    report = dict(point_id=None, overhead_s=fee, min_saving_s=travel.min_saving, candidates=rows)
    if not feasible:
        report["reason"] = "no_usable_pins"
        return None, direct, report
    bounds = planner.arrival_bounds([origin, *(p.feet_cm for p in feasible)], goal, **options)
    if bounds["status"] != "ok":
        report["reason"] = bounds["status"]
        return None, direct, report
    # The bounds omit walls, turns, wait times and stopping. Allow slack for
    # arrival tolerance and prompt acquisition before an exact device stance.
    lower = bounds["seconds"]
    slack = .1 + (options.get("max_transfers", 1) if options.get("capabilities") else 0)
    if (len(lower) != len(feasible)+1 or
            any(type(x) not in (int, float) or not isfinite(x) or x < 0 for x in lower)):
        raise ValueError("Malformed travel bounds")
    ranking = [(0 if direct is not None else max(0, lower[0]-slack), 0, None)]
    ranking += [(max(0, t-slack)+fee+travel.min_saving, p.id, p) for p, t in zip(feasible, lower[1:])]
    best, winner = float("inf"), None
    for bound, ident, pin in sorted(ranking):
        check()
        row = dict(point_id=ident or None, optimistic_s=round(bound-(travel.min_saving if pin else 0), 4))
        rows.append(row)
        if bound > best:
            row["status"] = "slower_bound"
            continue
        if pin is None:
            if direct is None:
                direct = planner.plan(origin, goal, grounded=True, **heading, **options)
            route = direct
            links = [s["link_id"] for s in route.get("segments", [])[1::2]]
        else:
            pose = dict(camera_yaw=pin.yaw, character_yaw=pin.yaw, camera_pitch=0) if timed else {}
            route = planner.preview(pin.feet_cm, goal, surface=pin.surface, grounded=True, **pose, **options)
            links = route.get("links", [])
            if route.get("preview") is not True:
                row["status"] = "unverified_preview"
                continue
        check()
        row["status"] = route["status"]
        if route["status"] != "ok":
            row["reason"] = route.get("reason")
            if route.get("endpoint") == "goal" or route["status"] in ("model_unavailable", "planner_error"):
                report["reason"] = "unverified_destination"
                return None, direct, report
            continue
        seconds = route.get("estimated_seconds")
        if (type(seconds) not in (float, int) or not isfinite(seconds) or seconds < 0
                or timed and route.get("cost_model") != "pc_actor"
                or allowed is not None and any(key not in allowed for key in links)
                or len(links) > options.get("max_transfers", 100)):
            row["status"] = "unverified_route"
            continue
        total = seconds + (fee if pin else 0)
        row.update(links=links, cost_model=route.get("cost_model"), route_s=seconds, total_s=total)
        score = total + (travel.min_saving if pin else 0)
        if score < best or (pin is None and score == best):
            best, winner = score, pin
    report["point_id"] = winner.id if winner else None
    report["reason"] = "faster_pin" if winner else ("direct" if isfinite(best) else "no_prediction")
    return winner, direct, report
