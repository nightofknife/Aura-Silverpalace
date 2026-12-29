"""Bake PC material viewpoints and walk-up endpoints. Use --sand for the separate sand table."""
import argparse
from collections import Counter, defaultdict
import json
from math import cos, dist, sin, tau
from pathlib import Path
import sys
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plans.silver_city.src.services import material_collection as materials
from plans.silver_city.src.services import material_index, material_routes as routes
from plans.silver_city.src.services.fixed_walker import FixedWalker
from plans.silver_city.src.services.material_grab import MAX_RANGE_CM, SNAIL, aim_point, high_target
from plans.silver_city.src.services.material_sight import Scene
from plans.silver_city.src.services.material_stances import BlockedStance
from plans.silver_city.src.services.navigation_planner import FastestPlanner

HEIGHT = 192
CONTACT_CM = 110
# Recorded successful approaches, projected onto the current mesh before use.
OBSERVED = {
    1404003: (131941.054531, 64366.086938, 32988.856645),
    1404009: (131629.7, 64051., 32988.65),
}
# Shift the centres into open ground. The first ring for each point must
# still contain its successful live stop. Each offset is independently baked.
OFFSETS = {
    1404003: ((-8, 8), (-27, 28), (7, -4)),
    1404009: ((30, -20), (21, -55), (45, 14)),
}
# V9 stationary-box contact. Do not route through the occupied original goal.
BOX = BlockedStance((131963., 64272., 32988.), (132075., 63967., 33019.988397),
                    (290.122976, 300.167151, -169.942012, 169.942012), 80.)
DIRECTIONS = tuple((cos(tau*i/8), sin(tau*i/8)) for i in range(8))
FINE_DIRECTIONS = tuple((cos(tau*i/16), sin(tau*i/16)) for i in range(16))


def foot(nav, xyz, region=None, z=20):
    hit = nav.locate(xyz, snap_xy_cm=.5, snap_z_cm=z)
    if hit.get("status") != "ok" or (region is not None and hit["region"] != region):
        return None
    feet = tuple(hit["feet_cm"])
    if dist(feet[:2], xyz[:2]) > .5 or abs(feet[2]-xyz[2]) > z:
        return None
    return feet, hit["region"]


