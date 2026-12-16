"""Window-bound character movement. All keyboard messages target the game only."""
from contextlib import contextmanager
from time import monotonic

import pywintypes
import win32event
import winerror

from ....aura_base.src.platform.contracts import TargetRuntimeError
from .background_camera import BackgroundCamera
from .movement_controller import MovementController
from .movement_transport import TimedMovement, move_axes, release_sprint
from .walk_mode import request_gait


def _event_name(target):
    return f"Local\\Aura.SilverCity.MotionStop.{target.binding.pid}.{target.hwnd}"


@contextmanager
def stop_channel(target):
    # The caller owns the game window mutex, so there can only be one listener.
    event = win32event.CreateEvent(None, True, False, _event_name(target))
    try:
        yield event
    finally:
        event.Close()


def signal_stop(target):
    """Allow a second session to interrupt before it waits for the window mutex."""
    target.ensure_alive()
    try:
        event = win32event.OpenEvent(win32event.EVENT_MODIFY_STATE, False, _event_name(target))
    except pywintypes.error as exc:
        if exc.winerror == winerror.ERROR_FILE_NOT_FOUND:
            return False
        raise TargetRuntimeError("movement_stop_unknown", "Cannot contact the active movement.") from exc
    try:
        win32event.SetEvent(event)
        return True
    finally:
        event.Close()


def confirm_stop(session, interrupted):
    """The caller has waited for any active movement's cleanup to finish."""
    world = BackgroundCamera(session, auto_release_alt=False)
    world.check()
    move_axes(world.pid, 0, 0)
    observer = MovementController(BackgroundMovement(session, world=world))
    stopped = observer.wait_for_stop()
    return {"pid": world.pid, "interrupted": interrupted, "after": stopped.summary(),
            "stationary": True, "verified": True, "background": True, "system_input": False}


class BackgroundMovement:
    """Shares the camera's window, generation, HUD, pose and cancellation checks."""

    def __init__(self, session, *, auto_release_alt=True, stop_event=None, world=None, motion_sampler=None):
        self.session = session
        self.world = world or BackgroundCamera(session, auto_release_alt=auto_release_alt)
        self.pid = self.world.pid
        self.axes = TimedMovement(self.world.target, self.pid, session._keys())
        self.stop_event = stop_event
        self.motion_sampler = motion_sampler

    def check(self):
        self.axes.check()
        if (self.stop_event is not None and
                win32event.WaitForSingleObject(self.stop_event, 0) == win32event.WAIT_OBJECT_0):
            raise TargetRuntimeError("movement_interrupted", "Movement was explicitly stopped.")
        self.world.check()
        self.axes.refresh()

    def wait(self, seconds):
        self.world.wait(seconds)
        self.check()

    def pose(self):
        if self.motion_sampler is not None:
            return self.motion_sampler.movement_pose(self.pid)
        return self.world.pose(include_feet=True)

    def look(self, pitch, yaw):
        self.world.look(pitch, yaw)

    def stop_look(self):
        self.world.stop()

    def release_sprint(self):
        self.check()
        self.world.check_state()
        release_sprint(self.pid)

    def key_down(self, key):
        self.check()
        self.session.key_down(key)

    def key_up(self, key):
        self.session.key_up(key)

    def gait(self, expected=None):
        sampler = self.motion_sampler or self.session.motion_sampler()
        deadline = monotonic() + (.8 if expected is None else 1.3)
        previous = game_time = None
        while monotonic() < deadline:
            self.check()
            state = sampler.control_sample(self.pid)
            sample = state["sample"]
            if (state["quality"] == "invalid" or sample["reset"] or sample["read_ms"] > 150
                    or (state["control"] or {}).get("can_move") is not True):
                raise TargetRuntimeError("movement_gait_unknown", "Lost game control during gait check.", sample)
            gait = (state["support"] or {}).get("gait")
            time = sample.get("game_time_s")
            if (gait in ("walk", "run") and gait == previous and (expected is None or gait == expected)
                    and game_time is not None and time is not None and time > game_time):
                self.check()
                return gait
            previous, game_time = gait, time
            self.wait(.045)
        raise TargetRuntimeError("movement_gait_unknown", "Could not confirm the player's ground speed limits.",
                                 {"expected": expected, "observed": previous})

    def set_gait(self, requested):
        if requested not in ("walk", "run"):
            raise TargetRuntimeError("movement_invalid", "Expected walk or run.")
        current = self.gait()
        if current != requested:
            self.check()
            request_gait(self.pid, requested)
            return self.gait(requested)
        return current
