"""Execute one planned walk at a time. Only live observations can release a device action."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from math import dist
from time import monotonic

from ....aura_base.src.platform.contracts import TargetRuntimeError
from .device_navigation import (MODES, RAPIDS, at_trigger, controlled, descent_coordinates, feet,
                                first_leg, forecast, in_zone, selection)
from .drive_command import HANDOFF, Drive
from .drive_look import PITCH_DPS, YAW_DPS, quantize_look
from .fast_travel import FastTravelOptions, choose, project
from .forward_window import angles
from .interaction_landing import check_landing, _xyz
from .route_follower import RouteFollower


def fail(code, message, **detail):
    raise TargetRuntimeError(code, message, detail)


def aim_errors(state, action):
    pose = state["pose"]
    camera = pose.get("camera_xyz_cm")
    if not _xyz(camera):
        fail("device_camera_lost", "No camera position for the device.")
    point = action["aim_xyz_cm"]
    if action["kind"] in RAPIDS:
        ev = (state.get("interaction") or {}).get("evidence") or {}
        marker = [ev.get(axis) for axis in "xyz"]
        if (ev.get("setup") == action["setup_id"] and _xyz(marker) and dist(marker[:2], point[:2]) < 2
                and abs(marker[2]-point[2]) <= 180):
            point = marker
    return angles(camera, point, pose["yaw"], pose["pitch"])


def look_command(yaw, pitch, *, revision=0, seq=None):
    return Drive(look_yaw=quantize_look(yaw*8/YAW_DPS), look_pitch=quantize_look(pitch*8/PITCH_DPS),
                 revision=revision, seq=seq)


def prepare_exit(planner, revision, prediction, changes):
    """Offline work only: never sample, operate the window or change the active route."""
    start = monotonic()
    preview = planner.prepare_landing(revision, prediction["link_id"], prediction["expected_feet_cm"], **changes)
    profiles = {}
    if preview["status"] == "ok" and preview.get("preview") is True:
        first_leg(preview, planner, profiles=profiles)
    return preview.get("landing_token"), profiles, preview["status"], start, monotonic()


class DeviceTravel:
    """One bounded trip using the existing background controller and a dedicated planner."""

    def __init__(self, session, planner, *, check, devices=(), hook_map=None, mode="observed",
                 max_transfers=1, timeout_ms=120000, record=True, on_event=None, actor=None,
                 link_ids=None, check_keys=None, fast_travel=False):
        if (not isinstance(devices, (list, tuple)) or any(k not in MODES for k in devices)
                or mode not in ("estimated", "observed") or type(max_transfers) is not int
                or not 0 <= max_transfers <= 100 or type(timeout_ms) is not int or timeout_ms <= 0
                or type(record) is not bool or on_event is not None and not callable(on_event)):
            raise ValueError("Invalid navigation options")
        if link_ids is not None and (not isinstance(link_ids, (list, tuple))
                                     or any(not isinstance(k, str) for k in link_ids)):
            raise ValueError("Expected a list of allowed device link IDs")
        if any(k in devices for k in ("SMFP", "SMHook")) and (hook_map is None or any(
                planner.info[k] != hook_map.meta[k] for k in ("map_id", "map_version", "mesh_revision"))):
            raise ValueError("Hook travel needs a matching marker index")
        self.session, self.nav, self.index = session, planner, hook_map
        if type(fast_travel) is not bool and not isinstance(fast_travel, FastTravelOptions):
            raise ValueError("Expected a boolean or FastTravelOptions")
        self.quick = FastTravelOptions() if fast_travel is True else fast_travel
        self.teleport = self.travel_decision = None
        self.guard, self.listener, self.actor = check, on_event, actor
        self.check_keys = check_keys or check
        self.mode = mode
        self.record, self.limit = record, max_transfers
        self.deadline = monotonic() + timeout_ms/1000
        self.options = {MODES[k]: mode for k in devices}
        self.timed = getattr(planner, "route_style", None) == "fastest"
        self.options.update(capabilities=list(devices), route_style="fastest" if self.timed else "stable")
        self.allowed = None if link_ids is None else frozenset(link_ids)
        if self.timed:
            self.actor = planner.bind_actor(actor)
            self.options["max_transfers"] = max_transfers
            if self.allowed is not None:
                self.options["allowed_links"] = sorted(self.allowed)
        self.walks, self.transfers, self.submitted = [], [], set()
        self.generation = None
        self.resume_sampler = None

    def emit(self, stage, **data):
        if self.listener:
            # Observers may retain a receipt but must never mutate the live plan.
            self.listener(deepcopy(dict(stage=stage, **data)))

    def check(self, state=None, *, passive=False):
        self.guard()
        if monotonic() >= self.deadline:
            fail("navigation_timeout", "Navigation deadline reached.")
        if state is not None:
            sample = state["sample"]
            if (sample.get("generation") is None or sample.get("error")
                    or (sample.get("reset") and not (passive and sample["reset"] == "sample_gap"))
                    or (self.generation is not None and sample["generation"] != self.generation)
                    or (state.get("world") or {}).get("map_id") != self.nav.info["map_id"]):
                fail("navigation_state_lost", "Lost world or bridge generation.", sample=sample)
            self.generation = sample["generation"]

    def stand(self, action=None):
        self.sampler = self.session.motion_sampler(interaction=True, timeout_ms=400)
        stable = 0
        for state in self.sampler.stream(hz=20, duration_ms=2500):
            self.check(state, passive=True)
            stable = stable + 1 if controlled(state) else 0
            if stable >= 3 or (stable and action and selection(state, action, self.index)):
                return state
        fail("navigation_not_ready", "No fresh stationary PC world state.")

    def drive(self, policy, *, interaction=False, limit_ms=120000, capture_handoff=False):
        self.check()
        duration = min(limit_ms, int((self.deadline-monotonic())*1000))
        if duration < 100:
            fail("navigation_timeout", "No time left for a safe input.")
        def inherit(sampler):
            # Keep the estimator history for the next read and the same
            # monotonic origin for key and flight timestamps.
            self.sampler = sampler

        previous, self.resume_sampler = self.resume_sampler, None
        result = self.session.drive_character(policy, duration_ms=duration, hz=20, interaction=interaction,
                                              capture_handoff=capture_handoff, record=self.record, restore_gait=False,
                                              forward_axis=True,
                                              on_handoff=inherit if capture_handoff else None, resume_sampler=previous)
        stopped = result["stationary"] or (capture_handoff and result.get("handoff") is not None)
        if not (result["released"] and stopped and result["background"] and not result["system_input"]):
            fail("navigation_unsettled", "Missing ground stop or input release confirmation.")
        return result

    def walk(self, path, action=None):
        if self.actor is not None:
            self.actor.reset()
        follower = RouteFollower(path, actor=self.actor)
        descent = action if action and action["kind"] == "SMRapidDescent" else None
        next_event = 0
        searching = None
        centered = 0

        def follow(state, ms):
            nonlocal next_event, searching, centered
            self.check(state)
            if action and selection(state, action, self.index):
                # The drive owner releases keys and look synchronously, then
                # transfers the live stream without a coast or gait change.
                return HANDOFF
            command = follower(state, ms)
            if (ms > 3000 and not follower.has_moved and state["stationary"]
                    and follower.window.remaining < 100 and not follower.arrived):
                fail("navigation_no_stride", "No ground movement on the short final approach.",
                     remaining_cm=follower.window.remaining)
            if action and follower.release is not None and controlled(state, require_stop=False):
                # W is being released by the actor. Use that same decision
                # to start looking for the prompt while the character coasts.
                if searching is None:
                    searching = ms
                    self.emit("acquiring", link_id=action["link_id"], ms=ms, feet_cm=feet(state),
                              stationary=state["stationary"])
                yaw, pitch = aim_errors(state, action)
                centered = centered+1 if max(abs(yaw), abs(pitch)) <= 1.2 else 0
                if command is None and not at_trigger(feet(state), action):
                    return None
                if ms-searching >= 4800 or (centered >= 12 and state["stationary"]):
                    return None
                command = look_command(yaw, pitch, revision=follower.command_revision, seq=state["sample"]["seq"])
            if descent and follower.window.remaining < 350:
                along, side, _ = descent_coordinates(feet(state), descent)
                if abs(side) < descent["trigger_extent_cm"][1] and along >= -35 and command and command.forward:
                    # No additional forward stride at the outer edge of the platform.
                    return None
            if ms >= next_event or command is None:
                self.emit("walking", ms=ms, feet_cm=feet(state), remaining_cm=follower.window.remaining,
                          gap_cm=follower.line.error, gait=state["support"]["gait"])
                next_event = ms + 950
            return command

        result = self.drive(follow, interaction=bool(action), capture_handoff=bool(action))
        report = result if result.get("handoff") else {**result, **follower.report(result["after"], result["stationary"])}
        self.walks.append(report)
        self.emit("walk_end", report=report)
        return result.get("handoff")

    def aim(self, action):
        # W and Shift have already been released. Rotation uses the same
        # signed hundredths as the movement actor; it cannot start a stride.
        centered = 0
        last = None

        def rotate(state, ms):
            nonlocal centered, last
            self.check(state)
            if not controlled(state) or not at_trigger(feet(state), action):
                fail("device_stance_lost", "Not stationary at the selected movement device.")
            good = selection(state, action, self.index)
            if good:
                last = dict(selected=good, interaction=state["interaction"])
                return HANDOFF
            yaw, pitch = aim_errors(state, action)
            centered = centered+1 if max(abs(yaw),abs(pitch)) <= 1.2 else 0
            last = dict(yaw=yaw, pitch=pitch, selected=good, interaction=state["interaction"])
            if centered >= 12:
                return None
            return look_command(yaw, pitch)

        for attempt in range(3):
            try:
                result = self.drive(rotate, interaction=True, limit_ms=4800, capture_handoff=True)
                break
            except TargetRuntimeError as exc:
                # Camera-only control, before F. Do not replay a timed-out delta.
                # Reacquire the absolute view only after confirmed zero/release.
                detail = exc.detail or {}
                gap = exc.code == "drive_state_lost" and detail.get("reset") == "sample_gap"
                timeout = exc.code == "input_result_unknown" and detail.get("reason") == "timeout"
                if (attempt >= 2 or detail.get("input_released") is not True
                        or not (timeout or gap or exc.code == "drive_expired")):
                    raise
                fresh = self.stand()
                if not at_trigger(feet(fresh), action):
                    raise
                self.emit("aim_reacquired", reason=exc.code, state=fresh, detail=detail)
                centered, last = 0, None
        self.emit("aim_end", last=last, report=result)
        if result.get("handoff"):
            return result["handoff"]

    def confirm(self, action, state):
        key = selection(state, action, self.index)
        if not key:
            fail("device_unconfirmed", "No usable selection for the planned device.",
                 interaction=state.get("interaction"), pose=state.get("pose"))
        # Retain the movement sampler's history and clock. The client may
        # still be advancing at full speed when our inputs have been released.
        for _ in range(4):
            self.check()
            last = self.sampler.sample()
            self.check(last)
            if not last["sample"].get("duplicate"):
                break
        if (action["kind"] == "SMRapidDescent" and not last["sample"].get("duplicate")
                and ((last.get("interaction") or {}).get("evidence") or {}).get("busy") is True):
            return last, None
        if selection(last, action, self.index) != key:
            fail("device_selection_changed", "The selected interaction changed before submission.")
        dt = last["sample"]["game_time_s"] - state["sample"]["game_time_s"]
        allowance = 2.
        if not state["stationary"]:
            velocity = state.get("velocity") or {}
            speed = max(velocity.get("feet_3d_cm_s") or 0., velocity.get("xy_cm_s") or 0.,
                        state["support"].get("max_speed_cm_s") or 0.)
            allowance += speed * min(.15, dt + 1/30)
        if dt <= 0 or dist(feet(state), feet(last)) > allowance:
            fail("device_selection_changed", "Identity, usability or stance changed.")
        # Fixed hooks and descents depend on the actual take-off point.
        prediction = forecast(last, action, self.nav, self.index)
        if not prediction:
            fail("device_forecast_changed", "The selected device does not match the planned exit.")
        self.emit("forecast", prediction=prediction, state=last)
        return last, prediction

    def transfer(self, route, action, handoff=None, *, current=None, on_departure=None):
        if handoff is None:
            current = current or self.stand(action)
            if not selection(current, action, self.index):
                handoff = self.aim(action)
                if not handoff:
                    current = self.stand(action)
        current = handoff or current
        self.check(current)
        if ((current.get("interaction") or {}).get("evidence") or {}).get("busy") is True:
            takeover = current
        else:
            if selection(current, action, self.index):
                self.emit("selected", link_id=action["link_id"], state=current, in_drive=bool(handoff))
            last, prediction = self.confirm(action, current)
            takeover = last if prediction is None else None
        if takeover is not None:
            self.check(takeover)
            evidence = (takeover.get("interaction") or {}).get("evidence") or {}
            if (action["kind"] != "SMRapidDescent" or evidence.get("busy") is not True
                    or evidence.get("setup") not in (None, action["setup_id"])
                    or evidence.get("ascent") or evidence.get("up_event") or evidence.get("spline")
                    or action["link_id"] in self.submitted
                    or not at_trigger(feet(takeover), action)):
                fail("device_unexpected_handoff", "An unexpected movement took control. No key was sent.")
            # Some entries can take control on approach. Observe only and
            # require a real departure plus the exact planned lower floor.
            prediction = dict(link_id=action["link_id"], device=action["device"], setup_id=action["setup_id"],
                              origin_cm=feet(takeover), expected_surface=action["to_surface"],
                              configured_target_cm=action["configured_target_cm"],
                              expected_feet_cm=action["end"]["feet_cm"], prediction_only=True,
                              **{k:self.nav.info[k] for k in ("map_id","map_version","mesh_revision")})
            self.submitted.add(action["link_id"])
            self.emit("automatic", prediction=prediction, state=takeover)
            if not hasattr(self, "sampler"):
                self.sampler = self.session.motion_sampler(interaction=True, timeout_ms=400)
            return self.observe_exit(route, action, prediction, self.sampler.now_ms(), automatic=True,
                                     on_departure=on_departure)
        key = action["link_id"]
        self.emit("before_f", state=last, link_id=key, prediction=prediction)
        self.check(last)
        self.check_keys()
        active = self.nav.locate(feet(last))
        if (active.get("status") != "ok" or active.get("route_revision") != route["route_revision"]
                or active.get("mesh_revision") != route["mesh_revision"]
                or (not at_trigger(feet(last), action) and
                    active.get("surface") not in route["segments"][0]["corridor"])):
            fail("device_route_changed", "The route or stance changed before the interaction.")
        self.check_keys()
        t0 = self.sampler.now_ms()
        if not 0 <= t0-last["sample"]["ms"] <= 90 or key in self.submitted:
            fail("device_stale", "The final interaction sample expired or has been used.")
        self.submitted.add(key)
        self.session.press_key("f", presses=1)
        timing = dict(from_selection_ms=round(t0-current["sample"]["ms"], 3),
                      final_sample_age_ms=round(t0-last["sample"]["ms"], 3),
                      speed_before_f_cm_s=(last.get("velocity") or {}).get("xy_cm_s"),
                      stationary_before_f=last["stationary"])
        self.emit("sent", link_id=key, start_ms=t0, end_ms=self.sampler.now_ms(), **timing)
        return self.observe_exit(route, action, prediction, t0, automatic=False, timing=timing,
                                 on_departure=on_departure)

    def observe_exit(self, route, action, prediction, t0, *, automatic, timing=None, on_departure=None):
        key = action["link_id"]
        departed = False
        stable = 0
        first_air = None
        first_ground = None
        flight_ms = min(60000, max(18000, int(1000 * action.get("estimated_seconds", 0))+5000))
        for state in self.sampler.stream(hz=20, duration_ms=flight_ms):
            self.check(state, passive=True)
            elapsed = state["sample"]["ms"] - t0
            self.emit("flight", elapsed_ms=elapsed, state=state)
            if state["sample"]["duplicate"] or state["sample"].get("reset") or state["quality"] != "ready":
                stable = 0
                continue
            support = state["support"]
            if not departed:
                if support["grounded"] is False:
                    response = self.nav.update(route["route_revision"], feet(state), grounded=False)
                    if response.get("pending_link") != key or response["status"] != "airborne":
                        fail("device_route_changed", "The active special segment changed in flight.")
                    departed, first_air = True, elapsed
                    if on_departure is not None:
                        on_departure(prediction)
                elif elapsed > 2500:
                    fail("device_not_started", "No departure following device activation.")
                continue
            if first_ground is None and support["grounded"] is True:
                first_ground = elapsed
            stable = stable+1 if controlled(state) else 0
            if stable >= 3:
                actual = feet(state)
                location = self.nav.locate(actual)
                verified = check_landing(prediction, state, location)
                # A descent animation can advance again after first ground contact.
                # Keep the original prediction error. Only replan a bounded miss
                # on the exact same convex exit face, never a nearby floor.
                relocated = bool(verified and not verified["position_ok"] and verified["surface_ok"]
                                 and action["kind"] == "SMRapidDescent" and verified["error_xy_cm"] <= 100
                                 and abs(verified["delta_z_cm"]) <= action["end"]["tolerance_z_cm"])
                receipt = dict(link_id=key, prediction=prediction, settled=state, check=verified,
                               first_air_ms=first_air, first_ground_ms=first_ground, elapsed_ms=elapsed,
                               relocated=relocated, timing=timing,
                               activation="automatic" if automatic else "F", presses=0 if automatic else 1)
                self.transfers.append(receipt)
                self.emit("landed", receipt=receipt)
                if not verified or not (verified["position_ok"] or relocated):
                    fail("device_landing_mismatch", "Settled outside the planned device exit.", receipt=receipt)
                return state
        fail("device_not_settled", "No controlled ground stop after device activation.")

    def _cross(self, route, action, handoff, state, changes, stop_at_exit):
        revision = route["route_revision"]
        job = None
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="SilverExit") as worker:
            def depart(prediction):
                nonlocal job
                if not stop_at_exit and callable(getattr(self.nav, "prepare_landing", None)):
                    job = worker.submit(prepare_exit, self.nav, revision, prediction, changes)

            settled = self.transfer(route, action, handoff, current=state, on_departure=depart)
            confirmed = monotonic()
            status, token, profiles = "stop_at_exit" if stop_at_exit else "unavailable", None, None
            duration = lead = None
            if job is not None:
                if job.done() and not self.transfers[-1]["relocated"]:
                    try:
                        token, profiles, status, started, finished = job.result()
                        duration = round((finished-started)*1000, 3)
                        lead = round((confirmed-finished)*1000, 3)
                    except (ValueError, RuntimeError, OSError) as exc:
                        status = type(exc).__name__
                else:
                    job.cancel()
                    status = "relocated" if self.transfers[-1]["relocated"] else "not_ready"
        self.check(settled)
        if stop_at_exit:
            changes["goal_cm"] = feet(settled)
        if token is not None:
            changes["landing_token"] = token
        elif self.timed:
            changes.update(self._heading(settled))
        actual = self.nav.update(revision, feet(settled), grounded=True, **changes)
        reused = token is not None and actual.get("landing_token") == token and actual["status"] == "ok"
        stats = dict(status=status, reused=reused, preparation_ms=duration, ready_before_landing_ms=lead,
                     update_ms=round((monotonic()-confirmed)*1000, 3))
        self.transfers[-1]["planning"] = stats
        self.emit("exit_plan", link_id=action["link_id"], **stats)
        return actual, settled, profiles if reused else None

    def to_pin(self, point_id):
        from .fast_travel_input import MapTravel, read_pins
        if type(point_id) is not int or point_id <= 0:
            raise ValueError("Expected a main-world pin ID")
        self.check_keys()
        state = self.stand()
        ready, pins = read_pins(self.session.target.binding.pid)
        pin = next((p for p in pins if p.id == point_id), None)
        if not ready or pin is None or pin.unlocked is not True:
            fail("fast_travel_unavailable", "No available main-world pin.", point_id=point_id)
        pin = project(self.nav, pin)
        if not pin:
            fail("fast_travel_floor", "No unique walkable surface under the pin.", point_id=point_id)
        try:
            landed = MapTravel(self).run(pin, feet(state))
        except TargetRuntimeError as exc:
            if self.teleport:
                exc.detail["teleport"] = self.teleport
            raise
        return dict(ok=True, stationary=True, background=True, system_input=False,
                    after=landed["pose"], teleport=self.teleport)

    def _departure(self, state, goal):
        from .fast_travel_input import MapTravel, read_pins
        origin = feet(state)
        direct = None
        # A completed short walk can already beat the map operation alone.
        if dist(origin, goal) <= 701 * (self.quick.seconds + self.quick.min_saving):
            direct = self.nav.plan(origin, goal, grounded=True, **self._heading(state), **self.options)
            # A failed braking prediction on a short approach is not evidence
            # that the goal is on a distant floor. Do not warp away for that.
            near = direct
            if direct.get("reason") == "no_feasible_prediction":
                self.check()
                near = self.nav.preview(origin, goal, grounded=True, capabilities=[], route_style="short")
            if (near["status"] == "ok" and
                    near["estimated_seconds"] <= self.quick.seconds + self.quick.min_saving):
                self.travel_decision = dict(point_id=None, reason="short_walk", direct_s=near["estimated_seconds"],
                                            cost_model=near.get("cost_model"))
                self.emit("travel_choice", decision=self.travel_decision)
                return state, direct
        self.check_keys()
        try:
            ready, pins = read_pins(self.session.target.binding.pid)
        except (OSError, ValueError) as exc:
            ready, pins = False, ()
            reason = type(exc).__name__
        except TargetRuntimeError as exc:
            if exc.code not in ("fast_travel_catalog", "fast_travel_unavailable"):
                raise
            ready, pins = False, ()
            reason = exc.code
        else:
            reason = "unavailable"
        if not ready:
            self.travel_decision = dict(point_id=None, reason=reason)
            self.emit("travel_choice", decision=self.travel_decision)
            return state, direct
        pin, direct, self.travel_decision = choose(
            self.nav, origin, goal, pins, options=dict(self.options, max_transfers=self.limit), heading=self._heading(state),
            travel=self.quick, check=self.check, allowed=self.allowed, direct=direct)
        self.emit("travel_choice", decision=self.travel_decision)
        if pin is None:
            return state, direct
        settled = MapTravel(self).run(pin, origin)
        # No pre-load sampler, camera pose, corridor or route revision can be
        # used to issue the next command. The caller replans from these feet.
        self.check(settled)
        return settled, None

    def run(self, goal_cm, *, trial=None, via_devices=None):
        if via_devices is not None and (
                trial is not None or not isinstance(via_devices, (tuple, list)) or not 0 < len(via_devices) <= self.limit
                or any(not isinstance(k, str) or not k for k in via_devices)
                or len(set(via_devices)) != len(via_devices)):
            raise ValueError("Expected distinct ordered device links within the trip limit")
        try:
            result = self._run(goal_cm, trial=trial, remaining=list(via_devices) if via_devices else None)
            if self.travel_decision is not None:
                result.update(travel_decision=self.travel_decision, teleport=self.teleport)
            return result
        except TargetRuntimeError as exc:
            if self.teleport:
                exc.detail["teleport"] = self.teleport
            # A failed final walk must not look like permission to repeat F.
            # Keep unknown submissions separate from observed landings.
            if self.submitted:
                completed = [
                    dict(link_id=r["link_id"], activation=r["activation"], feet_cm=feet(r["settled"]),
                         check=r["check"], relocated=r["relocated"])
                    for r in self.transfers if r["check"] and (r["check"]["position_ok"] or r["relocated"])
                ]
                exc.detail.update(submitted_link_ids=sorted(self.submitted), completed_transfers=completed)
            raise

    def _arrived(self, state, action, route):
        if not action:
            return in_zone(feet(state), route["target"])
        if at_trigger(feet(state), action):
            return True
        # A previous landing may already expose the next hook. Only skip
        # the approach on its planned walk corridor with a matching exit.
        if action["kind"] not in ("SMHook", "SMFP") or not selection(state, action, self.index):
            return False
        hit = self.nav.locate(feet(state))
        return (hit.get("status") == "ok" and hit.get("surface") in route["segments"][0]["corridor"]
                and bool(forecast(state, action, self.nav, self.index)))

    def _heading(self, state):
        if not self.timed:
            return {}
        pose = state["pose"]
        return dict(camera_yaw=pose["yaw"], camera_pitch=pose["pitch"],
                    character_yaw=pose.get("character_yaw", pose["yaw"]))

    def _run(self, goal_cm, *, trial, remaining):
        if not _xyz(goal_cm) and not (trial is not None and goal_cm is None):
            raise ValueError("Expected a world XYZ destination in centimetres")
        self.check_keys()
        state = self.stand()
        self.emit("start", state=state)
        if trial is None:
            route = None
            if self.quick and remaining is None and self.nav.info["map_id"] == "SP_OW_Main":
                state, route = self._departure(state, goal_cm)
            if route is None:
                route = self.nav.plan(feet(state), goal_cm, grounded=True, via_devices=remaining,
                                      **self._heading(state), **self.options)
        else:
            if (len(self.options["capabilities"]) != 1 or self.limit != 1 or not isinstance(trial, dict)
                    or set(trial) - {"setup_id", "direction", "max_walk_cm"}):
                raise ValueError("A device test requires one device type and one transfer")
            device_options = self._heading(state)
            if self.timed and self.allowed is not None:
                device_options["allowed_links"] = sorted(self.allowed)
            route = self.nav.plan_device(feet(state), self.options["capabilities"][0], mode=self.mode,
                                         goal_cm=goal_cm, check=self.check, **device_options, **trial)
        retries = 0
        profiles = None
        while True:
            self.check()
            self.emit("plan", route=route)
            if route["status"] != "ok":
                fail("navigation_no_route", "No usable path to the requested goal.",
                     **{k: route[k] for k in ("status", "reason", "endpoint") if k in route})
            actions = route["segments"][1::2]
            if remaining is not None and [m["link_id"] for m in actions] != remaining:
                fail("navigation_scope", "The planned device order changed.", expected=remaining)
            if (len(actions) + len(self.submitted) > self.limit or any(
                    m["kind"] not in self.options["capabilities"] or m["link_id"] in self.submitted
                    or self.allowed is not None and m["link_id"] not in self.allowed for m in actions)):
                fail("navigation_scope", "Route requires a device outside this trip.")
            path, action = first_leg(route, self.nav, profiles=profiles)
            # Planning/height sampling is outside the real-time controller. Recheck
            # the origin before handing any input to it, including a zero-length walk.
            if (profiles is not None and controlled(state)
                    and 0 <= self.sampler.now_ms() - state["sample"]["ms"] <= 90):
                self.check_keys()
                self.resume_sampler = self.sampler
            else:
                self.resume_sampler = None
                state = self.stand(action)
            profiles = None
            if dist(feet(state), route["start"]["requested_cm"]) > 10:
                fail("navigation_origin_changed", "Player moved during planning.")
            arrived = self._arrived(state, action, route)
            handoff = None
            if not arrived:
                try:
                    handoff = self.walk(path, action)
                except TargetRuntimeError as exc:
                    # A missed lease is a hard release. Only resume ground routing
                    # after confirming cleanup and a new stationary observation.
                    detail = exc.detail or {}
                    gap = exc.code == "drive_state_lost" and detail.get("reset") == "sample_gap"
                    if (retries >= 2 or detail.get("input_released") is not True
                            or not (gap or exc.code == "drive_expired")):
                        raise
                    retries += 1
                    try:
                        state = self.stand()
                    except TargetRuntimeError as recovery:
                        recovery.detail.update(walk_interruption=exc.to_dict())
                        raise
                    self.emit("walk_interrupted", reason=exc.code, detail=detail, state=state)
                    route = self.nav.update(route["route_revision"], feet(state), grounded=True, replan=True,
                                            **self._heading(state))
                    continue
                if not handoff:
                    state = self.stand(action)
                    arrived = self._arrived(state, action, route)
                else:
                    arrived = True
            if not arrived:
                if retries >= 2:
                    fail("navigation_missed", "Could not settle at the planned ground destination.",
                         pose=state["pose"], end=route["segments"][0]["end"])
                retries += 1
                route = self.nav.update(route["route_revision"], feet(state), grounded=True, replan=True,
                                        **self._heading(state))
                continue
            if not action:
                hit = self.nav.locate(feet(state))
                if hit.get("status") != "ok" or hit["surface"] not in route["segments"][0]["corridor"]:
                    fail("navigation_goal_layer", "The settled feet are outside the destination corridor.")
                return dict(ok=True, stationary=True, background=True, system_input=False,
                            target=route["target"], after=state["pose"], surface=hit["surface"],
                            error_xy_cm=dist(feet(state)[:2], route["target"]["feet_cm"][:2]),
                            error_z_cm=abs(feet(state)[2]-route["target"]["feet_cm"][2]),
                            walks=self.walks, transfers=self.transfers, presses=sum(r["presses"] for r in self.transfers))
            retries = 0
            # Prepare only a candidate suffix. The current direction stays
            # pending until observe_exit verifies the real feet and floor.
            pending = remaining[1:] if remaining is not None else None
            changes = dict(disabled=sorted(self.submitted | {action["link_id"]}), via_device=None)
            if self.timed:
                changes["max_transfers"] = self.limit - len(self.submitted) - 1
            if remaining is not None:
                changes["via_devices"] = pending or None
            if len(self.submitted)+1 >= self.limit or pending == []:
                changes.update(capabilities=[], **{mode: None for mode in MODES.values()})
            route, state, profiles = self._cross(route, action, handoff, state, changes,
                                                 trial is not None and goal_cm is None)
            remaining = pending
