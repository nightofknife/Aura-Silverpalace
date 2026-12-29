"""Choose walkable pickup positions, including roof access from free world pins."""
from collections import defaultdict
from dataclasses import dataclass, replace
from functools import cached_property
from itertools import chain
from math import atan2, cos, dist, isfinite, sin, tau

from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import material_timing as timing
from .device_navigation import MODES, controlled, feet
from .fast_travel import FastTravelOptions
from .interaction_map import HookMap
from .material_grab import MAX_RANGE_CM, SNAIL, high_target
from .material_index import components
from .material_movement import _require_stop
from .material_preview import preflight
from .material_sand_sites import HEIGHT_CM, SAND, SandSite, read_table
from .material_sight import Scene
from .material_stances import BlockedStance
from .motion_sampler import check_navigation_combat


CORE = 41030003
TRANSFER_LIMIT = 4
# A search limit for contact candidates, not an inferred pickup radius.
CONTACT_SEARCH_CM = 200
FIRST_SAND_PREDICTIONS = 2


class _DeferSand(Exception):
    """Leave the remaining pin predictions for this point's second visit."""


@dataclass(frozen=True)
class Approach:
    feet: tuple
    region: int
    remote: bool
    site: SandSite | None = None


@dataclass(frozen=True)
class Trip:
    goal: Approach
    pin: int | None
    links: tuple
    seconds: float
    alternatives: tuple = ()


def in_reach(center, xyz):
    horizontal = dist(center[:2], xyz[:2])
    return (80 <= horizontal and dist(center, xyz) <= MAX_RANGE_CM
            and abs(xyz[2]-center[2]-45) <= 2*horizontal)


def _layers(nav, hits, resolve_layers):
    if not hits:
        return
    if all(abs(h["feet_cm"][2]-hits[0]["feet_cm"][2]) <= 5 for h in hits):
        yield hits[0]
    elif resolve_layers:
        # The same XY can contain a roof and a street. Only consider a layer
        # that can be uniquely located at its *own* foot height.
        for hit in hits:
            actual = nav.locate(hit["feet_cm"])
            if actual.get("status") == "ok" and actual["surface"] == hit["surface"]:
                yield hit


