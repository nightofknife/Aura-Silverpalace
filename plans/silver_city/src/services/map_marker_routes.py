"""Plan one leg of a player-controlled tour. No session, input or visit receipts."""
from __future__ import annotations

from functools import cached_property
from itertools import chain
from math import dist

from .device_navigation import MODES, REVISIONS
from .fast_travel import FastTravelOptions, Pin, project
from .interaction_landing import _xyz
from .material_collection import selected_points, NAMES
from .material_grab import SNAIL
from .material_routes import Access, Approach, choose, contact_approaches, visible_approaches
from .material_sight import Scene


_DEVICES = {"SMRapidAscent": "升跃", "SMRapidDescent": "快速下降", "SMHook": "钩索", "SMFP": "滑索"}
_TRAVEL = FastTravelOptions()
# navigation-mesh.mjs uses this speed for its inexpensive short-route estimates.
_PIN_COST_CM = (_TRAVEL.seconds + _TRAVEL.min_saving) * 450


def landed(position, pin):
    """A hint to replan from actual feet, never proof of a teleport or visit."""
    goal = pin.get("feet_cm") if pin else None
    return (_xyz(position) and _xyz(goal) and dist(position[:2], goal[:2]) <= 400
            and abs(position[2] - goal[2]) <= 150)


def remaining_walk(position, path):
    """Project onto the closest walking segment in 3D. Preserve gaps at devices."""
    if not _xyz(position):
        return None
    best = None
    for index, leg in enumerate(path):
        if not leg:
            continue
        distance = dist(position, leg[0])
        if best is None or distance < best[0]:
            best = distance, index, 1, leg[0]
        for end, (a, b) in enumerate(zip(leg, leg[1:]), 1):
            dx, dy, dz = (v - u for u, v in zip(a, b))
            x, y, z = (v - u for u, v in zip(a, position))
            length2 = dx*dx + dy*dy + dz*dz
            if not length2:
                continue
            t = max(0., min(1., (x*dx + y*dy + z*dz) / length2))
            projection = [a[0]+t*dx, a[1]+t*dy, a[2]+t*dz]
            distance = dist(position, projection)
            if distance < best[0]:
                best = distance, index, end, projection
    if best is None or best[0] > 500:
        return None
    _, index, end, projection = best
    return index, [[projection, *path[index][end:]], *path[index+1:]]


def off_route(position, path):
    return remaining_walk(position, path) is None


def _pin(nav, row):
    if row.get("unlocked") is not True:
        return None
    # The atlas marker is where to click on the map, not where the player lands.
    pin = project(nav, Pin(**row))
    if pin is None:
        return None
    return dict(id=pin.id, district=pin.district, zone=pin.zone,
                name=f"{pin.district} · {pin.zone} · 思维图钉 {pin.id}",
                marker_cm=list(pin.marker_cm), feet_cm=list(pin.feet_cm))


