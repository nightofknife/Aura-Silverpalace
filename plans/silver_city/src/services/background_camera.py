"""Feedback camera transport for a visible, unfocused Silver Palace window."""
from math import isfinite
from time import monotonic, sleep

import pywintypes
import win32api
import win32con
import win32gui
import win32process

from packages.aura_core.scheduler.operation_scope import current_operation_scope
from packages.aura_core.scheduler.run_control import InputNotSent
from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import bridge_io
from .camera_controller import CameraController, Pose
from .drive_look import look_profile, valid_look
from .camera_hud import world_hud
from .info_hook_backend import HookInfoController


def _background(target, *, check_cancel=None):
    target.ensure_valid()
    pid = target.binding.pid
    if type(pid) is not int or pid <= 0:
        raise TargetRuntimeError("camera_target_invalid", "No bound game process.")
    if target.is_minimized():
        raise TargetRuntimeError("window_not_visible", "Camera input requires an unminimized game.")
    try:
        hwnd = win32gui.GetForegroundWindow()
        # A window transition can briefly have no foreground HWND. Only an
        # active drive with a cancellation check may wait for a fresh reading.
        # No input may be dispatched on the strength of a previous HWND.
        if not hwnd and check_cancel is not None:
            deadline = monotonic() + .040
            while not hwnd and monotonic() < deadline:
                sleep(.002)
                check_cancel()
                if monotonic() >= deadline:
                    break
                target.ensure_valid()
                if target.binding.pid != pid or target.is_minimized():
                    raise TargetRuntimeError("motion_target_changed", "Game changed while verifying focus.")
                hwnd = win32gui.GetForegroundWindow()
        owner = win32process.GetWindowThreadProcessId(hwnd)[1] if hwnd else None
    except pywintypes.error as exc:
        raise TargetRuntimeError("bridge_foreground_conflict", "Could not verify foreground window.") from exc
    if not owner or hwnd == target.hwnd or owner == pid:
        raise TargetRuntimeError("bridge_foreground_conflict", "Camera input requires the game in the background.")
    return pid


def _status(pid):
    result = bridge_io.exchange(pid, b"STATUS\n", operation="status", kind="camera", timeout_ms=600, mutating=False)
    payload = result.get("payload") or {}
    if (result.get("ok") is not True or result.get("pid") != pid or not isinstance(payload, dict)
            or payload.get("id") != "silver_city" or type(payload.get("capabilities")) is not int
            or not payload["capabilities"] & 2):
        raise TargetRuntimeError("camera_incompatible", "The bound service does not support camera input.")
    return {"ok": True, "pid": pid, "build": payload.get("build"), "generation": result.get("generation")}


def probe_service(target):
    """A status report is independent of whether a particular HUD allows rotation."""
    try:
        return _status(_background(target))
    except TargetRuntimeError as exc:
        return {"ok": False, **exc.to_dict()}


def _read_pose(pid, line):
    return bridge_io.exchange(pid, (line + "\n").encode("utf-8"), operation="pose", kind="camera",
                              timeout_ms=1100, mutating=False)


def _look(pid, pitch, yaw):
    if not all(isfinite(v) and abs(v) <= 1 for v in (pitch, yaw)):
        raise TargetRuntimeError("camera_request_invalid", "Invalid camera axes.")
    # Normal layer. Do not use the combined CLEAR command, which also affects movement.
    data = f"LOOK {pitch:.8f} {yaw:.8f} 0 800\n".encode("ascii")
    reply = bridge_io.exchange(pid, data, operation="look", kind="camera", timeout_ms=1100, mutating=True)
    if reply.get("ok") is not True or reply.get("command") != "look":
        raise TargetRuntimeError("input_result_unknown", "Camera input was not acknowledged.",
                                 {"reason": reply.get("reason", "invalid_reply")})


# Same input receiver and non-override layer as native/tab_hook/src/input_script.hpp.
# Each call takes two normalized values. Never accumulate a backlog or retry
# after an ambiguous response, even if only part of the group was applied.
_CONTINUOUS_LOOK = """
local sp = rawget(_G, "_SP")
if type(sp) ~= "table" or not sp.ModuleManager then return "unavailable" end
local system = sp.ModuleManager:GetSubModule("InputSystem")
if not system or type(system.SimulateLookInput) ~= "function" then return "unavailable" end
for i = 1, %d do system:SimulateLookInput(%.8f, %.8f, false) end
return "look_applied"
""".replace("\n", " ").strip()


def _drive_look(pid, pitch, yaw, *, hz):
    """One rate-adjusted look command. Absolute camera turns keep their original gain."""
    if not valid_look(pitch) or not valid_look(yaw):
        raise TargetRuntimeError("camera_request_invalid", "Expected look axes in steps of 0.01.")
    if not (pitch or yaw):
        # Explicit zero is also used during interrupted input cleanup.
        return _look(pid, 0, 0)
    profile = look_profile(hz)
    scale = profile["scale"]
    source = _CONTINUOUS_LOOK % (profile["calls"], pitch * scale, yaw * scale)
    reply = bridge_io.exchange(
        pid, ("E 120 " + source + "\n").encode("ascii"),
        operation="look", kind="camera", timeout_ms=250, mutating=True,
    )
    if reply.get("ok") is not True or reply.get("result") != "look_applied":
        raise TargetRuntimeError(
            "input_result_unknown", "Continuous camera input was not acknowledged.",
            {"reason": reply.get("reason") or reply.get("result") or "invalid_reply"},
        )


