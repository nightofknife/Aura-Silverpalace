"""Bounded read-only traffic sampling alongside an owned PC walk."""
from __future__ import annotations

from functools import partial
from math import dist
from queue import Empty, SimpleQueue
from threading import Event, Thread
from time import monotonic

from ....aura_base.src.platform.contracts import TargetRuntimeError
from .drive_schedule import ObservationSlots
from .environment_reader import EnvironmentReader, NearbyQuery
from .local_bypass import BypassSearch
from .local_obstacles import NearbyObstacles, approach_obstacles, contact_detail
from .local_path import Choice, LocalPlanner
from .traffic_forecast import TRACKING_MARGIN_CM, bodies
from .traffic_prediction import TrafficPredictor


# A single world query supplies current collisions and same-tick lane choices.
# The vertical pad only widens discovery. Forecasting uses the real capsule.
_TRAFFIC_TTL = .32
TRAFFIC_QUERY = NearbyQuery(half_width_cm=6000, vehicles_only=True, height_pad_cm=1000,
                            include_intents=True)
WALK_QUERY = NearbyQuery(6000, height_pad_cm=1000, include_intents=True, obstacle_width_cm=2500)
_COMPACT_QUERY = NearbyQuery(6000, height_pad_cm=1000, include_intents=True, obstacle_width_cm=1450)


