"""V9 material trips. AuraHost owns every ground leg, including device approaches."""
from __future__ import annotations

from contextlib import contextmanager, ExitStack, nullcontext
from math import dist
from time import monotonic

from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import material_timing as timing
from .arrival import Arrival
from .combat.live import _host_pid
from .device_navigation import _stand_back, at_trigger, controlled, descent_coordinates, feet, forecast, selection
from .device_travel import DeviceTravel
from .fixed_walker import FixedWalker
from .interaction_landing import _xyz
from .navigation_planner import FastestPlanner
from .public_navigation import PublicGroundSession
from .public_walk import public_drive


def _require_stop(result):
    if (not isinstance(result, dict) or result.get("ok") is not True
            or result.get("stationary") is not True or result.get("background") is not True
            or result.get("system_input") is not False or result.get("passed_through")):
        raise TargetRuntimeError("material_stop", "未确认后台导航已停稳。")


class MaterialMovement:
    """Pin one host per harvest. Only a confirmed teleport may start a new scene."""

    def __init__(self, session, guard, *, host_pid=None):
        self.session, self.guard = session, guard
        self.pid = _host_pid() if host_pid is None else host_pid
        self.epoch = None
        self.on_stop = None
        self.on_final_stop = None
        self.on_ground_arrival = None
        self.final_arrival = None
        self.recheck_stop = None
        self._workers = self._ordered = None
        if type(self.pid) is not int or self.pid <= 0 or self.pid == guard.pid:
            raise ValueError("无效的 AuraHost 进程号。")

    def _scene(self, generation):
        if type(generation) is not int or generation <= 0 or self.epoch not in (None, generation):
            raise TargetRuntimeError("material_session", "采集期间公开宿主场景已改变。")
        self.epoch = generation

    @contextmanager
    def ground_samples(self):
        self.guard.check_manual_keys()
        with public_drive(self.session, self.guard.stop, self.pid, 20) as owner:
            if owner.host.game_pid != self.guard.pid or owner.host.pid != self.pid:
                raise TargetRuntimeError("material_session", "采集期间游戏或宿主已改变。")
            self._scene(owner.host.epoch)
            yield PublicGroundSession(self.session, owner).motion_sampler(), self.epoch

    def fast_travel_points(self, nav):
        return self.session.fast_travel_points(nav)

    def fast_travel(self, nav, pin):
        self.guard.check_manual_keys()
        rec = timing.current()
        if rec is not None:
            rec.mark("teleport_request", pin=pin)
            result = self.session.fast_travel(nav, pin, on_event=lambda row: rec.mark(row["stage"], pin=pin))
        else:
            result = self.session.fast_travel(nav, pin)
        _require_stop(result)
        timing.mark("teleport_done", pin=pin)
        self.epoch = None
        return result

    @contextmanager
    def harvest(self):
        """Keep the isolated device planner warm only while this harvest is active."""
        with ExitStack() as workers:
            self._workers = workers
            try:
                yield
            finally:
                self._workers = self._ordered = None

    def _device_planner(self, nav):
        if self._ordered is not None:
            return nullcontext(self._ordered)
        timing.mark("device_map_start")
        planner = FastestPlanner(nav._data, node=getattr(nav, "node", "node"), actor=FixedWalker(),
                                 character=nav.character, rollout_workers=0)
        timing.mark("device_map_ready")
        if self._workers is None:
            return planner
        self._ordered = self._workers.enter_context(planner)
        return nullcontext(self._ordered)

    def ground(self, nav, goal, *, timeout_ms, on_event, final=True, on_device_stop=None, arrival=None):
        self.guard.check_manual_keys()
        if final and arrival is None:
            arrival = self.final_arrival
        options = {} if arrival is None else {"arrival": arrival}
        rec = timing.current()
        if rec:
            rec.mark("ground_start", final=final, goal=goal, mode=arrival.mode if arrival else "exact",
                     radius_cm=arrival.radius_cm if arrival else None,
                     center_cm=arrival.center_cm if arrival else None,
                     tolerance_z_cm=arrival.tolerance_z_cm if arrival else None)

        def observe(event):
            if rec:
                stage = event["stage"]
                if stage == "start":
                    rec.sample(event["state"])
                if stage != "walking":
                    extra = {k: event[k] for k in ("reason", "mode", "obstacle") if isinstance(event.get(k), str)}
                    if stage == "walk_interrupted":
                        extra["released"] = (event.get("detail") or {}).get("input_released") is True
                    rec.mark("ground_start_state" if stage == "start" else "ground_" + stage,
                             final=final, **extra)
            if event["stage"] == "start":
                self._scene(event["state"]["sample"]["generation"])
            elif event["stage"] == "walk_end" and (self.on_stop or on_device_stop):
                # The control writer has already released its lease. This is
                # the only point between driving and a possible correction
                # where the material service may synchronously check the bag.
                report = event["report"]
                if (report.get("stationary") is True and report.get("released") is True
                        and report.get("background") is True and report.get("system_input") is False
                        and not report.get("handoff")):
                    self.guard.check_manual_keys()
                    if self.on_stop:
                        self.on_stop()
                    if final and self.on_final_stop:
                        self.on_final_stop(report)
                    if not final and on_device_stop:
                        on_device_stop((report.get("after") or {}).get("feet_xyz_cm"))
            if on_event:
                on_event(event)

        def walk(budget):
            return self.session.navigate(
                nav, goal, public_host_pid=self.pid, fast_travel=False, devices=(), max_transfers=0,
                local_avoidance=True, auto_combat=True, record=False, timeout_ms=budget, on_event=observe, **options)

        deadline = monotonic() + timeout_ms / 1000
        try:
            result = walk(timeout_ms)
        except TargetRuntimeError as exc:
            # A released lease can expire during a correction, outside the usual
            # walk recovery. Never replay a transfer or a stale control frame.
            detail = exc.detail or {}
            if (exc.code != "drive_expired" or detail.get("input_released") is not True
                    or detail.get("submitted_link_ids") or detail.get("teleport")
                    or self.epoch is None or self.recheck_stop is None or monotonic() >= deadline):
                raise
            timing.mark("ground_expired", final=final)
            self.guard.check_manual_keys()
            # Reopens the same PID/epoch in read-only mode, requires idle
            # input bindings and three fresh, stationary, controllable frames.
            pos = self.recheck_stop()
            self.guard.check_manual_keys()
            if self.on_stop:
                self.on_stop()
                if final and self.on_final_stop:
                    self.on_final_stop({"after": {"feet_xyz_cm": pos}})
            if not final and on_device_stop:
                on_device_stop(pos)
            remaining = int((deadline-monotonic()) * 1000)
            if remaining < 1000:
                raise
            timing.mark("ground_replan", final=final, feet=pos)
            result = walk(remaining)
        _require_stop(result)
        if final and self.on_ground_arrival:
            self.on_ground_arrival(result, self.epoch)
        timing.mark("ground_end", final=final)
        return result

    def navigate(self, nav, goal, *, devices, hook_map, via_devices, mode, max_transfers,
                 local_avoidance, fast_travel, auto_combat, timeout_ms, record, on_event):
        if (not local_avoidance or fast_travel or not auto_combat or record
                or len(via_devices or ()) != max_transfers or bool(devices) != bool(via_devices)):
            raise ValueError("采集行走参数与任务范围不一致。")
        if not via_devices:
            return self.ground(nav, goal, timeout_ms=timeout_ms, on_event=on_event)
        # A ground plan publishes a new active revision. Keep the ordered
        # off-mesh route in its own worker so its landing checks stay valid.
        self.guard.check_manual_keys()
        with self._device_planner(nav) as ordered:
            if ordered.info["mesh_revision"] != nav.info["mesh_revision"]:
                raise TargetRuntimeError("material_session", "装置路线与当前步行地图不一致。")
            rec = timing.current()
            def observe(event):
                if event["stage"] in ("acquiring", "selected", "sent", "automatic", "landed", "exit_plan",
                                      "device_reacquired", "forecast", "before_f", "aim_end"):
                    rec.mark("device_" + event["stage"], link=event.get("link_id"))
                if on_event:
                    on_event(event)
            trip = _MaterialTransfers(
                self, nav, ordered, devices=devices, hook_map=hook_map, mode=mode,
                link_ids=via_devices, max_transfers=max_transfers, timeout_ms=timeout_ms,
                record=False, on_event=observe if rec else on_event, arrival=self.final_arrival)
            return trip.run(goal, via_devices=via_devices)