def bake_point(nav, scene, point, *, phase="both", has_contact=False):
    sand = point.item == routes.SAND
    use_remote = phase != "contact" and point.item != SNAIL
    sight = scene.target(point) if use_remote else None
    start = OBSERVED.get(point.id, point.xyz)
    box = BOX if point.id in OBSERVED else None
    groups = defaultdict(dict)

    def grade(feet, remote):
        if box and box.margin(feet, HEIGHT) <= 0:
            return 0
        if high_target(point, feet[2], HEIGHT) != remote:
            return 0
        center = (*feet[:2], feet[2]+HEIGHT/2)
        if remote:
            return sight.grade(feet, HEIGHT) if routes.in_reach(center, point.xyz) else 0
        return int(dist(center, point.xyz) <= routes.CONTACT_SEARCH_CM)

    def consider(feet, region, remote, rank=3):
        feet = tuple(feet)
        pool = groups[remote, region]
        if feet in pool:
            return
        score = grade(feet, remote)
        if not score:
            return
        gap = dist((*feet[:2], feet[2]+HEIGHT/2), point.xyz)
        if remote and gap > MAX_RANGE_CM-25 and rank == 3:
            return
        cost = abs(dist(feet[:2], point.xyz[:2])-450) if remote else gap
        pool[feet] = (rank, -score, cost, feet)

    if point.id in OBSERVED:
        hit = foot(nav, start)
        if hit:
            (x,y,z), region = hit
            for rank,(dx,dy) in enumerate(OFFSETS[point.id]):
                nearby = foot(nav,(x+dx,y+dy,z),region)
                if nearby:
                    consider(*nearby,remote=True,rank=rank)
    if phase != "remote":
        contact, _ = routes.contact_approaches(nav, point, start, lambda: None, height=HEIGHT)
        for choice in contact:
            consider(choice.feet, choice.region, False)
    if point.id == 1404003:
        for feet, region in box.nearby(nav, HEIGHT, lambda: None):
            consider(feet, region, True)
    if use_remote:
        for dense in (False, True):
            high = False
            for option in routes.positions(nav, point, start, remote=True, resolve_layers=True,
                                           height=HEIGHT, refine=dense):
                high |= high_target(point, option.feet[2], HEIGHT)
                consider(option.feet, option.region, True)
            if any(pool for (remote, _), pool in groups.items() if remote):
                break
            if not sand and has_contact and not high:
                break

    def margin(feet, region, remote, *, narrow=False):
        x,y,z = feet
        bound = 0
        sizes = (5, 10, 15, 25, 35, 50, 75, 100) if remote else (5, 10, 15, 25, 35)
        if box and remote:
            sizes = (5, 10, 15, 20, 25, 30, 35, 40, 50, 75, 100)
        if narrow:
            sizes = (2, *sizes)
        for radius in sizes:
            if box and box.margin(feet, HEIGHT) <= radius:
                return bound
            for dx,dy in (FINE_DIRECTIONS if box else DIRECTIONS):
                hit = foot(nav, (x+radius*dx,y+radius*dy,z),region)
                if hit is None or not grade(hit[0], remote):
                    return bound
            bound = radius
        return bound

    result = []
    for (remote, region), pool in sorted(groups.items()):
        accepted = []
        ranked = sorted(pool.values())
        for rank, _, _, pos in ranked:
            separation = 18 if rank<3 else (100 if remote else 55)
            if any(dist(pos, v["feet"]) < separation for v in accepted):
                continue
            hit = foot(nav, pos, region)
            if not hit or not grade(hit[0], remote):
                continue
            feet = hit[0]
            radius = margin(feet, region, remote, narrow=not remote and not sand)
            if not radius or (rank==0 and dist(feet[:2],start[:2]) > radius):
                continue
            stand = dict(feet=feet,region=region,remote=remote,radius_cm=radius,tolerance_z_cm=20)
            accepted.append(stand)
            result.append(((rank, remote, -radius, dist(start,feet)), stand))
            if len(accepted) == 3:
                break
        # An edge projection can be valid at its centre but miss the mesh
        # a few centimetres away. Search inward before dropping that region.
        if ranked and not accepted:
            options = []
            for _,_,_,(x,y,z) in ranked[:3]:
                for step in (6,12):
                    for dx,dy in DIRECTIONS:
                        hit = foot(nav,(x+dx*step,y+dy*step,z),region)
                        if not hit or not grade(hit[0],remote):
                            continue
                        radius = margin(hit[0],region,remote,narrow=True)
                        if radius:
                            options.append((-radius,dist(hit[0],start),hit[0]))
            if options:
                neg_radius, gap, feet = min(options)
                stand = dict(feet=feet,region=region,remote=remote,radius_cm=-neg_radius,tolerance_z_cm=20)
                result.append(((3, remote, neg_radius, gap),stand))
    stands = [item for _,item in sorted(result, key=lambda pair:pair[0])]
    if not sand:
        # The passing test uses the actual capsule centre. A wide area a
        # metre away should never displace a direct walk-through candidate.
        def contact_order(item):
            x, y, z = item["feet"]
            gap = dist((x,y,z+HEIGHT/2),point.xyz)
            return (gap > CONTACT_CM, gap, -item["radius_cm"])
        if phase == "contact":
            stands.sort(key=contact_order)
        return dict(item=point.item, xyz=point.xyz, aim=aim_point(point), stands=stands)
    return dict(xyz=point.xyz, aim=aim_point(point), stands=stands)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sand", action="store_true", help="Rebuild the white-sand table only")
    args = parser.parse_args()
    started = monotonic()
    targets = {k: 0 for k in materials.NAMES if (k == routes.SAND) == args.sand}
    points = sorted(materials.selected_points(targets), key=lambda p: p.id)
    if len(points) != (81 if args.sand else 240) or len({p.id for p in points}) != len(points):
        raise ValueError("Review changed material catalogue before baking")
    print("Loading offline navigation", flush=True)
    with FastestPlanner(actor=FixedWalker(), rollout_workers=0) as nav:
        metadata = {key: nav.info[key] for key in material_index.IDENTITY}
        scene = Scene.open(nav, lambda: None)
        data = dict(version=1, **metadata, height_cm=HEIGHT, range_cm=MAX_RANGE_CM, points={})
        print(metadata, flush=True)
        prefix = "sand" if args.sand else "material"
        file = material_index.DIRECTORY / f"{prefix}-stances-{metadata['mesh_revision']}.json"
        for phase in (("both",) if args.sand else ("contact", "remote")):
            counts = Counter()
            for i, pt in enumerate(points, 1):
                if phase == "remote":
                    item = data["points"][str(pt.id)]
                    if pt.item != SNAIL:
                        other = bake_point(nav, scene, pt, phase=phase, has_contact=bool(item["stands"]))
                        item["stands"].extend(other["stands"])
                else:
                    item = data["points"][str(pt.id)] = bake_point(nav, scene, pt, phase=phase)
                stands = item["stands"]
                counts["stands"] += len(stands)
                counts["covered"] += int(bool(stands))
                counts["remote"] += sum(v["remote"] for v in stands)
                if i % 20 == 0 or pt.id in OBSERVED:
                    print(phase, i, pt.id, dict(counts), round(monotonic()-started, 1), flush=True)
    # A cancelled or failed remote pass must not replace a complete table with contact-only data.
    text = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2)+"\n"
    file.write_text(text, encoding="utf8", newline="\n")
    print(file, dict(counts), round(monotonic()-started, 1), flush=True)


if __name__ == "__main__":
    main()
