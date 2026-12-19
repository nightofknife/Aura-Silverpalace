"""Add a PC ascent or descent trigger survey to an existing walking mesh. No game access."""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path


def _descent(move, row, values, names, trigger, landing, center, target):
    extent = move.field(values, "SMRapidDescent_TriggerExtent", names)
    threshold = move.field(values, "SMRapidDescent_AutoTriggerThreshold", names)
    rotation, _, scale = move.transform(row.get("SMSetup_Transform"), names)
    fx, fy, fz = move.rotate(rotation, (1, 0, 0))
    dx, dy = target[0]-center[0], target[1]-center[1]
    length = math.hypot(dx, dy)
    if (not extent or len(extent) != 3 or not all(0 < x <= 1000 for x in extent)
            or type(threshold) not in (int, float) or not 0 < threshold <= 1
            or tuple(scale) != (1., 1., 1.) or abs(fz) > .001 or length < 1
            or math.dist((fx, fy), (dx/length, dy/length)) > .001):
        raise ValueError("Invalid descent trigger dimensions, direction or threshold")
    reason = None
    if (abs(trigger[2]-(center[2]-extent[2])) > 45 or math.dist(trigger[:2], center[:2]) > 35):
        reason = "trigger_projection"
    elif (landing[2] >= trigger[2] or math.dist(landing[:2], target[:2]) > 35
          or abs(landing[2]-target[2]) > 45):
        reason = "landing_projection"
    return dict(trigger_extent_cm=extent, forward_xy=[dx/length, dy/length],
                auto_trigger_threshold=threshold, reason=reason)


def build(navigation, source, *, descent=False):
    os.environ.update(GRAYBOX_WORK=str(source / ".work"), GRAYBOX_ASSET_ROOT=str(source.parent),
                      GRAYBOX_NAV_SOURCE=str(navigation))
    import export_movement as move
    import read_tagged_properties as tags

    meta = json.loads((navigation / "navigation-index.json").read_bytes())
    anchors = json.loads((navigation / "navigation-anchors.json").read_bytes())
    nodes = {n["id"]: n for n in anchors["nodes"]}
    sources = anchors["source_nodes"]
    kind = "SMRapidDescent" if descent else "SMRapidAscent"
    name = "descent" if descent else "ascent"
    links = {link["from"]: link for link in anchors["links"] if link["kind"] == kind}
    entries = {}
    for path in sorted((source / ".work/logic").glob("DT_SpecialMoveSetup_100*.uasset")):
        names, rows = move.table(path)
        for _, row in rows:
            setup = move.field(row, "SMSetup_ID", names)
            device = f"special:{path.stem.split('_')[-1]}:{setup}"
            key = device + ":trigger"
            if key not in links:
                continue
            end = links[key]["to"]
            values, n = tags.tagged(row["SMSetup_Data"].data, names, 8)
            if (n != len(row["SMSetup_Data"].data) or device in entries or end != device + ":target"
                    or move.field(values, kind + "_SetupID", names) != setup):
                raise ValueError(f"Ambiguous {name} setup {device}")
            for node, field in ((key, "TriggerLocation"), (end, "TargetLocation")):
                record = sources[node]
                if (record["instance_id"] != setup or record["source"] != path.name
                        or record["interacting_object_id"] != sources[key]["interacting_object_id"]
                        or math.dist(move.field(values, kind + "_" + field, names), record["xyz_cm"]) > .01):
                    raise ValueError(f"Wrong {name} geometry {device}")
            trigger, landing = (nodes[k]["xyz_cm"] for k in (key, end))
            if descent:
                entries[device] = _descent(move, row, values, names, trigger, landing,
                                           sources[key]["xyz_cm"], sources[end]["xyz_cm"])
                continue
            radius = move.field(values, "SMRapidAscent_TriggerRadius", names)
            if type(radius) not in (float, int) or not 0 < radius <= 1000:
                raise ValueError(f"Invalid radius {device}")
            reason = None
            if (math.dist(trigger[:2], sources[key]["xyz_cm"][:2]) >= radius
                    or abs(trigger[2]-sources[key]["xyz_cm"][2]) > 45):
                reason = "trigger_projection"
            elif landing[2] <= trigger[2] or math.dist(landing[:2], sources[end]["xyz_cm"][:2]) > 35:
                reason = "landing_projection"
            entries[device] = dict(trigger_radius_cm=radius, reason=reason)
    if len(entries) != len(links) or not entries:
        raise ValueError(f"Missing rapid {name} setup data")
    docs = Path(__file__).resolve().parents[4] / "docs/research"
    for path in sorted(docs.glob(f"pc-interaction-{name}*.json")):
        sample = json.loads(path.read_bytes())
        if sample.get("mesh_revision") != meta["mesh_revision"]:
            continue
        forecast = sample["forecast"]
        _, start, end = forecast["link_id"].split("|")
        device = start.removesuffix(":trigger")
        settled = sample["action"]["settled"]
        if (device not in entries or end != device + ":target" or forecast["setup_id"] != sources[start]["instance_id"]
                or forecast["expected_surface"] != nodes[end]["polygon_ref"]
                or not settled["stationary"] or not settled["grounded"] or settled["special"]
                or math.dist(settled["feet_cm"][:2], nodes[end]["xyz_cm"][:2]) > (100 if descent else 35)
                or abs(settled["feet_cm"][2]-nodes[end]["xyz_cm"][2]) > 20):
            raise ValueError(f"Invalid field {name} {device}")
        entries[device]["observation"] = dict(client=sample["client"], seconds=settled["dt_ms"]/1000,
            sha256=sample["sha256"][name+"-after.jsonl"], landing_feet_cm=settled["feet_cm"],
            trigger_feet_cm=sample["action"]["initial_feet_cm"])
        if descent:
            if sample["actual_surface"] != forecast["expected_surface"]:
                raise ValueError(f"Wrong observed exit floor {device}")
            x, y = entries[device]["forward_xy"]
            dx, dy = (settled["feet_cm"][i]-sources[end]["xyz_cm"][i] for i in (0, 1))
            entries[device]["observation"].update(activation=sample["action"]["activation"],
                marker_cm=sample["action"].get("marker_cm"), forward_offset_cm=dx*x+dy*y)
    return dict(schema=f"silver_rapid_{name}s.v1", map_id=meta["map_id"], map_version=meta["map_version"],
                mesh_revision=meta["mesh_revision"], entries=entries)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("navigation", type=Path)
    parser.add_argument("source", type=Path)
    parser.add_argument("--descent", action="store_true", help="Build the separate directed descent survey")
    args = parser.parse_args()
    data = build(args.navigation.resolve(), args.source.resolve(), descent=args.descent)
    output = args.navigation / ("navigation-rapid-descents.json" if args.descent else "navigation-rapid-ascents.json")
    tmp = output.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_bytes(json.dumps(data, separators=(",", ":"), sort_keys=True, allow_nan=False).encode("utf-8"))
    tmp.replace(output)
    rows = data["entries"].values()
    print(len(rows), "anchors,", sum(not r["reason"] for r in rows), "placed,",
          sum("observation" in r for r in rows), "observed")