class _DeviceStop(Exception):
    """Leave the released ground session before acquiring a camera or device."""


def _device_arrival(action, path, index):
    """A geometry hit is only permission to stop and inspect a real prompt."""
    kind = action["kind"]
    if kind in ("SMRapidAscent", "SMRapidDescent"):
        return Arrival.rapid(action)
    trigger = action["trigger"]

    def hook_candidate(state):
        if selection(state, action, index):
            return True
        # The public movement stream does not supply interaction identity.
        # The corridor only permits a single stationary check, never F.
        pos = feet(state)
        return ((state.get("interaction") or {}).get("selection") in (None, "unknown", "none")
                and abs(pos[2]-trigger["feet_cm"][2]) <= trigger["tolerance_z_cm"]
                and dist(pos[:2], path.points_cm[-1][:2]) <= path.corridor_cm)

    return Arrival.condition(hook_candidate, fallback_to_point=True)


class _MaterialTransfers(DeviceTravel):
    """Retain the device state machine and use ordinary public trips between prompts."""

    def __init__(self, movement, ground_nav, ordered, **options):
        self.movement, self.ground_nav = movement, ground_nav
        super().__init__(movement.session, ordered, check=movement.guard.check,
                         check_keys=movement.guard.check_manual_keys, **options)
        self.generation = movement.guard.service["generation"]

    def _arrived(self, state, action, route, path=None):
        # The inner ground planner owns a different route revision. Keep the
        # outer device corridor for checking a prompt outside its planned spot.
        if path is not None:
            self._approach_route = route
            self._approach_start = feet(state)
        return super()._arrived(state, action, route, path)

    def _descent_stop(self, action):
        # A descent may activate without a key. Do not wait for a stationary
        # upper-floor frame after the client has already taken over.
        self.sampler = self.session.motion_sampler(interaction=True, timeout_ms=400)
        stable = 0
        for state in self.sampler.stream(hz=20, duration_ms=2500):
            self.check(state, passive=True)
            self.check_keys()
            evidence = (state.get("interaction") or {}).get("evidence") or {}
            if evidence.get("busy") is True:
                sample = state["sample"]
                if (sample.get("source") != "live" or sample.get("center_source") != "player"
                        or sample.get("duplicate") or sample.get("reset")
                        or sample.get("game_time_s") is None or type(sample.get("read_ms")) not in (int, float)
                        or not 0 <= sample["read_ms"] <= 150 or not _xyz(feet(state))
                        or not at_trigger(feet(state), action)):
                    raise TargetRuntimeError("device_unexpected_handoff", "下降装置接管位置或观测帧未确认。")
                # transfer() checks the actual identity, direction and exit.
                raise _DeviceStop(state, False)
            stable = stable+1 if controlled(state) else 0
            if stable >= 3 or stable and selection(state, action, self.index):
                return state
        raise TargetRuntimeError("navigation_not_ready", "未确认下降装置入口处的站姿。")

    def _device_stop(self, path, action, pos):
        kind = action["kind"]
        if not _xyz(pos) or action["link_id"] in self.submitted:
            return
        goal = path.points_cm[-1]
        gap = dist(pos[:2], goal[:2])
        if (kind != "SMRapidDescent" and gap <= path.radius_cm
                and abs(pos[2]-goal[2]) <= path.tolerance_z_cm):
            return  # The normal ground stop already satisfies its destination.
        route = getattr(self, "_approach_route", None)
        hook = kind in ("SMHook", "SMFP")
        if hook:
            trigger = action["trigger"]
            if (route is None or len(route["segments"]) < 2 or route["segments"][1]["link_id"] != action["link_id"]
                    or abs(pos[2]-trigger["feet_cm"][2]) > trigger["tolerance_z_cm"]):
                return
        elif not at_trigger(pos, action):
            if kind == "SMRapidDescent":
                along, side, dz = descent_coordinates(pos, action)
                ex, ey, ez = action["trigger_extent_cm"]
                if 0 < along <= ex and abs(side) <= ey and abs(dz+ez) <= 45:
                    raise TargetRuntimeError("device_unconfirmed", "已超出下降装置的安全入口，停止纠偏。")
            return
        self.check_keys()
        timing.mark("device_range_check", link=action["link_id"], gap_cm=round(gap, 1))
        # Public movement frames have no device identity. Read a real, passive
        # interaction frame, retaining this sampler for the normal confirm().
        state = self._descent_stop(action) if kind == "SMRapidDescent" else self.stand(action)
        self.check_keys()
        actual = feet(state)
        if not controlled(state) or dist(actual, pos) > 2:
            raise TargetRuntimeError("device_stance_lost", "装置前停稳位置已改变。")
        if not hook and not at_trigger(actual, action):
            raise _DeviceStop(None, False)
        selected = selection(state, action, self.index)
        # Never replace an ambiguous, blocked or unrelated prompt with a guess.
        if not selected and state["interaction"].get("selection") != "none":
            raise _DeviceStop(None, False)
        if kind == "SMRapidDescent" and selected and not forecast(state, action, self.nav, self.index):
            raise _DeviceStop(None, False)
        if hook:
            # Only turn in place after a short overshoot within this walk's
            # terminal corridor. The width is NOT a hook interaction radius.
            if ((not selected and dist(actual[:2], goal[:2]) > path.corridor_cm)
                    or abs(actual[2]-trigger["feet_cm"][2]) > trigger["tolerance_z_cm"]):
                return
            hit = self.nav.locate(actual)
            if (hit.get("status") != "ok" or hit.get("route_revision") != route["route_revision"]
                    or hit.get("mesh_revision") != route["mesh_revision"]
                    or hit.get("surface") not in route["segments"][0]["corridor"]):
                raise _DeviceStop(None, False)
            if selected and not forecast(state, action, self.nav, self.index):
                raise _DeviceStop(None, False)
        raise _DeviceStop(state, not selected)

    def walk(self, path, action=None, **kwargs):
        self.check_keys()
        self.resume_sampler = None
        if action and action.get("kind") == "SMRapidAscent":
            # Adjacent lifts can land us directly in the next trigger. Check
            # its real prompt before asking for a stride around its own base.
            if at_trigger(path.points_cm[0], action):
                state = self.stand(action)
                if controlled(state) and at_trigger(feet(state), action):
                    self.check_keys()
                    handoff = self.aim(action)
                    if handoff:
                        return handoff
            elif path.heights_cm and action["trigger_radius_cm"] >= 200:
                # The public collision feed reports an approximate box. Keep
                # its full clearance and leave 40 cm inside the trigger for
                # the ordinary ground trip's 35 cm stop tolerance.
                path = _stand_back(path, action, radius_cm=160.)

        def ground(stop=None, arrival=None):
            remaining = int((self.deadline - monotonic()) * 1000)
            if remaining <= 0:
                raise TargetRuntimeError("navigation_timeout", "采集装置路线已超时。")
            result = self.movement.ground(self.ground_nav, path.points_cm[-1], timeout_ms=remaining,
                                          on_event=self.listener, final=action is None, on_device_stop=stop,
                                          arrival=arrival)
            if stop and result.get("walks") == []:
                # The first live sample can already meet the arrival rule,
                # in which case no control was acquired or walk_end emitted.
                stop((result.get("after") or {}).get("feet_xyz_cm"))
            return result

        def check(pos):
            self._device_stop(path, action, pos)

        use_range = action and action.get("kind") in ("SMRapidAscent", "SMRapidDescent", "SMHook", "SMFP")
        try:
            # A previous landing can leave the hook just behind the camera.
            # Check the current stance before committing a short corrective stride.
            origin = getattr(self, "_approach_start", None)
            if (use_range and action["kind"] in ("SMHook", "SMFP") and _xyz(origin)
                    and dist(origin[:2], path.points_cm[-1][:2]) <= path.corridor_cm):
                check(origin)
            if use_range:
                result = ground(check, _device_arrival(action, path, getattr(self, "index", None)))
            else:
                result = ground()
        except _DeviceStop as stopped:
            # At this point the public ground session has fully unwound. Only
            # the outer device controller may turn or eventually submit F.
            state, probe = stopped.args
            self.check_keys()
            if (action["kind"] == "SMRapidDescent" and state
                    and ((state.get("interaction") or {}).get("evidence") or {}).get("busy") is True):
                timing.mark("device_range_takeover", link=action["link_id"], feet=feet(state))
                return state
            if probe:
                timing.mark("device_range_aim", link=action["link_id"])
                state = self.aim(action, probe_origin=feet(state))
            if state and selection(state, action, self.index) and (
                    not probe or action["kind"] == "SMRapidAscent"
                    or (action["kind"] == "SMRapidDescent" and forecast(state, action, self.nav, self.index))
                    or (action["kind"] in ("SMHook", "SMFP")
                        and super()._arrived(state, action, self._approach_route))):
                self.check_keys()
                timing.mark("device_range_ready", link=action["link_id"], feet=feet(state), aimed=probe)
                return state
            # No confirmed handoff. One ordinary walk to the original stance
            # remains possible. Never retry the probe or submit an interaction.
            self.check_keys()
            timing.mark("device_range_fallback", link=action["link_id"])
            if action["kind"] == "SMRapidDescent":
                raise TargetRuntimeError("device_unconfirmed", "下降入口处未确认有效提示，停止继续向边缘移动。")
            result = ground()
        self.walks.append(result)
        self.emit("walk_end", report=result)
        # The public drive released its lease. DeviceTravel must now sample
        # the real stance, confirm the unique selection and verify the exit.
        return None

    def recover_walk(self, exc, action=None, **kwargs):
        # Ground navigation already handled its own combat and interruptions.
        # A second recovery here could replay a failed leg on another owner.
        raise exc
