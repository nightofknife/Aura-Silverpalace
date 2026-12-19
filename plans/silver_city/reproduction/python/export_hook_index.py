"""Build a separate offline lookup for observed PC hook markers. Never updates the mesh."""
import argparse
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import struct
import sys


def _direction(move, spline):
    """Retain the authored exit derivative. The last chord is only an approximation."""
    length = spline["length_cm"]
    tip = move.spline_at_distance(spline, length)
    last = spline["points"][-1]
    tangent = last.get("arrive")
    if tangent and "Curve" in (spline["points"][-2]["mode"] or ""):
        back = move.apply(spline["transform"], [x - t for x, t in zip(last["position"], tangent)])
    else:
        back = move.spline_at_distance(spline, max(0, length - 1))
    dx, dy = tip[0] - back[0], tip[1] - back[1]
    norm = math.hypot(dx, dy)
    count = max(2, math.ceil(length / 50))
    # The asset's sparse distance table is approximate. Measure the short entry
    # arc in 2 cm steps, then evaluate the spline at that parameter. A 50 cm
    # display chord misses the prompt by over 6 cm on 50122 in reverse.
    aim = min(175.0, .10 * length)
    previous, travelled = move.spline_at_distance(spline, 0), 0.
    for d in range(0, math.ceil(length), 2):
        bound = min(length, d + 2)
        point = move.spline_at_distance(spline, bound)
        step = math.dist(previous, point)
        if step and travelled + step >= aim:
            key = d + (bound - d) * (aim - travelled) / step
            break
        previous, travelled = point, travelled + step
    else:
        raise ValueError("Missing hook entry arc")
    return dict(length_cm=length, exit_xy=[dx / norm, dy / norm] if norm > .01 else None,
                aim_distance_cm=aim, aim_key_cm=key, aim_xyz_cm=move.spline_at_distance(spline, key),
                points_cm=[move.spline_at_distance(spline, length * j / count) for j in range(count + 1)])


def _directions(move, tags, names, setup, values, path_data, spline):
    if move.field(path_data, "bSMPath_Reversed", names):
        raise ValueError(f"Unexpected primary hook order {setup}")
    result = {"A_to_B": _direction(move, spline)}
    prop = values.get("SMFP_ReversedPathData")
    if prop is None or prop.data == bytes(4):
        return result
    if prop.nodes[0] != "OptionalProperty" or struct.unpack_from("<I", prop.data)[0] != 1:
        raise ValueError(f"Invalid optional reverse path {setup}")
    reverse, end = tags.tagged(prop.data, names, 4)
    if (end != len(prop.data) or move.field(reverse, "SMPath_SetupID", names) != setup
            or move.field(reverse, "bSMPath_Reversed", names) is not True):
        raise ValueError(f"Mismatched reverse hook {setup}")
    other = move.read_spline(reverse["SMPath_MainSplineData"], names)
    if other["loop"] or not 0 < other["length_cm"] <= 100_000:
        raise ValueError(f"Invalid reverse geometry {setup}")
    result["B_to_A"] = _direction(move, other)
    a, b = result["A_to_B"]["points_cm"], result["B_to_A"]["points_cm"]
    if max(math.dist(a[0], b[-1]), math.dist(b[0], a[-1])) > 1:
        raise ValueError(f"Reverse hook endpoints disagree {setup}")
    return result