def positions(nav, point, origin, *, remote, resolve_layers=False, height=192., refine=False, check=None):
    # Contact materials can be on props above the walking mesh. Sand typically
    # sits on top of a chimney, so look for an offset, not a floor below it.
    x, y, z = point.xyz
    if point.item == SNAIL and remote:
        return
    if remote:
        radii, depth, above, count = (520, 350, 700, 810, 230, 950, 1100), MAX_RANGE_CM+height/2, 380, 16
        if refine:
            radii, count = range(120, 1141, 60), 72
    else:
        radii = (0, 85, 115, 155, 210) if point.item == CORE else (85, 0, 115, 155, 210)
        depth, above, count = (310 if point.item == CORE else 220), 45, 12
    step = tau/count
    start = round(atan2(origin[1]-y, origin[0]-x)/step)
    high = []
    for radius in radii:
        for i in range(count if radius else 1):
            if check and i % 12 == 0:
                check()
            angle = (start + (i+1)//2 * (-1 if i % 2 else 1))*step
            xy = (x+round(radius*cos(angle)), y+round(radius*sin(angle)))
            col = nav.surfaces([*xy, z], snap_z_cm=depth)
            if col.get("status") != "ok":
                continue
            hits = [c for c in col["candidates"] if -depth <= c["offset_cm"][2] <= above]
            for hit in _layers(nav, hits, resolve_layers):
                pos = tuple(hit["feet_cm"])
                if dist(pos[:2], xy) > 1:
                    continue
                stance = Approach(pos, hit["region"], remote)
                if remote:
                    center = (*pos[:2], pos[2]+height/2)
                    if not in_reach(center, point.xyz) or dist(center, point.xyz) > MAX_RANGE_CM-25:
                        continue
                    if z-center[2] > 350:
                        high.append((atan2(z-center[2], radius), stance))
                        continue
                yield stance
    for _, stance in sorted(high, key=lambda pair: pair[0]):
        yield stance


def _hook_index(nav):
    # Optional local index. Never activate hooks from nearest coordinates.
    bundled = nav._data / "hook-map.json"
    if bundled.is_file():
        index = HookMap(bundled)
        if not all(index.meta[k] == nav.info[k] for k in ("map_id", "map_version", "mesh_revision")):
            raise TargetRuntimeError("material_hook_map", "钩索索引与步行地图版本不一致。")
        return index
    return None


def contact_approaches(nav, point, start, check, *, height, avoid=None, blocked=None):
    """Walk near the object, including when the character is already in grab range."""
    x, y, z = point.xyz
    desired = (x, y, z-height/2)
    check()
    column = nav.surfaces(desired, snap_xy_cm=CONTACT_SEARCH_CM, snap_z_cm=CONTACT_SEARCH_CM)
    # Projection onto every nearby polygon recovers narrow edges that a
    # regular ring may miss. Interior points give the walker room to brake.
    goals = [Approach(tuple(hit["feet_cm"]), hit["region"], False)
             for hit in column.get("candidates", ()) if column.get("status") == "ok"]
    goals.extend(positions(nav, point, start, remote=False, resolve_layers=True, height=height))
    if blocked and not high_target(point, blocked.feet[2] + 25, height):
        goals.extend(Approach(pos, region, False) for pos, region in blocked.nearby(nav, height, check))
    ranked = []
    seen = set()
    for goal in goals:
        check()
        pos = goal.feet
        gap = dist(pos, desired)
        if (gap > CONTACT_SEARCH_CM or pos in seen or high_target(point, pos[2], height)
                or (avoid is not None and dist(pos, avoid) < 45)
                or (blocked and blocked.margin(pos, height) <= 0)):
            continue
        seen.add(pos)
        hit = nav.locate(pos)
        if hit.get("status") != "ok" or hit.get("region") != goal.region:
            continue
        # A point just inside the mesh is preferable to the exact rim when
        # it still puts the character within about a metre of the pickup.
        edge = any(nav.locate((pos[0]+dx, pos[1]+dy, pos[2])).get("region") != goal.region
                   for dx, dy in ((35, 0), (-35, 0), (0, 35), (0, -35)))
        cost = gap + (30 if edge and gap < 100 else 0)
        if blocked:
            cost += max(0, 30-blocked.margin(pos, height))
        ranked.append(((cost, dist(start, pos)), goal))
    if not ranked:
        return [], "no_contact_stance"
    return [g for _, g in sorted(ranked, key=lambda row: row[0])], None


def visible_approaches(nav, point, start, grade_at, check, *, height, avoid=None, refine=False, blocked=None,
                       defer_refinement=False):
    """Check both sides of each obstacle before deduplicating any walk regions."""
    choices = []
    seen = set()
    if (avoid is None and (not blocked or blocked.margin(start, height) > 0)
            and high_target(point, start[2], height)
            and in_reach((*start[:2], start[2]+height/2), point.xyz)):
        grade = grade_at(start)
        if grade:
            current = nav.locate(start)
            if current.get("status") == "ok":
                # The centre and shoulder both have a view. Extra clearance is useful
                # for an estimated stop, but there is no braking drift at rest.
                if not blocked:
                    return [Approach(tuple(start), current["region"], True)], None
                # After a blocked approach prefer a view with extra clearance.
                choices.append(((0, -grade, 0), Approach(tuple(start), current["region"], True)))
                seen.add(tuple(start))
    fan = positions(nav, point, start, remote=True, resolve_layers=True, height=height, refine=refine, check=check)
    if blocked and not refine:
        sides = (Approach(pos, region, True) for pos, region in blocked.nearby(nav, height, check))
        fan = chain(sides, fan)
    for goal in fan:
        check()
        feet = goal.feet
        if feet in seen or (avoid is not None and dist(feet, avoid) < 150):
            continue
        if not high_target(point, feet[2], height):
            continue
        seen.add(feet)
        if dist(start, feet) <= 35:
            continue
        if blocked:
            center = (*feet[:2], feet[2]+height/2)
            if (blocked.margin(feet, height) <= 0 or not in_reach(center, point.xyz)
                    or dist(center, point.xyz) > MAX_RANGE_CM-25):
                continue
        grade = grade_at(feet)
        if not grade:
            continue
        radius = dist(feet[:2], point.xyz[:2])
        score = dist(start, feet) + abs(radius-450)*.6 + max(0, 300-radius)*2
        # A narrow window beside a box can close again within braking
        # tolerance. Prefer a placement with a usable view across that window.
        fragile = blocked is not None and (blocked.margin(feet, height) < 25 or any(
            not grade_at((feet[0]+dx, feet[1]+dy, feet[2]))
            for dx, dy in ((25, 0), (-25, 0), (0, 25), (0, -25))))
        choices.append(((int(fragile), -grade, score), goal))
    if not choices:
        # Only a high object with sampled but obstructed sight lines needs
        # the tighter fan. Do not spend a second pass on low pickups.
        if seen and not refine:
            # Reserve the dense 72 x 18 fan for a second pass when another
            # sand point may already have an unobstructed coarse approach.
            if defer_refinement:
                return [], "prediction_deferred"
            return visible_approaches(nav, point, start, grade_at, check,
                                      height=height, avoid=avoid, refine=True, blocked=blocked)
        return [], "no_visible_stance" if seen else "no_surface"
    return [goal for _, goal in sorted(choices, key=lambda row: row[0])], None


def with_alternatives(trip, candidates, *, before_travel=False):
    """Keep distinct sight-checked walking goals in the same local region."""
    if trip.links and not before_travel:
        return trip
    goals = [trip.goal.feet]
    for option in candidates:
        if (option.region == trip.goal.region and option.remote == trip.goal.remote
                and all(dist(option.feet, pos) >= 100 for pos in goals)):
            goals.append(option.feet)
            if len(goals) == 4:
                break
    return replace(trip, alternatives=tuple(goals[1:]))


def _options(devices):
    return dict(grounded=True, route_style="short", capabilities=list(devices),
                max_transfers=TRANSFER_LIMIT, **{MODES[k]: "estimated" for k in devices})


class Access:
    """Reject impossible component pairs only. A positive match still needs a directed preview."""
    def __init__(self, nav, devices):
        self.components = {}
        self.edges = defaultdict(list)
        self.cache = {}
        self.devices = devices
        self.observed = set()
        links = []
        for kind in devices:
            catalog = getattr(nav, MODES[kind])()
            if catalog["status"] != "ok":
                return
            links.extend(catalog["links"])
            self.observed.update(link["link_id"] for link in catalog["links"]
                                 if link.get("evidence") == "pc_observed")
        refs = {link[end] for link in links for end in ("from_surface", "to_surface")}
        self.components, surfaces = components(nav.info, refs)
        for link in links:
            source, target = surfaces[link["from_surface"]], surfaces[link["to_surface"]]
            self.edges[source].append((target, link["kind"], link["link_id"]))

    def reachable(self, component, devices, disabled=()):
        key = component, devices, disabled
        if key not in self.cache:
            found = frontier = {component}
            for _ in range(TRANSFER_LIMIT):
                frontier = {v for u in frontier for v, kind, link in self.edges.get(u, ())
                            if kind in devices and link not in disabled} - found
                if not frontier:
                    break
                found = found | frontier
            self.cache[key] = found
        return self.cache[key]

    def permits(self, source, target, devices, disabled):
        a, b = self.components.get(source), self.components.get(target)
        return a is None or b is None or b in self.reachable(a, devices, disabled)

    def modes(self, source, target):
        a, b = self.components.get(source), self.components.get(target)
        if a is None or b is None:
            return self.devices
        if a == b:
            return ()
        rapid = ("SMRapidAscent", "SMRapidDescent")
        if b in self.reachable(a, rapid):
            return rapid
        return self.devices if b in self.reachable(a, self.devices) else None


def choose(nav, candidates, start, pins, access, check, *, avoid=None, previews=None, failed_walks=(),
           pin_regions=None):
    """Compare physical approach regions first. Preview never moves the player."""
    travel = FastTravelOptions()
    anchors = [(None, start, 0.)] + [
        (key, pos, travel.seconds + travel.min_saving) for key, pos in pins.items()
        if dist(start, pos) > 150
    ]
    # Free pin coordinates are fixed for the current map. The actor's actual
    # feet must still be located afresh on each decision.
    regions = {} if pin_regions is None else pin_regions
    sources = {None: nav.locate(start).get("region")}
    for pin, pos, _ in anchors[1:]:
        if pin not in regions:
            check()
            regions[pin] = nav.locate(pos).get("region")
        sources[pin] = regions[pin]
    cache = {} if previews is None else previews

    def preview(pin, origin, goal, devices):
        # A failed connection between two devices can have a different entry
        # or exit. Try excluding each side separately on this preview only.
        pending, visited = [()], set()
        while pending:
            disabled = pending.pop()
            if disabled in visited:
                continue
            visited.add(disabled)
            if disabled and not access.permits(sources[pin], goal.region, devices, disabled):
                continue
            key = (tuple(origin), tuple(goal.feet), tuple(devices), disabled)
            if key not in cache:
                check()
                options = _options(devices)
                if disabled:
                    options["disabled"] = list(disabled)
                cache[key] = nav.preview(origin, goal.feet, **options)
            result = cache[key]
            if result.get("status") != "ok":
                if not disabled:
                    return result
                continue
            links = result["links"]
            bad = next(((a, b) for a, b in zip(links, (*links[1:], None))
                        if (a, b, None if b else tuple(goal.feet)) in failed_walks), None)
            if not bad:
                return result
            for link in bad:
                if link and link not in disabled:
                    pending.append(tuple(sorted((*disabled, link))))
        return {"status": "temporarily_blocked"}

    seen = set()
    tried = False
    for goal in candidates:
        check()
        if goal.region in seen or (avoid is not None and dist(avoid, goal.feet) < 150):
            continue
        seen.add(goal.region)
        tried = True
        best = None
        usable = [(pin, origin, overhead, modes) for pin, origin, overhead in anchors
                  if (modes := access.modes(sources[pin], goal.region)) is not None]
        bounds = {}
        if (len(usable) > 3 and any(modes for _, _, _, modes in usable)
                and hasattr(nav, "arrival_bounds")):
            # Include lifts and hooks in the optimistic bound. Straight-line
            # walking estimates alone could wrongly discard a useful shortcut.
            origins = [origin for _, origin, _, _ in usable]
            info = nav.arrival_bounds(origins, goal.feet, **_options(access.devices))
            values = info.get("seconds", ())
            if (info.get("status") == "ok" and len(values) == len(usable)
                    and all(type(t) in (int, float) and isfinite(t) and t >= 0 for t in values)):
                bounds = {a[0]: max(0, t - TRANSFER_LIMIT - .1) for a, t in zip(usable, values)}
        for pin, origin, overhead, devices in sorted(usable, key=lambda a: dist(a[1], goal.feet)/700 + a[2]):
            check()
            if best and overhead + (bounds.get(pin, 0) if devices else dist(origin, goal.feet)/710) >= best.seconds:
                continue
            if pin is None and dist(origin, goal.feet) <= 20:
                return Trip(goal, None, (), 0.), None
            r = preview(pin, origin, goal, devices)
            # A broken final corridor rejects this placement, not the
            # entire region. Try the next placement even on the same floor.
            if r.get("reason") == "incomplete_corridor" or r.get("endpoint") == "goal":
                seen.discard(goal.region)
            if (r.get("status") != "ok" and devices != access.devices
                    and access.edges.get(access.components.get(sources[pin]))):
                # Weak components may contain a one-way walk. A shortcut can still connect them.
                devices = access.devices
                r = preview(pin, origin, goal, devices)
            cost = r.get("estimated_seconds")
            if (r.get("status") != "ok" or r.get("preview") is not True
                    or type(cost) not in (int, float) or not isfinite(cost) or cost < 0):
                continue
            links = tuple(r["links"])
            if len(links) > TRANSFER_LIMIT or any(k.partition("|")[0] not in devices for k in links):
                continue
            if not best or cost+overhead < best.seconds:
                best = Trip(goal, pin, links, cost+overhead)
            if pin is None and cost <= travel.seconds:
                break
        if best:
            return best, None
    return None, "navigation_no_route" if tried else "no_surface"


class MaterialNavigator:
    on_prediction = None
    can_finish = None

    def __init__(self, session, nav, guard):
        self.session, self.nav, self.guard = session, nav, guard
        self.hooks = _hook_index(nav)
        self.devices = tuple(MODES) if self.hooks else ("SMRapidAscent", "SMRapidDescent")
        self.access = Access(nav, self.devices)
        self.pins = None
        self.previous = {}
        self.rejected = {}
        self.deferred_sand = set()
        self.pin_regions = {}
        self.contact_attempted = set()
        self.height = None

    @cached_property
    def scene(self):
        return Scene.open(self.nav, self.guard.check_manual_keys)

    @cached_property
    def sand_sites(self):
        return self._sites(other=False)

    @cached_property
    def other_sites(self):
        return self._sites(other=True)

    def _sites(self, *, other):
        info = getattr(getattr(self,"nav",None), "info", None)
        if not isinstance(info, dict) or "mesh_revision" not in info:
            return {}
        try:
            return read_table(info,other=other)
        except ValueError:
            # Older or isolated maps can still use their own dynamic geometry.
            timing.mark("site_table_unavailable", other=other)
            return {}

    def site_for(self, point):
        height = getattr(self, "height", None)
        if (type(height) not in (float,int) or not isfinite(height) or abs(height-HEIGHT_CM) > .5
                or not hasattr(point, "item")):
            return None
        site = (self.sand_sites if point.item == SAND else self.other_sites).get(point.id)
        return site if site and site.item == point.item and site.xyz == tuple(point.xyz) else None

    def stand(self):
        with self.session.ground_samples() as (sampler, epoch):
            return self._stationary(sampler, epoch)

    def _stationary(self, sampler, epoch):
        stable = 0
        for state in sampler.stream(hz=20, duration_ms=2500):
            self.guard.check_manual_keys()
            check_navigation_combat(state, "materials")
            if state["sample"].get("generation") != epoch:
                raise TargetRuntimeError("material_session", "采集期间公开宿主场景已改变。")
            stable = stable+1 if controlled(state) and state["world"].get("in_combat") is False else 0
            if stable >= 3:
                pos = feet(state)
                # The live pawn location is the centre of the scaled capsule.
                # Take both coordinates from the same stationary frame.
                center = state["pose"].get("character_xyz_cm")
                if not center or len(center) != 3 or not isfinite(center[2]) or center[2] <= pos[2]:
                    raise TargetRuntimeError("material_height", "未能测量角色碰撞体高度。")
                self.height = 2*(center[2]-pos[2])
                return pos
        raise TargetRuntimeError("material_control", "无法确认角色在主世界停稳。")

    def visible(self, point, feet, *, prefer_open=False):
        if not high_target(point, feet[2], self.height):
            return False
        grade = self.scene.target(point).grade(feet, self.height)
        return grade == 3 if prefer_open else grade > 0

    def candidates(self, point, start, *, remote=False, defer_refinement=False):
        if self.height is None:
            raise TargetRuntimeError("material_height", "选点前需要确认角色高度。")
        avoid = self.previous.get(point.id)
        blocked = avoid if isinstance(avoid, BlockedStance) else None
        if blocked:
            avoid = None
        site = self.site_for(point)
        if site is not None:
            # Preserve the baked preference and use alternatives only after
            # a rejected position or evidence of a live obstacle.
            choices = []
            for stand in site.stands:
                if stand.remote != remote or remote and point.id in self.contact_attempted:
                    continue
                if blocked and blocked.margin(stand.feet, self.height) <= 0:
                    continue
                if avoid is not None and dist(stand.feet, avoid) <= max(45,stand.radius_cm):
                    continue
                choices.append(Approach(stand.feet, stand.region, remote, site))
            if choices:
                return choices, None
            return [], "no_visible_stance" if remote else "no_contact_stance"
        if not remote:
            return contact_approaches(self.nav, point, start, self.guard.check_manual_keys,
                                      height=self.height, avoid=avoid, blocked=blocked)
        if point.item == SNAIL or point.id in self.contact_attempted:
            return [], "no_contact_stance"
        return visible_approaches(self.nav, point, start, lambda p: self.scene.target(point).grade(p, self.height),
                                  self.guard.check_manual_keys, height=self.height, avoid=avoid, blocked=blocked,
                                  defer_refinement=defer_refinement)

    def _anchors(self):
        if self.pins is None:
            timing.mark("pins_start")
            snapshot = self.session.fast_travel_points(self.nav)
            if (not snapshot["ready"] or snapshot["map_id"] != "SP_OW_Main"
                    or snapshot["generation"] != self.guard.service["generation"]):
                raise TargetRuntimeError("material_pins", "未确认当前主世界传送点。")
            self.pins = {p["id"]: p["feet_cm"] for p in snapshot["points"]
                         if p["unlocked"] is True and p["surface"] is not None}
            timing.mark("pins_ready", pins=len(self.pins))
        return self.pins

    def plan(self, point, start):
        self.guard.check_manual_keys()
        predictions = 0
        sand = getattr(point, "item", None) == SAND
        first_pass = sand and point.id not in self.deferred_sand and point.id not in self.previous
        site = self.site_for(point)
        if site is not None:
            timing.mark("site_table_hit", item=point.item, areas=len(site.stands), aim=site.aim)
            # Inside an approved high pickup area there is nothing to route.
            # Never repeat an unsuccessful grab at the same position.
            area = site.area(start)
            if (area and point.id not in self.previous and point.id not in self.contact_attempted
                    and high_target(point, start[2], self.height)
                    and in_reach((*start[:2],start[2]+self.height/2), point.xyz)):
                self.previous[point.id] = tuple(start)
                return Trip(Approach(tuple(start), area.region, True, site), None, (), 0.), None

        def checking():
            nonlocal predictions
            if first_pass and predictions >= FIRST_SAND_PREDICTIONS:
                raise _DeferSand
            predictions += 1
            timing.mark("prediction_start", prediction=predictions)
            if predictions > 1 and self.on_prediction is not None:
                self.on_prediction(point, predictions)

        # A reachable walk-up wins even if the current street has a good
        # view of the object on the next floor. Never mix the two modes.
        reason = "no_contact_stance"
        failed_walks, previews = set(), {}
        for remote in (False, True):
            timing.mark("candidates_start", remote=remote)
            candidates, why = self.candidates(point, start, remote=remote, defer_refinement=first_pass)
            timing.mark("candidates_end", remote=remote, count=len(candidates), reason=why)
            if not candidates:
                if why == "prediction_deferred":
                    self.deferred_sand.add(point.id)
                    return None, why
                if why == "no_visible_stance" and reason != "navigation_no_route":
                    reason = why
                continue
            # A sight-validated stance at the current feet needs neither a
            # teleport catalog read nor corridor estimates for distant pins.
            if remote and candidates[0].remote and candidates[0].feet == tuple(start):
                self.previous[point.id] = candidates[0].feet
                return Trip(candidates[0], None, (), 0.), None
            # A cheap corridor preview is sufficient for ordering pins. Before
            # committing a teleport, require the actual fixed-walker prediction.
            pins = dict(self._anchors())
            while True:
                timing.mark("preview_start", pins=len(pins))
                trip, reason = choose(self.nav, candidates, start, pins, self.access, self.guard.check,
                                      previews=previews, failed_walks=failed_walks,
                                      pin_regions=getattr(self, "pin_regions", None))
                timing.mark("preview_end", pin=trip.pin if trip else None, reason=reason)
                if not trip:
                    break
                trip = with_alternatives(trip, candidates, before_travel=trip.pin is not None)
                if trip.pin is not None:
                    pin, rejected = trip.pin, len(failed_walks)
                    try:
                        trip = preflight(self.nav, trip, pins[pin], self.access.observed, self.guard.check_manual_keys,
                                         failed_walks=failed_walks, rejected=self.rejected, on_prediction=checking)
                    except _DeferSand:
                        self.deferred_sand.add(point.id)
                        return None, "prediction_deferred"
                    if trip is None:
                        # Only a newly identified downstream failure can yield
                        # a different ordered route from this very same pin.
                        if len(failed_walks) == rejected:
                            pins.pop(pin)
                        reason = "navigation_no_route"
                        continue
                if not trip.goal.remote:
                    self.contact_attempted.add(point.id)
                self.previous[point.id] = trip.goal.feet
                return trip, None
        return None, reason

    def _walk(self, goal, links=(), *, on_event=None):
        devices = tuple(dict.fromkeys(k.partition("|")[0] for k in links))
        # Evidence is directional and belongs to this bundle, never to the
        # entire hook type or a transient in-game prompt number.
        mode = "observed" if all(link in self.access.observed for link in links) else "estimated"
        self.guard.check_manual_keys()
        result = self.session.navigate(
            self.nav, goal, devices=devices, hook_map=self.hooks if links else None,
            via_devices=links or None, mode=mode, max_transfers=len(links),
            local_avoidance=True, fast_travel=False, auto_combat=True,
            timeout_ms=300000, record=False, on_event=on_event)
        _require_stop(result)

    def travel(self, trip, start, *, on_event=None):
        self.guard.check_manual_keys()
        if trip.pin is not None:
            self.session.fast_travel(self.nav, trip.pin)
            start = self.stand()
            timing.mark("landing_stable", feet=start)
        if not trip.links and self.can_finish and self.can_finish(start):
            timing.mark("already_in_reach", feet=start)
            return
        # Submit one ordered trip from the actual landing. DeviceTravel owns
        # approach, prompt validation, contact recovery and post-flight replans.
        if trip.links or not trip.alternatives:
            if trip.links or dist(start, trip.goal.feet) > 20:
                self._walk(trip.goal.feet, trip.links, on_event=on_event)
            return

        # Only retry a rejected *initial* plan. Never replay an interrupted
        # walk, a device input, or a teleport to try an alternate stance.
        for index, goal in enumerate((trip.goal.feet, *trip.alternatives)):
            if dist(start, goal) <= 20:
                return
            rejected_before_motion = None

            def observe(event):
                nonlocal rejected_before_motion
                if rejected_before_motion is None and event["stage"] == "plan":
                    route = event["route"]
                    rejected_before_motion = (route.get("status") == "coverage_unknown"
                                              and route.get("reason") == "no_feasible_prediction")
                if on_event:
                    on_event(event)

            try:
                self._walk(goal, on_event=observe)
                return
            except TargetRuntimeError as exc:
                if (exc.code != "navigation_no_route" or not rejected_before_motion
                        or exc.detail.get("submitted_link_ids") or index == len(trip.alternatives)):
                    raise
                self.guard.check_manual_keys()