class MarkerRoutes:
    """One V9 planner and a snapshot of the current character's ordinary pins."""

    def __init__(self, nav, points=()):
        if nav.info["map_id"] != "SP_OW_Main":
            raise ValueError("地图标注只支持主世界。")
        self.nav = nav
        self.pins = {p["id"]: p for row in points if (p := _pin(nav, row))}
        devices = tuple(k for k in MODES if nav.info.get(REVISIONS[k]))
        self.access = Access(nav, devices)
        self.height = nav.info.get("agent", {}).get("height_m", 1.92) * 100
        self.scene = None

    def rank(self, origin, targets):
        """Reorder outstanding points at each stop without all-pairs path queries."""
        def cost(target):
            xyz = target["xyz_cm"]
            direct = dist(origin, xyz)
            via = min((dist(pin["feet_cm"], xyz) for pin in self.pins.values()), default=float("inf"))
            return min(direct, _PIN_COST_CM + via), direct, target["uid"]

        return sorted(targets, key=cost)

    @cached_property
    def materials(self):
        return {p.id: p for p in selected_points({item: 0 for item in NAMES})}

    def _approaches(self, origin, target, check):
        x, y, z = target["xyz_cm"]
        if target.get("mode") == "采集材料":
            point = self.materials.get(target["id"])
            if point is None or point.xyz != (x, y, z):
                return
            yield contact_approaches(self.nav, point, origin, check, height=self.height)[0]
            if point.item == SNAIL:
                return
            # Elevated materials only: use the existing visibility-tested grab
            # stances. Do not shift ordinary chests or observations down a floor.
            if self.scene is None:
                self.scene = Scene.open(self.nav, check)
            self.scene.check = check
            sight = self.scene.target(point)
            yield visible_approaches(self.nav, point, origin, lambda p: sight.grade(p, self.height),
                                     check, height=self.height)[0]
            return
        # Most anchors are between the floor and the player's head. Query
        # several nearby faces so a prop or a disconnected rim cannot hide
        # another walkable stance. Candidates are sorted by projection error.
        column = self.nav.surfaces([x, y, z - 85], snap_xy_cm=300, snap_z_cm=195)
        if column["status"] == "ok":
            yield [Approach(tuple(h["feet_cm"]), h["region"], False) for h in column["candidates"]]

    def _vicinity(self, target, check):
        """Find nearby connected ground for a human handoff, never an interaction stance."""
        x, y, z = target["xyz_cm"]
        nearest = {}
        for dx in range(-1600, 1601, 400):
            for dy in range(-1600, 1601, 400):
                check()
                hits = self.nav.surfaces([x+dx, y+dy, z-80], snap_xy_cm=310, snap_z_cm=1140)
                for hit in hits.get("candidates", ()):
                    point, region = tuple(hit["feet_cm"]), hit["region"]
                    distance = dist(point, target["xyz_cm"])
                    cost = distance + 1.5*abs(point[2]-z+80)
                    if distance > 1800 or region in nearest and nearest[region][0] <= cost:
                        continue
                    if self.nav.locate(point).get("region") == region:
                        nearest[region] = (cost, point)
        yield [Approach(point, region, False) for region, (_, point) in
               sorted(nearest.items(), key=lambda entry: entry[1][0])]

    def plan(self, origin, target, *, check=lambda: None, allow_pin=True, allow_nearby=False):
        """Return only walkable polylines. Optional partial guidance ends at reachable ground."""
        check()
        if target.get("world_id", 100) != 100 or not _xyz(origin) or not _xyz(target.get("xyz_cm")):
            return dict(status="unreachable", reason="invalid_location")
        pins = {i: p["feet_cm"] for i, p in self.pins.items() if allow_pin and not landed(origin, p)}
        reason = "no_surface"
        exact = ((False, goals) for goals in self._approaches(origin, target, check))
        vicinity = ((True, goals) for goals in self._vicinity(target, check)) if allow_nearby else ()
        for partial, goals in chain(exact, vicinity):
            if not goals:
                continue
            # Reuse the material planner's directed connectivity screening,
            # travel overhead and actual mesh previews, without its executor.
            trip, reason = choose(self.nav, goals, origin, pins, self.access, check)
            if trip is None:
                continue
            check()
            devices = list(dict.fromkeys(link.partition("|")[0] for link in trip.links))
            route = self.nav.plan(pins.get(trip.pin, origin), trip.goal.feet, grounded=True,
                                  route_style="short", capabilities=devices, via_devices=list(trip.links) or None,
                                  **{MODES[k]: "estimated" for k in devices})
            check()
            if route["status"] != "ok":
                reason = route.get("reason") or route["status"]
                continue
            path, actions = [], []
            for step in route["segments"]:
                kind = step["kind"]
                if kind == "walk":
                    path.append(step["corners_cm"])
                else:
                    actions.append(dict(kind=kind, name=_DEVICES[kind], from_cm=step["trigger"]["feet_cm"],
                                        to_cm=step["end"]["feet_cm"], estimated=step.get("evidence") != "pc_observed"))
            pin = self.pins.get(trip.pin)
            return dict(status="ok", path=path, devices=actions, pin=pin, remote=trip.goal.remote,
                        goal_cm=list(trip.goal.feet), partial=partial,
                        seconds=route["estimated_seconds"] + (_TRAVEL.seconds if pin else 0))
        return dict(status="unreachable", reason=reason)