def _fixed_approach(values):
    """Read the original Vector4/optional float, including unset second sectors."""
    sectors = []
    for field in ("SMHook_ValidSteradian1", "SMHook_ValidSteradian2"):
        prop = values[field]
        if prop.nodes[:2] != ("StructProperty", "Vector4") or len(prop.data) != 32:
            raise ValueError(f"Invalid fixed hook sector {field}")
        sector = struct.unpack("<4d", prop.data)
        if not all(map(math.isfinite, sector)) or not 0 <= sector[3] <= 4 * math.pi:
            raise ValueError(f"Invalid fixed hook solid angle {field}")
        if sector[3] > 0 and math.hypot(*sector[:3]) > .01:
            sectors.append(sector)
    prop = values.get("SMHook_ValidCheckDistance")
    limit = None
    if prop is not None and prop.data != bytes(4):
        if (prop.nodes[:2] != ("OptionalProperty", "FloatProperty") or len(prop.data) != 8
                or struct.unpack_from("<I", prop.data)[0] != 1):
            raise ValueError("Invalid optional fixed hook distance")
        limit = struct.unpack_from("<f", prop.data, 4)[0]
        if not math.isfinite(limit) or limit <= 0:
            raise ValueError("Invalid fixed hook distance")
    return dict(sectors=sectors, check_distance_cm=limit)


def build(navigation: Path, source: Path, *, routes=False, fixed_landings=False, fixed_routes=False):
    if sum((routes, fixed_landings, fixed_routes)) > 1:
        raise ValueError("Choose a single hook export mode")
    # The existing movement readers resolve their input roots at import time.
    os.environ.update(GRAYBOX_WORK=str(source / ".work"), GRAYBOX_ASSET_ROOT=str(source.parent),
                      GRAYBOX_NAV_SOURCE=str(navigation))
    import export_movement as move
    import read_tagged_properties as tags

    nav = json.loads((navigation / "navigation-index.json").read_bytes())
    raw = (navigation / "movement-links.json").read_bytes()
    candidates = json.loads(raw)["unverified_candidates"]

    def hooks(rows):
        return {row["device"]: row for row in rows if row.get("kind") in ("SMHook", "SMFP")}

    selected = hooks(candidates)
    original = json.loads((source / "movement-links.json").read_bytes())
    if not selected or selected != hooks(original["unverified_candidates"]):
        raise ValueError("Source hook records do not match the navigation bundle.")
    if fixed_routes:
        selected = {key: row for key, row in selected.items()
                    if row["kind"] == "SMHook" and row["fields"]["SMHook_Type"] == 3}
    result = {}
    for path in sorted((source / ".work/logic").glob("DT_SpecialMoveSetup_100*.uasset")):
        names, rows = move.table(path)
        for _, row in rows:
            setup = move.field(row, "SMSetup_ID", names)
            key = f"special:{path.stem.split('_')[-1]}:{setup}"
            if key not in selected:
                continue
            config = selected[key]
            if key in result or config["source"] != path.name:
                raise ValueError(f"Ambiguous setup {key}")
            values, end = tags.tagged(row["SMSetup_Data"].data, names, 8)
            if end != len(row["SMSetup_Data"].data):
                raise ValueError(f"Incomplete setup {key}")
            if config["kind"] == "SMHook":
                point = move.field(values, "SMHook_HookableLocation", names)
                if list(point) != config["fields"]["SMHook_HookableLocation"]:
                    raise ValueError(f"Hook point mismatch {key}")
                result[key] = dict(kind="hook", points_cm=[point])
                if fixed_landings or fixed_routes:
                    fields = config["fields"]
                    desired = move.field(values, "SMHook_DesiredLocation", names)
                    hook_type = move.field(values, "SMHook_Type", names)
                    if (move.field(values, "SMHook_SetupID", names) != setup
                            or fields["SMHook_SetupID"] != setup or hook_type != fields["SMHook_Type"]
                            or list(desired) != fields["SMHook_DesiredLocation"]):
                        raise ValueError(f"Fixed hook destination mismatch {key}")
                    if fixed_routes:
                        result[key] = dict(aim_xyz_cm=point, configured_target_cm=desired, **_fixed_approach(values))
                    else:
                        result[key]["fixed"] = dict(hook_type=hook_type, configured_target_cm=list(desired))
            else:
                path_data = move.substruct(values["SMFP_PathData"], names)
                if (move.field(path_data, "SMPath_SetupID", names) != setup
                        or list(move.transform(row.get("SMSetup_Transform"), names)[1]) != config["xyz_cm"]):
                    raise ValueError(f"Spline identity mismatch {key}")
                spline = move.read_spline(path_data["SMPath_MainSplineData"], names)
                length = spline["length_cm"]
                if not 0 < length <= 100_000 or spline["loop"]:
                    raise ValueError(f"Invalid open path {key}")
                if routes:
                    result[key] = _directions(move, tags, names, setup, values, path_data, spline)
                else:
                    count = math.ceil(length / 10)
                    points = [move.spline_at_distance(spline, length * j / count) for j in range(count + 1)]
                    if any(p is None for p in points):
                        raise ValueError(f"Missing path coordinates {key}")
                    result[key] = dict(kind="spline_hook", points_cm=points)
    if result.keys() != selected.keys():
        raise ValueError("Incomplete special-move source tables.")
    if routes:
        result = {key: paths for key, paths in result.items() if selected[key]["kind"] == "SMFP"}
    if fixed_landings:
        from plans.silver_city.src.services.navigation_planner import NavigationPlanner
        with NavigationPlanner(navigation) as planner:
            for entry in result.values():
                if "fixed" in entry:
                    _project_fixed(entry["fixed"], planner, nav)
    schema = "silver_fixed_paths.v1" if fixed_routes else "silver_hook_paths.v1" if routes else "silver_hook_map.v1"
    return dict(schema=schema,
                map_id=nav["map_id"], map_version=nav["map_version"],
                mesh_revision=nav["mesh_revision"], movement_sha256=sha256(raw).hexdigest(),
                source_bundle=source.parent.name, entries=result)


