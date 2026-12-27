"""Read one bound game's local-player telemetry. No input or service changes."""
from __future__ import annotations

from math import dist
from time import monotonic

from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import bridge_io
from .camera_controller import Pose
from .info_hook_backend import HookInfoController
from .tab_hook_backend import find_game_pids


REQUIRED_FIELDS = ("character_location", "feet_location", "character_rotation", "camera_rotation")
FIELDS = (*REQUIRED_FIELDS, "camera_location")


def align_pose(pose, raw):
    """Validate identity with a second anchor if the role centre lags the actual body."""
    center = raw.get("center")
    if center is None:
        return pose
    raw["center_delta_cm"] = round(dist(center, pose.location), 4)
    if raw.get("local_pawn") is not True or raw.get("player_controlled") is not True:
        return pose
    # Compare against the actual foot query. A live capsule dimension is an
    # identity cross-check, never a hard-coded substitute for the foot position.
    reference = raw.get("body_feet")
    if reference is None and "half_height" in raw:
        reference = (center[0], center[1], center[2] - raw["half_height"])
    if reference is not None:
        raw["feet_delta_cm"] = round(dist(reference, pose.feet), 4)
        if raw["feet_delta_cm"] <= 3:
            raw["aligned"] = True
            return Pose(pose.pitch, pose.yaw, center, raw.get("body_yaw", pose.character_yaw), pose.feet)
    return pose


def unpack_pose(result):
    """Keep the ordinary pose fields usable if optional sensors are absent."""
    if result.get("ok") is not True:
        raise TargetRuntimeError("motion_read_failed", "Game did not report a pose.",
                                 {"reason": result.get("reason")})
    try:
        fields = result["fields"]
        if any(fields[k].get("available") is not True for k in REQUIRED_FIELDS):
            raise ValueError("Unavailable pose field")
        pitch, yaw, _ = fields["camera_rotation"]["values"]
        _, heading, _ = fields["character_rotation"]["values"]
        return Pose(pitch, yaw, tuple(fields["character_location"]["values"]), heading,
                    tuple(fields["feet_location"]["values"]))
    except (TypeError, KeyError, ValueError, AttributeError) as exc:
        raise TargetRuntimeError("motion_missing_pose", "Missing player or camera pose.") from exc


class MotionReader:
    """The PID is resolved once. A disconnected stream never selects another client."""

    def __init__(self, pid=None, *, target=None, timeout_ms=250, closed=None, interaction=False):
        if type(interaction) is not bool:
            raise TargetRuntimeError("motion_invalid", "Expected a boolean interaction option.")
        self.interaction = interaction
        self.desktop_host = None
        if pid is None:
            pids = find_game_pids()
            if len(pids) != 1:
                code = "target_ambiguous" if pids else "target_not_running"
                raise TargetRuntimeError(code, "Expected one Silver Palace game client.")
            pid = pids[0]
        if type(pid) is not int or pid <= 0 or type(timeout_ms) is not int or not 100 <= timeout_ms <= 2000:
            raise TargetRuntimeError("motion_invalid", "Invalid sampling PID or timeout.")
        self.pid = pid
        self.target = target
        self.closed = closed
        self.generation = None
        self._next_status = 0.
        self._timeout_ms = timeout_ms
        self._info = HookInfoController(pid=pid, timeout_ms=timeout_ms, request=self._request)

    def _request(self, pid, line):
        reply = bridge_io.exchange(pid, (line + "\n").encode("utf8"), operation="motion_pose", kind="motion",
                                   timeout_ms=self._timeout_ms + 100, mutating=False)
        if self.interaction and (reply.get("pid", pid) != pid
                                 or reply.get("generation", self.generation) != self.generation):
            self._next_status = 0.
            raise TargetRuntimeError("motion_target_changed", "Motion observation came from another session.")
        return reply

    def prepare(self):
        if self.closed is not None and self.closed():
            raise TargetRuntimeError("bridge_closed", "The sampling session is closed.")
        if self.target is not None:
            self.target.ensure_alive()
            if self.target.binding.pid != self.pid:
                raise TargetRuntimeError("motion_target_changed", "Game binding changed.")
        if monotonic() < self._next_status:
            return
        status = bridge_io.exchange(self.pid, b"STATUS\n", operation="status", kind="motion",
                                    timeout_ms=400, mutating=False)
        payload = status.get("payload")
        if (status.get("ok") is not True or status.get("pid") != self.pid
                or not isinstance(payload, dict) or payload.get("id") != "silver_city"
                or type(status.get("generation")) is not int or status["generation"] < 0):
            raise TargetRuntimeError("motion_incompatible", "Expected a bound Silver City service.")
        self.generation = status["generation"]
        self._next_status = monotonic() + .5

    def read(self):
        if self.desktop_host is None:
            result = self._info.pose(list(FIELDS), motion=True, interaction=self.interaction)
        else:
            reply = self.desktop_host.motion_reply(self.pid, self.generation, interaction=self.interaction,
                                                   timeout_ms=self._timeout_ms)
            result = self._info.decode_pose(self.pid, list(FIELDS), reply, motion=True,
                                            interaction=self.interaction)
        return self.unpack(result)

    def unpack(self, result):
        if result.get("target_pid") != self.pid:
            raise TargetRuntimeError("motion_target_changed", "Unexpected pose source.")
        raw = result.get("motion") or {}
        location = (result.get("fields") or {}).get("camera_location") or {}
        if location.get("available") is True:
            raw["camera_xyz_cm"] = location["values"]
        return align_pose(unpack_pose(result), raw), raw


class MockMotionReader:
    pid = generation = None

    def __init__(self, mock, *, interaction=False):
        self.mock = mock
        self.interaction = interaction

    def prepare(self):
        pass

    def read(self):
        return unpack_pose(self.mock.pose(list(FIELDS))), {}