class BackgroundCamera:
    """Session lock and window mutex are held by SilverCitySession for this operation."""

    def __init__(self, session, *, auto_release_alt=True):
        self.session = session
        self.target = session.target
        self.pid = _background(self.target)
        self.viewport = self.target.get_client_rect_screen()
        self.service = _status(self.pid)
        self.desktop_writer = None
        self.info = HookInfoController(pid=self.pid, timeout_ms=800, request=_read_pose)
        self.alt_released = False
        self.scope = current_operation_scope()
        self.next_screen_check = float("inf")
        self.initial_hud = self._hud()
        if self.initial_hud == "expanded":
            if auto_release_alt is not True or win32api.GetAsyncKeyState(win32con.VK_MENU) & 0x8000:
                raise TargetRuntimeError("camera_alt_active", "The HUD shortcut bar is expanded.")
            # A focus change may leave the game in its Alt interaction state.
            # One paired tap to the bound window only, never to the desktop.
            self.check()
            session.press_key("alt")
            self.alt_released = True
            self.wait(.16)
            deadline = monotonic() + .8
            while self._hud() != "compact":
                if monotonic() >= deadline:
                    raise TargetRuntimeError("camera_alt_active", "Could not confirm the collapsed HUD.")
                self.wait(.05)
        elif self.initial_hud != "compact":
            raise TargetRuntimeError("camera_world_unconfirmed", "World keyboard HUD not detected.")
        self.next_screen_check = monotonic() + .35

    def world_frame(self):
        frame = self.session._read_frame(None)
        if not frame.frame_id or frame.image_size != self.target.get_client_rect()[2:]:
            raise TargetRuntimeError("bridge_frame_missing", "Expected a fresh full client frame.")
        return frame

    def _hud(self):
        return world_hud(self.world_frame().image)

    def _check_target(self):
        if self.scope is not None:
            self.scope.checkpoint()
            control = self.scope.run_control
            if control is not None:
                try:
                    control.validate_input(self.scope.input_epoch)
                except InputNotSent as exc:
                    # A relative turn may already have partially run. Do not
                    # let the scheduler replay it as an unissued input.
                    raise TargetRuntimeError("camera_interrupted", "Camera turn interrupted by pause.") from exc
        if _background(self.target) != self.pid or self.target.get_client_rect_screen() != self.viewport:
            raise TargetRuntimeError("camera_target_changed", "The camera target or window geometry changed.")

    def check(self):
        self._check_target()
        if monotonic() >= self.next_screen_check:
            self.check_state()

    def check_state(self):
        if _status(self.pid) != self.service:
            raise TargetRuntimeError("camera_service_changed", "The camera service changed during the turn.")
        if self._hud() != "compact":
            raise TargetRuntimeError("camera_world_unconfirmed", "World HUD changed during the turn.")
        # A user may have focused the game during a blocking status or WGC read.
        self._check_target()
        self.next_screen_check = monotonic() + .35

    def wait(self, seconds):
        end = monotonic() + seconds
        while True:
            self.check()
            remaining = end - monotonic()
            if remaining <= 0:
                return
            sleep(min(.025, remaining))

    def pose(self, *, include_feet=False):
        requested = ["camera_rotation", "character_location", "character_rotation"]
        if include_feet:
            requested.append("feet_location")
        data = self.info.pose(requested)
        if data.get("ok") is not True or data.get("target_pid") != self.pid:
            raise TargetRuntimeError("camera_pose_unavailable", "Camera pose unavailable.",
                                     {"reason": data.get("reason")})
        try:
            fields = data["fields"]
            pitch, yaw, _ = fields["camera_rotation"]["values"]
            feet = tuple(fields["feet_location"]["values"]) if include_feet else None
            return Pose(pitch, yaw, tuple(fields["character_location"]["values"]),
                        fields["character_rotation"]["values"][1], feet)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise TargetRuntimeError("camera_pose_invalid", "Missing camera or character pose.") from exc

    def look(self, pitch, yaw):
        if self.desktop_writer is None:
            _look(self.pid, pitch, yaw)
        else:
            self.desktop_writer.drive(pitch=pitch, yaw=yaw)

    def stop(self):
        try:
            # Cleanup stays legal after cancellation, but must never rebind.
            self.target.ensure_alive()
            if self.target.binding.pid != self.pid:
                raise TargetRuntimeError("camera_target_changed", "Camera process changed.")
            if self.desktop_writer is None:
                _look(self.pid, 0, 0)
            elif self.desktop_writer.stop().get("active") is not False:
                raise TargetRuntimeError("camera_stop_unknown", "Camera release not confirmed.")
        except Exception as exc:
            raise TargetRuntimeError("camera_stop_unknown", "Could not confirm neutral look input.",
                                     {"cause": getattr(exc, "code", str(exc))}) from exc

    def execute(self, goal=None, **hold):
        controller = CameraController(self)
        result = controller.turn(goal) if goal is not None else controller.hold(**hold)
        self.check()
        self.check_state()
        return {**result, "initial_hud": self.initial_hud, "alt_released": self.alt_released,
                "pid": self.pid, "background": True, "system_input": False}