class LocalTraffic:
    """The worker reads and scores. Only the 20 Hz drive owner can act on a snapshot."""

    def __init__(self, trip, path, *, reader=None, clock=monotonic, blocked_at=None, action=None, local_token=None):
        self.trip, self.clock = trip, clock
        self.validate = None
        self.action, self.path = action, path
        self.planner = LocalPlanner(path, actor=getattr(trip, "actor", None),
                                    character=getattr(trip.nav, "character", "Munin"),
                                    surfaces=getattr(trip.nav, "surfaces", None), blocked_at=blocked_at)
        self.predictor = TrafficPredictor()
        self.search = BypassSearch()
        self._events = SimpleQueue()
        self._bypass = None
        self._applied = self._token = local_token
        self._blocked_end = None
        self.intent_frames = {}
        self._pose = None
        # The mixed packet prioritizes vehicles, retaining the complete 60 m
        # search, while keeping local components on the same physics tick.
        session = getattr(trip, "session", None)
        public = getattr(session, "public_host_pid", None) if reader is None else None
        self._public = type(public) is int and public > 0
        if self._public:
            from .public_traffic import PublicTrafficPredictor, PublicTrafficReader
            reader = PublicTrafficReader(session.target.binding.pid, public, trip.generation,
                                         getattr(session, "traffic_output_dir", None))
            self.predictor = PublicTrafficPredictor()
        self._host = getattr(session, "__dict__", {}).get("_desktop_host") if reader is None else None
        self._pid = trip.session.target.binding.pid if reader is None and self._host is None else None
        self.reader = EnvironmentReader(self._pid, query=WALK_QUERY) if self._pid is not None else reader
        self.nearby = NearbyObstacles()
        self._narrow_until = None
        self._done = Event()
        self.slots = ObservationSlots()
        self._worker = Thread(target=self._run, name="SilverLocalTraffic", daemon=False)
        self._latest = self._failure = self._change = None
        self._control_sample = (None, None, local_token)
        self._waiting = self._stale = None
        self._resting = self._contact = None
        self._rejection = None
        self.frames = self.detours = self.yields = self.rejected = 0
        self.min_conflict_cm = None
        self.minimum_gap = {}
        self.visible = {}

    def __enter__(self):
        if self._public:
            self.reader.__enter__()
        try:
            if self._public and self.reader.host.info.get("schema_version") == "2026-12-29.33":
                from .public_ground_frames import GroundFrames
                self.slots = ObservationSlots(frames=GroundFrames(self.reader.host))
            self._worker.start()
        except BaseException:
            if self._public:
                self.reader.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *args):
        self._done.set()
        self.slots.close()
        self._worker.join()
        self.search.close()
        if self._public:
            self.reader.__exit__(*args)

    def _run(self):
        try:
            frames = self.slots.frames
            while not self._done.is_set():
                begin = monotonic()
                now = self.clock()
                if self._narrow_until is not None and now >= self._narrow_until:
                    self.reader = EnvironmentReader(self._pid, query=WALK_QUERY)
                    self._narrow_until = None
                if frames is not None:
                    packet = frames.take()
                    if packet is None:
                        break
                    now = packet[0]
                    scene = self.reader.received(*packet)
                else:
                    scene = self._host.environment() if self._host is not None else self.reader.read()
                if self._done.is_set():
                    break
                before = self.frames
                self._update(scene, now)
                if self._public:
                    choice = self._latest[-1] if self.frames != before else None
                    self.reader.observe_plan(choice, reason=self._rejection, elapsed_ms=1000*(self.clock()-now),
                                             predictions=self.predictor.last)
                if self._done.is_set() or (frames is None and not self.slots.wait(begin)):
                    break
        except Exception as exc:
            self._failure = getattr(exc, "code", type(exc).__name__)

    def _update(self, scene, started):
        valid = scene["quality"] in ("ready", "partial")
        if (not valid or set(scene["issues"])-{"bounds_only", "tram_parts_only"}
                or not scene["player"].get("feet_cm")):
            # No clear path can be inferred from an incomplete packet.
            # Narrow only the object box, and retry on the next observer tick.
            if self._pid is not None and "truncated" in scene["issues"] and self._narrow_until is None:
                self.reader = EnvironmentReader(self._pid, query=_COMPACT_QUERY)
                self._narrow_until = started+3.
            self.rejected += 1
            self._rejection = tuple(scene.get("issues") or (scene.get("quality"),))
            return
        if scene["sample"]["generation"] != self.trip.generation or scene["map_id"] != self.trip.nav.info["map_id"]:
            self._failure = "navigation_state_lost"
            self._done.set()
            return
        feet = scene["player"]["feet_cm"]
        # The route follower is paused while yielding. A vehicle can push the
        # player away from its last projection even with zero input. Compare
        # observations to the live control sample, keeping route progress intact.
        reference, origin, applied = self._control_sample
        if reference is not None and dist(reference, feet) > 310:
            self.rejected += 1
            self._rejection = ("position_mismatch",)
            return
        obstacles = self.nearby.sample(scene)
        if obstacles and self.action:
            obstacles = approach_obstacles(obstacles, scene, self.action, self.path.points_cm[-1])
        vehicles = self.predictor.update(scene, bodies(scene))
        blockers = [*vehicles, *obstacles] if obstacles else vehicles
        availability = scene.get("intent_status", "legacy")
        self.intent_frames[availability] = self.intent_frames.get(availability, 0)+1
        decision = self._choose(scene, blockers, started, applied, origin)
        for vehicle in vehicles:
            kind = vehicle.kind
            self.visible[kind] = self.visible.get(kind, 0)+1
            gap = vehicle.current_gap(scene["player"])
            if gap is not None:
                self.minimum_gap[kind] = min(self.minimum_gap.get(kind, float("inf")), round(gap, 2))
                if gap < 25:
                    self._contact = started, kind, round(gap, 2)
        contact = None
        if decision.mode == "yield" and getattr(decision, "component_id", None):
            contact = contact_detail(obstacles, scene, decision.component_id, self.path)
        self._rejection = None
        self.frames += 1
        self._latest = (started, tuple(feet), scene["game_s"], self._bypass, self._blocked_end, contact, decision)

    def _choose(self, scene, blockers, started, applied, origin):
        # Never queue traffic queries behind a graph search on the same
        # navigation worker. Observe at full cadence while holding neutral.
        player = scene["player"]
        if self.search.job is not None:
            if not self.search.job.done():
                return Choice("yield", reason="searching")
            bypass = self.search.take(started, blockers)
            self._events.put(self.search.last_result)
            if bypass is not None:
                if dist(bypass.path.points_cm[0][:2], player["feet_cm"][:2]) > 10:
                    self._failure = "bypass_origin_changed"
                    return Choice("yield", reason="origin_changed")
                self._bypass, self._token, self.path = bypass, bypass.token, bypass.path
                planner = self.planner
                self.planner = LocalPlanner(self.path, actor=planner.actor, character=planner.character,
                                            surfaces=planner.surfaces)
                self.planner._version = planner._version+1
                self.planner._yielding_road = planner._yielding_road
            elif (self.search.last_result.get("reason") == "no_clear_join"
                  and self.planner.line.total-self.planner.line.station <= 600.):
                self._blocked_end = self.search.last_result
        validate = self.validate or self.trip.nav.local_walk
        if self._token is not None:
            validate = partial(validate, local_token=self._token)
        decision = self.planner.plan(scene, validate, elapsed=self.clock()-started,
                                     origin=origin if applied == self._token else None,
                                     vehicles=blockers, pose=self._pose,
                                     rank_roads=self.validate is None and bool(
                                         (self.trip.nav.info.get("road_network") or {}).get("available")))
        if decision.window is not None:
            decision = self.planner.verified(decision, player, validate, blockers, elapsed=self.clock()-started)
        if (decision.mode != "yield" or (self._blocked_end and (not self.search.current(blockers)
                or self.search.source is not None and decision.track != self.search.source.track))):
            self._blocked_end = None
        if self.validate is None:
            self.search.consider(self.trip.nav, self.path, self.planner.line, player, blockers, decision, started,
                                 stopped=self._pose is not None and self._waiting is not None, token=self._token)
        return decision

    def _check_displacement(self, state, now):
        """A car can carry a stopped pawn even when its locomotion speed is zero."""
        contact = self._contact
        cmd = state.get("command") or {}
        velocity = state.get("velocity") or {}
        if (self._waiting is None or not contact or now-contact[0] > .65
                or cmd.get("direction_active") is not False or velocity.get("xy_cm_s", 1e6) > 6):
            self._resting = None
            return
        position = state["pose"]["feet_xyz_cm"]
        if self._resting is None:
            self._resting = tuple(position)
            return
        moved = dist(position[:2], self._resting[:2])
        if moved > 65:
            raise TargetRuntimeError("navigation_traffic_displaced", "Vehicle moved a yielding player.",
                                     dict(feet_cm=position, displacement_cm=round(moved, 2),
                                          vehicle=contact[1], gap_cm=contact[2]))

    def control(self, follower, state):
        """Return False for a bounded yield. This path performs no reads or planning calls."""
        now = self.clock()
        feet = state["pose"]["feet_xyz_cm"]
        pose = state["pose"]
        gait = (state.get("support") or {}).get("gait")
        if gait in ("run", "walk") and state.get("stationary"):
            self._pose = (pose["yaw"], pose["pitch"], pose["character_yaw"], 0., 0., gait.title())
        else:
            self._pose = None
        origin = (follower.line.station, follower.line.previous) if follower.line else None
        self._control_sample = (tuple(feet), origin, self._applied)
        while True:
            try:
                event = self._events.get_nowait()
            except Empty:
                break
            self.trip.emit("local_search", feet_cm=feet, **event)
        if self._failure:
            raise TargetRuntimeError("navigation_traffic_unavailable", "Traffic observer stopped.",
                                     {"reason": self._failure})
        self._check_displacement(state, now)
        snapshot = self._latest
        contact = None
        bypass = blocked_end = None
        if (not snapshot or now-snapshot[0] > _TRAFFIC_TTL or dist(snapshot[1], feet) > 310
                or abs(state["sample"]["game_time_s"]-snapshot[2]) > .38):
            if self._stale is None:
                self._stale = now
            if now-self._stale > 1.5:
                raise TargetRuntimeError("navigation_traffic_unavailable", "No current traffic frame.",
                                         dict(reason="expired_observation", rejected=self.rejected,
                                              issues=list(self._rejection or ()), feet_cm=feet,
                                              frame_count=self.frames,
                                              offset_cm=round(dist(snapshot[1], feet), 1) if snapshot else None,
                                              clock_delta_ms=round(1000*(state["sample"]["game_time_s"]-snapshot[2]))
                                              if snapshot else None,
                                              age_ms=round((now-snapshot[0])*1000) if snapshot else None))
            decision = Choice("yield", reason="awaiting_observation")
        else:
            self._stale = None
            bypass, blocked_end, contact, decision = snapshot[3:]
        mode, curve = decision.mode, decision.curve
        new = (mode, id(curve), decision.reason if mode == "yield" else None)
        if new != self._change:
            previous, self._change = self._change, new
            self.detours += mode == "detour"
            self.yields += mode == "yield"
            if decision.conflict_cm is not None:
                self.min_conflict_cm = (decision.conflict_cm if self.min_conflict_cm is None
                                        else min(self.min_conflict_cm, decision.conflict_cm))
            if previous or mode != "direct":
                self.trip.emit("local_route", mode=mode, reason=decision.reason,
                               vehicle=decision.kind if decision.kind in ("road", "tram") else None,
                               obstacle=decision.kind, component_id=getattr(decision, "component_id", None),
                               feet_cm=feet, conflict_cm=decision.conflict_cm, contact=contact,
                               local_version=decision.window.version if decision.window else None,
                               side_cm=curve.offset if curve else 0,
                               merge_cm=curve.merge if curve else None,
                               points_cm=curve.xyz[curve.stations <= curve.merge].tolist() if curve else [])
        if mode == "yield":
            if self._waiting is None:
                self._waiting = now
            if contact and contact["occupied_goal"] and not self.action:
                raise TargetRuntimeError("navigation_traffic_blocked", "The walking goal is inside a device.",
                                         dict(reason="occupied_goal", feet_cm=feet, contact=contact,
                                              obstacle=decision.kind, component_id=decision.component_id))
            if (blocked_end and not self.action and getattr(self.trip, "intermediate", False)
                    and state.get("stationary") and decision.reason == "no_clear_lane"):
                raise TargetRuntimeError("navigation_handoff_blocked", "The intermediate stop is occupied.",
                                         dict(reason="no_clear_join", feet_cm=feet, contact=contact))
            if (blocked_end and not self.action and state.get("stationary") and contact
                    and decision.reason == "no_clear_lane" and decision.kind == "object"
                    and contact.get("end_gap_cm") is not None
                    and contact["end_gap_cm"] + self.path.radius_cm < TRACKING_MARGIN_CM):
                # The signed gap is 1-Lipschitz in XY. Even the far edge
                # of the acceptance disk cannot provide the required gap.
                # This is a blocked approach, never a successful arrival.
                raise TargetRuntimeError("navigation_traffic_blocked", "No clear stop within the destination.",
                                         dict(reason="occupied_goal", feet_cm=feet, contact=contact,
                                              search=blocked_end, obstacle=decision.kind))
            if now-self._waiting > 10.:
                raise TargetRuntimeError("navigation_traffic_blocked", "No verified lane around nearby collisions.",
                                         {"vehicle": decision.kind if decision.kind in ("road", "tram") else None,
                                          "obstacle": decision.kind, "component_id": getattr(decision, "component_id", None),
                                          "feet_cm": feet, "conflict_cm": decision.conflict_cm,
                                          "reason": decision.reason, "contact": contact,
                                          "search": self.search.last_result})
            return False
        if bypass is not None and bypass.token != self._applied:
            follower.adopt_bypass(bypass.path, state)
            self._applied = bypass.token
            self._control_sample = (tuple(feet), None, self._applied)
            self.trip.emit("local_bypass", feet_cm=feet, local_token=self._applied,
                           route_revision=bypass.path.revision, destination_cm=bypass.path.points_cm[-1])
        self._waiting = self._resting = None
        follower.detour = curve
        follower.local_window = decision.window
        return True

    def report(self):
        shared = self.slots.frames
        return dict(observations=self.frames, rejected=self.rejected, detours=self.detours,
                    **({"combined_reads": shared.sent, "queue_replaced": shared.skipped} if shared else {}),
                    searches=self.search.count, bypasses=self.search.accepted,
                    **({"public": self.reader.report()} if self._public else {}),
                    yields=self.yields, min_conflict_cm=self.min_conflict_cm,
                    prediction=self.predictor.report(), intent_frames=self.intent_frames.copy(),
                    vehicle_samples=self.visible, min_vehicle_gap_cm=self.minimum_gap,
                    obstacles=self.nearby.report())

    @property
    def applied_token(self):
        return self._applied