def _project_fixed(fixed, planner, nav):
    """Project only the configured destination, with the planner's ordinary foot tolerance."""
    goal = fixed["configured_target_cm"]
    hit = planner.locate(goal, snap_xy_cm=.5, snap_z_cm=45)
    if any(hit.get(k) != nav[k] for k in ("map_id", "map_version", "mesh_revision")):
        raise ValueError("Unexpected navigation revision during fixed-hook projection")
    if hit["status"] == "ok":
        fixed.update(status="projected", expected_surface=hit["surface"], expected_feet_cm=hit["feet_cm"])
    elif hit["status"] == "outside_coverage":
        # Diagnostic only. A remote lower street is not a landing on a roof.
        column = planner.surfaces(goal, snap_xy_cm=.5)
        if column["status"] not in ("ok", "outside_coverage"):
            raise ValueError(f"Unexpected fixed hook column response {column['status']}")
        fixed["status"] = "height_unresolved" if column["status"] == "ok" else "no_surface"
    elif hit["status"] == "surface_ambiguous":
        fixed["status"] = "surface_ambiguous"
    else:
        raise ValueError(f"Unexpected fixed hook location response {hit['status']}")


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("navigation", type=Path, help="Directory with navigation-index and movement-links")
    parser.add_argument("source", type=Path, help="Matching movement bundle with .work/logic")
    parser.add_argument("output", type=Path, nargs="?", help="New JSON file, never the navigation index")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--routes", action="store_true", help="Emit directed spline paths for the route builder on stdout")
    mode.add_argument("--fixed-routes", action="store_true", help="Emit type 3 configurations for the route builder")
    mode.add_argument("--fixed-landings", action="store_true",
                      help="Include candidate fixed hook destinations from the matched offline walk map")
    args = parser.parse_args()
    if (args.routes or args.fixed_routes) == (args.output is not None):
        parser.error("Specify one output file or choose --routes / --fixed-routes")
    index = build(args.navigation.resolve(), args.source.resolve(), routes=args.routes,
                  fixed_landings=args.fixed_landings, fixed_routes=args.fixed_routes)
    text = json.dumps(index, separators=(",", ":"), allow_nan=False)
    if args.routes or args.fixed_routes:
        print(text)
        raise SystemExit
    with args.output.open("x", encoding="utf8") as out:
        out.write(text)
    print(len(index["entries"]), "static hook records")
