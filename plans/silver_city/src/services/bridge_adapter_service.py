"""Silver Palace WGC snapshots and targeted input hosted outside the game."""
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from math import isfinite
from threading import RLock
from time import monotonic, sleep

from packages.aura_core.api import service_info
from ....aura_base.src.platform.contracts import CaptureResult, TargetRuntimeError
from ....aura_base.src.platform.runtime_config import ResolvedRuntimeConfig
from ....aura_base.src.platform.windows.capture_backends import WindowsWgcCaptureBackend

from . import background_camera, background_movement, virtual_pointer
from .accessible_button import invoke_button, probe_buttons
from .background_gamepad import gamepad_controls, tap_gamepad
from .background_keyboard import BackgroundKeyboard
from .background_window import SilverCityWindow
from .camera_controller import Turn, validate_hold
from .drive_command import validate_run
from .drive_controller import DriveController
from .drive_input import WindowDrive
from .motion_reader import MotionReader
from .motion_sampler import MotionSampler
from .movement_controller import Move, MovementController


@service_info(alias="bridge_adapter", public=False, singleton=True,
              description="白银之城窗口取帧、后台移动与镜头、虚拟指针、后台按钮、按键和可选的手柄操作")
class SilverCityBridgeAdapter:
    def open_session(self, resolved_config: ResolvedRuntimeConfig, *, route_keys=None):
        config = resolved_config.target
        if config.visibility_recovery.enabled or not config.require_visible:
            raise TargetRuntimeError("bridge_target_invalid", "A visible window without recovery is required.")
        target = SilverCityWindow.create(config)
        capture = WindowsWgcCaptureBackend(target, resolved_config.capture.provider_options("windows"))
        return SilverCitySession(target, capture, resolved_config, route_keys=route_keys)


