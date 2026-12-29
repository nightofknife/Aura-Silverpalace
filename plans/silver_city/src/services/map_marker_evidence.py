"""Map marker identities and fresh, read-only completion evidence for one PC client."""
from __future__ import annotations

from functools import lru_cache
import json

from desktop.atlas import annotate_boxes
from tools import silver_chests, silver_collections

from .fast_travel import ATLAS
from .interaction_landing import _xyz
from .material_collection import EXTRA_CONTACTS, NAMES


@lru_cache(maxsize=1)
def _rows():
    """Keep subworld siblings for regional accounting, never for projection."""
    rows = {}
    zones = {}
    for point in json.loads(ATLAS.read_bytes())["points"]:
        uid = point["uid"]
        if (uid != f"{point['layer']}/{point['world_id']}/{point['id']}" or uid in rows
                or not _xyz(point["xyz_cm"])):
            raise ValueError("地图标注的实例编号或坐标无效。")
        rows[uid] = point
        if point["world_id"] == 100 and point["layer"] == "pickups":
            zones[point["block_id"]] = point["district"], point["zone"]
    # Use the same PC additions as the harvest task. These, too, must pass the
    # live template / block / XYZ / refresh check before their state is usable.
    for point in EXTRA_CONTACTS:
        uid = f"pickups/100/{point.id}"
        district, zone = zones[point.block]
        rows.setdefault(uid, dict(uid=uid, layer="pickups", id=point.id, world_id=100,
                                  source="采集物", mode="采集材料", kind=NAMES[point.item],
                                  district=district, zone=zone, block_id=point.block,
                                  client_block_id=point.client, xyz_cm=list(point.xyz),
                                  template_id=point.template, refresh_id=1003, focus=False))
    return rows


def _trackable(p):
    return p["layer"] in ("pickups", "rumors") or (p["layer"] == "treasures" and p["source"] == "箱体")


def catalog() -> dict[str, dict]:
    """Main-world annotations. Only trackable markers may be used as tour stops."""
    result = {}
    for uid, p in _rows().items():
        if p["world_id"] != 100:
            continue
        category = p["kind"] if p["mode"] == "采集材料" or p["layer"] == "treasures" else p["mode"]
        name = p["kind"]
        if p["source"] == "箱体":
            name += " · " + p["mode"]
        elif p["source"] == "传送点":
            name = f"{p['zone']}图钉 {p['id']}"
        result[uid] = dict(p, xyz_cm=list(p["xyz_cm"]), category=category, display_name=name,
                           trackable=_trackable(p))
    return result


def _sequence(p):
    return p["block_id"], p.get("sequence_id")


def _collectibles(pid, selected):
    # A single distribution is enough for ordinary pickups. Packages and
    # observations need their full exploration sequence, including hidden layers.
    groups = {_sequence(p) for p in selected.values() if p.get("sequence_id")}
    members = [p.copy() for p in _rows().values() if p["layer"] in ("pickups", "rumors")
               and (p["uid"] in selected or _sequence(p) in groups)]
    pickups = sorted((p for p in members if p["layer"] == "pickups"), key=lambda p: p["id"])
    rumors = [p for p in members if p["layer"] == "rumors"]
    if not pickups:
        # The existing batched reader needs a nonempty pickup ID list even for
        # an observation-only request. Exclude this control from the result.
        pickups.append(next(p.copy() for p in _rows().values()
                            if p["layer"] == "pickups" and not p.get("sequence_id")))
    states, counters = silver_collections.capture(pid, pickups, rumors)
    points = pickups + rumors
    # Never apply an observation flag to a pickup, or vice versa.
    if any(s not in ("ALCD?!" if p["layer"] == "pickups" else "ON?!")
           for p, s in zip(points, states, strict=True)):
        raise ValueError("收集状态与点位类型不匹配。")
    silver_collections.annotate(points, states, counters)
    return {p["uid"]: p["collected"] for p in points if p["uid"] in selected}


def _chests(pid, selected):
    blocks = {p["block_id"] for p in selected.values()}
    # The denominator includes mailboxes as well as chests from subworlds.
    points = [p.copy() for p in _rows().values()
              if p["layer"] == "treasures" and p["block_id"] in blocks]
    boxes = [p for p in points if p["source"] == "箱体"]
    annotate_boxes(points, *silver_chests.read_snapshot(pid, boxes))
    return {p["uid"]: p["opened"] for p in boxes if p["uid"] in selected}


def progress(pid: int, uids=None) -> dict[str, bool | None]:
    """True = confirmed gone/observed, False = still there, None = unknown.

    No position, line of sight, prior snapshot or inventory count is evidence.
    The caller handles arrival and keeps the result scoped to this world session.
    """
    rows = _rows()
    if uids is None:
        uids = (uid for uid, p in rows.items() if p["world_id"] == 100)
    result = dict.fromkeys([uids] if isinstance(uids, str) else uids)
    targets = {uid: p for uid in result
               if (p := rows.get(uid)) and p["world_id"] == 100 and _trackable(p)}
    for read, layers in ((_collectibles, ("pickups", "rumors")), (_chests, ("treasures",))):
        selected = {uid: p for uid, p in targets.items() if p["layer"] in layers}
        if selected:
            try:
                result.update(read(pid, selected))
            except (RuntimeError, ValueError):
                # Missing, torn or unavailable snapshots affect only this reader.
                # Leave every requested marker in this group unknown.
                pass
    return result