class SilverCitySession:
    def __init__(self, target: SilverCityWindow, capture: WindowsWgcCaptureBackend, config: ResolvedRuntimeConfig,
                 *, route_keys=None):
        self.target = target
        self._capture = capture
        self._lock = RLock()
        self._reads_lock = RLock()
        self._reads = None
        self._desktop_host = None
        self._closed = False
        self._minimized_snapshot = config.capture.windows.get("minimized_snapshot") is True
        self._viewport = None
        self._keyboard = None
        self._buttons_enabled = config.input.windows.get("accessible_buttons") is True
        self._use_virtual_pointer = config.input.windows.get("virtual_pointer") is True
        self._pointer_health = {"ok": False, "code": "disabled"}
        self._camera_enabled = config.input.windows.get("background_camera") is True
        self._camera_health = {"ok": False, "code": "disabled"}
        self._movement_enabled = config.input.windows.get("background_movement") is True
        self._movement_health = {"ok": False, "code": "disabled"}
        self._look = config.input.look
        self._poco_guard = config.input.windows.get("poco_button_guard") is True
        self._buttons = None
        self._input_error = TargetRuntimeError("bridge_read_only", "Background keyboard is disabled.")
        if route_keys is not None:
            self._keyboard = route_keys
        elif config.input.windows.get("background_keyboard") is True:
            try:
                self._keyboard = BackgroundKeyboard(
                    target, config.input.windows.get("key_hold_ms", 100), config.input.key_interval_ms
                )
            except TargetRuntimeError as exc:
                # A lower-integrity client can still read a normal WGC window.
                self._input_error = exc
                self._buttons_enabled = False

    def close(self):
        with self._lock:
            if not self._closed:
                try:
                    self.release_all()
                finally:
                    with self._reads_lock:
                        self._closed = True
                        self._desktop_host = None
                        if self._reads is not None:
                            self._reads.close()
                    self._capture.close()

    def ensure_ready(self):
        if self._closed:
            raise TargetRuntimeError("bridge_closed", "The capture session is closed.")
        self.target.ensure_available()

    def get_client_rect(self):
        with self._lock:
            self.ensure_ready()
            if self.target.is_minimized():
                if not self._minimized_snapshot:
                    raise TargetRuntimeError("window_not_visible", "Minimized snapshots are disabled.")
                if self._viewport is None:
                    self.capture()
                return self._viewport
            return self.target.get_client_rect()

    def capture(self, rect=None) -> CaptureResult:
        with self._lock, self.target.operation():
            self.ensure_ready()
            if not self.target.is_minimized():
                frame = self._read_frame(rect)
            else:
                if not self._minimized_snapshot:
                    raise TargetRuntimeError("window_not_visible", "Minimized snapshots are disabled.")
                with self.target.render_offscreen():
                    frame = self._read_offscreen(rect)
            self._viewport = frame.window_rect
            return frame

    def _read_offscreen(self, rect):
        # A minimized WGC stream may retain the old desktop preview. Start a
        # fresh session and require a second frame from the same stream.
        self._capture.reset_after_target_recovery()
        first = self._read_frame(rect)
        deadline = monotonic() + 1.0
        while True:
            sleep(0.02)
            frame = self._read_frame(rect)
            if frame.frame_id and first.frame_id and frame.frame_id != first.frame_id:
                if frame.frame_id.rpartition(":")[0] == first.frame_id.rpartition(":")[0]:
                    return replace(frame, quality_flags=[*frame.quality_flags, "offscreen_snapshot"])
                first = frame
            if monotonic() >= deadline:
                raise TargetRuntimeError("bridge_frame_stalled", "No new frame after offscreen restore.")

    def _read_frame(self, rect):
        for _ in range(2):
            frame = self._capture.capture(rect)
            if self.target.get_client_rect() != frame.window_rect:
                raise TargetRuntimeError("bridge_viewport_changed", "Window geometry changed during capture.")
            if not frame.success or frame.image is None or frame.captured_at_monotonic is None:
                raise TargetRuntimeError("bridge_frame_missing", frame.error_message or "Missing WGC frame.")
            age_ms = (monotonic() - frame.captured_at_monotonic) * 1000
            if not frame.stale and age_ms <= self._capture.max_stale_ms:
                return replace(frame, backend="bridge")
        raise TargetRuntimeError("bridge_frame_stale", "WGC frame exceeded max_stale_ms.")

    def get_pixel_color_at(self, x, y):
        return tuple(map(int, self.capture((x, y, 1, 1)).image[0, 0]))

    def self_check(self):
        with self._lock:
            start = monotonic()
            frame = self.capture()
            elapsed_ms = round((monotonic() - start) * 1000, 2)
            self._buttons = None
            capabilities = self.capabilities()
            input_health = capabilities["background_input"]
            return {
                "ok": True,
                "target": self.target.to_summary(),
                "capture": {
                    "ok": True, "backend": "wgc", "frame_id": frame.frame_id,
                    "generation": frame.frame_generation, "size": frame.image_size,
                    "offscreen_snapshot": "offscreen_snapshot" in frame.quality_flags,
                    "elapsed_ms": elapsed_ms,
                },
                "input": {
                    "ok": input_health,
                    "keyboard": ({"ok": True, "backend": "window_message"} if self._keyboard
                                 else {"ok": False, **self._input_error.to_dict()}),
                    "buttons": self._buttons or {"ok": False, "code": "disabled"},
                    "virtual_pointer": self._pointer_health,
                    "camera": self._camera_health,
                    "movement": self._movement_health,
                    "poco_button_guard": self._poco_guard,
                    **({} if input_health else self._input_error.to_dict()),
                },
                "capabilities": capabilities,
            }

    def list_capture_backends(self):
        return {"available": ["bridge"], "enabled": ["bridge"], "default": "bridge", "configured": True}

    def set_capture_backend(self, backend):
        if backend != "bridge":
            raise TargetRuntimeError("backend_runtime_switch_unsupported", "Only bridge capture is available.")

    def capabilities(self):
        with self._lock:
            if self._closed:
                raise TargetRuntimeError("bridge_closed", "The capture session is closed.")
            if self._buttons_enabled and self._buttons is None:
                self._buttons = probe_buttons(self.target)
            buttons = bool(self._buttons and self._buttons["ok"])
            if self._use_virtual_pointer:
                self._pointer_health = virtual_pointer.probe_service(self.target)
            if self._camera_enabled or self._movement_enabled:
                channel = background_camera.probe_service(self.target)
                if self._camera_enabled:
                    self._camera_health = channel
                if self._movement_enabled:
                    self._movement_health = channel if self._keyboard else {"ok": False, **self._input_error.to_dict()}
            pointer = self._pointer_health["ok"]
            camera = self._camera_health["ok"]
            return {
                "absolute_pointer": pointer, "atomic_drag": pointer, "relative_look": camera, "text_input": False,
                "character_movement": self._movement_health["ok"],
                "accessible_button": buttons, "keyboard": self._keyboard is not None,
                "background_input": self._keyboard is not None or buttons or pointer or camera,
            }

    def click(self, x=None, y=None, *, button="left", clicks=1, interval=None):
        if self._use_virtual_pointer:
            if type(clicks) is not int or clicks != 1:
                raise TargetRuntimeError("input_capability_unsupported", "Only single clicks are supported.")
            return self.pointer(virtual_pointer.PointerGesture("click", x, y, button=button))
        return self.accessible_click(x, y, button=button, clicks=clicks)

    def accessible_click(self, x, y, *, button="left", clicks=1):
        if not self._buttons_enabled or button != "left" or clicks != 1 or x is None or y is None:
            raise TargetRuntimeError("input_capability_unsupported", "Expected one left button action at (x,y).")
        with self._lock, self.target.operation():
            self.ensure_ready()
            invoke_button(self.target, x, y, poco_guard=self._poco_guard)

    def move_to(self, x, y, *, duration=None):
        if not self._use_virtual_pointer:
            self._unsupported()
        # A move is a single hover at the destination. Only drag has a travel time.
        return self.pointer(virtual_pointer.PointerGesture("move", x, y))

    def atomic_drag(self, start_x, start_y, end_x, end_y, *, button="left", duration=None,
                    hold_before_release_sec=0.0):
        if not self._use_virtual_pointer or hold_before_release_sec != 0:
            self._unsupported()
        if duration is None:
            duration = .3
        if type(duration) not in (int, float) or not isfinite(duration) or not .016 <= duration <= 10:
            raise TargetRuntimeError("pointer_invalid", "Drag duration must be between 0.016 and 10 seconds.")
        return self.pointer(virtual_pointer.PointerGesture(
            "drag", start_x, start_y, end_x, end_y, button=button, duration_ms=round(duration * 1000)))

    def pointer(self, gesture: virtual_pointer.PointerGesture, *, expected_size=None, background_only=False):
        with self._lock, self.target.operation():
            self.ensure_ready()
            return virtual_pointer.perform(
                self.target, lambda: self._read_frame(None), gesture,
                expected_size=expected_size, background_only=background_only,
            )

    def read_service(self, *, desktop_pid=None):
        """One passive data owner for cooperating modules, separate from the input lock."""
        from .live_reads import open_reads
        with self._reads_lock:
            if self._closed:
                raise TargetRuntimeError("bridge_closed", "The sampling session is closed.")
            if self._reads is None or self._reads.closed:
                self._reads = open_reads(self.target.binding.pid, target=self.target, closed=lambda: self._closed,
                                         desktop_pid=desktop_pid)
            elif desktop_pid is not None and self._reads.source.desktop_pid != desktop_pid:
                raise TargetRuntimeError("read_host_changed", "Close the earlier read session first.")
            return self._reads

    def connect_host(self, desktop_pid):
        """Explicitly bind both channels. Binding never starts a game or submits a control."""
        from .desktop_session import DesktopHost
        if type(desktop_pid) is not int or desktop_pid <= 0:
            raise ValueError("A desktop host PID is required.")
        with self._lock, self._reads_lock:
            self.ensure_ready()
            self._keys()
            previous = self._reads
            reads = self.read_service(desktop_pid=desktop_pid)
            try:
                host = DesktopHost(reads)
                status = host.verify()
            except BaseException:
                if previous is not reads:
                    reads.close()
                    self._reads = None
                raise
            self._desktop_host = host
            return status

    @contextmanager
    def desktop_controls(self):
        """One bounded owner. A lost acknowledgement never falls back to an earlier channel."""
        with self._lock:
            self.ensure_ready()
            self._keys()
            if self._desktop_host is None or not self._movement_enabled or not self._camera_enabled:
                raise TargetRuntimeError("desktop_input_unavailable", "Read/write host or controls unavailable.")
            with self._desktop_host.exclusive(self.target) as writer:
                yield writer

    def motion_sampler(self, *, timeout_ms=250, interaction=False):
        """Direct telemetry without capture, activation or the input operation mutex."""
        if self._closed:
            raise TargetRuntimeError("bridge_closed", "The capture session is closed.")
        reader = MotionReader(self.target.binding.pid, target=self.target, timeout_ms=timeout_ms,
                              closed=lambda: self._closed, interaction=interaction)
        reader.desktop_host = self._desktop_host
        return MotionSampler(reader)

    def interaction_state(self, *, timeout_ms=250):
        """One passive interaction read. Use motion_sampler(interaction=True) for a stream."""
        return self.motion_sampler(timeout_ms=timeout_ms, interaction=True).sample()["interaction"]

    def drive_character(self, policy, *, duration_ms, hz=20, restore_gait=True, record=True, interaction=False,
                        capture_handoff=False, on_handoff=None, resume_sampler=None, forward_axis=False,
                        observation_slots=None, public_host_pid=None):
        """Run a drive. Device handoffs retain the active sampler after input cleanup."""
        if not self._movement_enabled:
            self._unsupported()
        validate_run(duration_ms, hz, restore_gait, record)
        if type(forward_axis) is not bool:
            raise TargetRuntimeError("drive_invalid", "Expected a boolean forward-axis mode.")
        if capture_handoff and not interaction:
            raise TargetRuntimeError("drive_invalid", "Special handoff requires direct interaction observations.")
        if on_handoff is not None and (not capture_handoff or not callable(on_handoff)):
            raise TargetRuntimeError("drive_invalid", "Expected a sampler callback on a handoff drive.")
        if not callable(policy):
            raise TargetRuntimeError("drive_invalid", "Expected a feedback policy.")
        with self._lock, self.target.operation(), background_movement.stop_channel(self.target) as stop:
            self.ensure_ready()
            if public_host_pid is None:
                transport = nullcontext(WindowDrive(self, stop, hz=hz, interaction=interaction or resume_sampler is not None,
                                                    forward_axis=forward_axis))
            else:
                if not forward_axis or interaction or resume_sampler is not None or not self._camera_enabled:
                    self._unsupported()
                from .public_walk import public_drive
                transport = public_drive(self, stop, public_host_pid, hz)
            with transport as io:
                controller = DriveController(io, observation_slots=observation_slots)
                result = controller.run(policy, duration_ms=duration_ms, hz=hz, restore_gait=restore_gait, record=record,
                                        capture_handoff=capture_handoff, resume_sampler=resume_sampler)
                if on_handoff and result.get("handoff") is not None:
                    on_handoff(io.sampler)
                if public_host_pid is not None:
                    result["public_input"] = dict(io.public_input)
                return {**result, "pid": io.pid}

    def steer_ground(self, goal, *, timeout_ms=10000, allow_sprint=False, record=True):
        """One short unobstructed leg. Read position_ok separately from transport success."""
        from .ground_pilot import GroundPilot
        controller = GroundPilot(goal, allow_sprint=allow_sprint)
        result = self.drive_character(controller, duration_ms=timeout_ms, hz=20, record=record)
        return {**result, **controller.report(result["after"], result["stationary"])}

    def follow_ground_path(self, path, *, policy=None, on_arrival=None, timeout_ms=60000,
                           allow_sprint=True, steer_camera=True, record=True, public_host_pid=None):
        """Use the fixed walker by default. public_host_pid binds both motion reads and controls."""
        from .path_follower import GroundPathFollower
        from .route_follower import RouteFollower
        validate_run(timeout_ms, 20, True, record)
        if policy is None and steer_camera is True:
            if not self._camera_enabled:
                self._unsupported()
            follower = RouteFollower(path, on_arrival=on_arrival, allow_sprint=allow_sprint)
        else:
            if getattr(path, "has_aim", False):
                raise TargetRuntimeError("follow_invalid", "Terminal aiming requires forward camera steering.")
            follower = GroundPathFollower(path, policy=policy, on_arrival=on_arrival,
                                          allow_sprint=allow_sprint, steer_camera=steer_camera)
        transport = {} if public_host_pid is None else {"public_host_pid": public_host_pid}
        result = self.drive_character(follower, duration_ms=timeout_ms, hz=20, record=record,
                                      forward_axis=policy is None and steer_camera is True, **transport)
        return {**result, **follower.report(result["after"], result["stationary"])}

    def fast_travel_points(self, planner=None):
        """Read main-world pin unlocks, optionally checking the floor at each spawn. No map input."""
        from .fast_travel_input import status
        with self._lock:
            return status(self, planner)

    def fast_travel(self, planner, point_id, *, timeout_ms=60000, on_event=None):
        """Use a specific unlocked main-world pin, then verify the actual landing."""
        from .device_travel import DeviceTravel
        if not self._movement_enabled or not self._camera_enabled:
            self._unsupported()
        with self._lock, self.target.operation(), background_movement.stop_channel(self.target) as stop:
            self.ensure_ready()
            guard = WindowDrive(self, stop, hz=20)
            trip = DeviceTravel(self, planner, check=guard.check, check_keys=guard.check_manual_keys,
                                timeout_ms=timeout_ms, on_event=on_event)
            return trip.to_pin(point_id)

    def navigate(self, planner, goal_cm, *, devices=(), hook_map=None, mode="observed", max_transfers=1,
                 timeout_ms=120000, record=True, on_event=None, actor=None, link_ids=None, trial=None, via_devices=None,
                 fast_travel=True, local_avoidance=True, guide_tips=False, on_combat=None, on_arrived=None,
                 intermediate=False, auto_combat=False, public_host_pid=None, traffic_output_dir=None,
                 arrival=None):
        """Navigate from live feet. Use fast_travel=False for a ground-only trip without devices.

        Both optional callbacks run synchronously on the session owner thread.
        on_combat(event) is called only for a released ordinary walk. Return
        True after combat has ended and your inputs are released to request
        a fresh ground check and resume within the original timeout. Otherwise
        navigation_combat propagates. Leave the active planner with this trip.
        on_arrived(receipt) runs once after final stop and floor confirmation.
        Callback failures propagate and are never retried by the trip.
        Set intermediate=True only for a route split with another walk to follow.
        auto_combat=True (or SoloOptions) handles a ground encounter on this
        session, then resumes the original goal. It excludes on_combat.
        For the public PC host, set public_host_pid and fast_travel=False.
        This binds ground controls, position, and traffic to the same host.
        Public auto_combat requires input.tap and keeps the same session.
        Optional traffic_output_dir stores diagnostic observations for replay.
        arrival accepts Arrival.exact() (default), Arrival.radius(cm, ...) or
        Arrival.condition(predicate). The goal remains a route hint for all
        three. A live match brakes, a verified stationary match completes.
        """
        from .arrival import Arrival
        from .device_travel import DeviceTravel
        if arrival is not None and not isinstance(arrival, Arrival):
            raise ValueError("Expected an Arrival policy.")
        if not self._movement_enabled or not self._camera_enabled:
            self._unsupported()
        with self._lock, self.target.operation(), background_movement.stop_channel(self.target) as stop:
            self.ensure_ready()
            if public_host_pid is None:
                if traffic_output_dir is not None:
                    raise ValueError("Public traffic records need a bound host.")
                transport = nullcontext(WindowDrive(self, stop, hz=20))
            else:
                if (type(public_host_pid) is not int or public_host_pid <= 0 or devices or fast_travel
                        or trial is not None or via_devices or guide_tips):
                    raise ValueError("The public ground trip requires fast_travel=False and no device actions.")
                from .navigation_combat import combat_options
                from .public_navigation import PublicGroundSession
                from .public_walk import public_drive
                combat_options(auto_combat, on_combat)
                transport = public_drive(self, stop, public_host_pid, 20)
            with transport as guard:
                if public_host_pid is not None and auto_combat:
                    from .combat.public_attack import require_combat_actions
                    require_combat_actions(guard.host, auto_combat)
                owner = self if public_host_pid is None else PublicGroundSession(
                    self, guard, traffic_output_dir=traffic_output_dir)
                return DeviceTravel(owner, planner, check=guard.check, devices=devices, hook_map=hook_map,
                                    mode=mode, max_transfers=max_transfers, timeout_ms=timeout_ms,
                                    record=record, on_event=on_event, actor=actor, link_ids=link_ids,
                                    check_keys=guard.check_manual_keys, fast_travel=fast_travel,
                                    local_avoidance=local_avoidance, guide_tips=guide_tips,
                                    on_combat=on_combat, on_arrived=on_arrived, intermediate=intermediate,
                                    auto_combat=auto_combat, arrival=arrival).run(
                                        goal_cm, trial=trial, via_devices=via_devices)

    def navigate_device(self, planner, kind, *, setup_id=None, direction=None, mode="observed",
                        goal_cm=None, max_walk_cm=25000, hook_map=None, timeout_ms=120000,
                        record=True, on_event=None, actor=None):
        """Use a reachable device once. Turn only to acquire a missing prompt, then walk on if requested."""
        return self.navigate(planner, goal_cm, devices=[kind], mode=mode, max_transfers=1,
                             hook_map=hook_map, timeout_ms=timeout_ms, record=record,
                             on_event=on_event, actor=actor,
                             trial=dict(setup_id=setup_id, direction=direction, max_walk_cm=max_walk_cm))

    def move_character(self, move: Move, *, auto_release_alt=True, include_samples=False, motion_sampler=None):
        if not self._movement_enabled:
            self._unsupported()
        if not isinstance(move, Move) or type(auto_release_alt) is not bool or type(include_samples) is not bool:
            raise TargetRuntimeError("movement_invalid", "Expected a Move and boolean options.")
        if (move.yaw or move.pitch) and not self._camera_enabled:
            self._unsupported()
        if motion_sampler is not None and (not isinstance(motion_sampler, MotionSampler)
                                           or motion_sampler.reader.pid != self.target.binding.pid):
            raise TargetRuntimeError("motion_target_changed", "Sampler is not bound to this game.")
        with self._lock, self.target.operation(), background_movement.stop_channel(self.target) as stop:
            self._keys()
            io = background_movement.BackgroundMovement(self, auto_release_alt=auto_release_alt,
                                                       stop_event=stop, motion_sampler=motion_sampler)
            if self._desktop_host is None:
                result = MovementController(io).run(move, include_samples=include_samples)
            else:
                with self._desktop_host.writer(io.pid, io.world.service["generation"]) as writer:
                    io.bind_writer(writer)
                    result = MovementController(io).run(move, include_samples=include_samples)
                    result["transport"] = "desktop_v1"
            io.check()
            return {**result, "pid": io.pid, "background": True, "system_input": False,
                    "alt_released": io.world.alt_released}

    def stop_character(self):
        if not self._movement_enabled:
            self._unsupported()
        if self._closed:
            raise TargetRuntimeError("bridge_closed", "The capture session is closed.")
        signalled = background_movement.signal_stop(self.target)
        with self._lock, self.target.operation():
            self.ensure_ready()
            return background_movement.confirm_stop(self, signalled)

    def set_gait(self, gait, *, auto_release_alt=True):
        if not self._movement_enabled:
            self._unsupported()
        if gait not in ("walk", "run") or type(auto_release_alt) is not bool:
            raise TargetRuntimeError("movement_invalid", "Expected walk or run and a boolean option.")
        with self._lock, self.target.operation():
            self._keys()
            io = background_movement.BackgroundMovement(self, auto_release_alt=auto_release_alt)
            if self._desktop_host is None:
                actual = io.set_gait(gait)
            else:
                with self._desktop_host.writer(io.pid, io.world.service["generation"]) as writer:
                    io.bind_writer(writer)
                    actual = io.set_gait(gait)
            return {"pid": io.pid, "gait": actual, "verified": True,
                    "background": True, "system_input": False}

    def _camera_operation(self, goal=None, *, auto_release_alt=True, **hold):
        if not self._camera_enabled:
            self._unsupported()
        if type(auto_release_alt) is not bool:
            raise TargetRuntimeError("camera_request_invalid", "auto_release_alt must be a boolean.")
        with self._lock, self.target.operation():
            self.ensure_ready()
            camera = background_camera.BackgroundCamera(self, auto_release_alt=auto_release_alt)
            if self._desktop_host is not None:
                with self._desktop_host.writer(camera.pid, camera.service["generation"]) as writer:
                    camera.desktop_writer = writer
                    result = camera.execute(goal, **hold)
                    return {**result, "transport": "desktop_v1"}
            return camera.execute(goal, **hold)

    def turn_camera(self, goal: Turn, *, auto_release_alt=True):
        if not isinstance(goal, Turn):
            raise TargetRuntimeError("camera_request_invalid", "Expected a camera turn request.")
        return self._camera_operation(goal, auto_release_alt=auto_release_alt)

    def look_delta(self, dx, dy):
        if not self._camera_enabled:
            self._unsupported()
        if type(dx) is not int or type(dy) is not int:
            raise TargetRuntimeError("look_delta_invalid", "Expected integer look deltas.")
        # One logical unit is a degree here. Aura's positive Y points down.
        return self.turn_camera(Turn(yaw=dx * self._look.scale_x,
                                     pitch=dy * self._look.scale_y * (1 if self._look.invert_y else -1)))

    def look_hold(self, vx, vy, *, duration_ms, tick_ms=None):
        if not self._camera_enabled:
            self._unsupported()
        tick = self._look.tick_ms if tick_ms is None else tick_ms
        validate_hold(vy, vx, duration_ms, tick)
        return self._camera_operation(pitch=vy if self._look.invert_y else -vy, yaw=vx,
                                      duration_ms=duration_ms, tick_ms=tick)

    def _keys(self):
        self.ensure_ready()
        if self._keyboard is None:
            raise self._input_error
        return self._keyboard

    def press_key(self, key, presses=1, interval=None):
        with self._lock, self.target.operation():
            if self._desktop_host is not None and isinstance(key, str) and key.lower() == "f":
                self._keys()
                if type(presses) is not int or presses != 1:
                    raise TargetRuntimeError("drive_invalid", "Interaction requires one fresh decision per press.")
                with self._desktop_host.writer(self.target.binding.pid,
                                               self._desktop_host.identity.generation) as writer:
                    writer.tap("interact")
                return
            self._keys().press_key(key, presses, interval)

    def tap_gamepad(self, button, *, allow_system_gamepad=False):
        with self._lock, self.target.operation():
            self.ensure_ready()
            return tap_gamepad(self.target, self._gamepad_frame, button,
                               allow_system_gamepad=allow_system_gamepad)

    @contextmanager
    def gamepad(self, *, allow_system_gamepad=False):
        with self._lock, self.target.operation():
            self.ensure_ready()
            with gamepad_controls(self.target, self._gamepad_frame,
                                  allow_system_gamepad=allow_system_gamepad) as buttons:
                yield buttons

    def _gamepad_frame(self):
        # Never restore a minimized game during input, even when the separate
        # minimized snapshot option is enabled for standalone screenshots.
        self.ensure_ready()
        self.target.ensure_valid()
        return self._read_frame(None)

    def key_down(self, key):
        with self._lock, self.target.operation():
            self._keys().key_down(key)

    def key_up(self, key):
        with self._lock:
            if self._keyboard:
                self._keyboard.key_up(key)

    def release_all(self):
        with self._lock:
            if self._keyboard:
                return self._keyboard.release_all()

    def _unsupported(self, *args, **kwargs):
        raise TargetRuntimeError("input_capability_unsupported", "No system pointer or keyboard fallback.")

    focus = focus_with_input = test_focus_activation = _unsupported
    move_relative = mouse_down = mouse_up = drag_to = scroll = _unsupported
    type_text = _unsupported
