"""Public PC host adapter for the existing fixed ground walker, in centimetres and degrees."""
from __future__ import annotations

from contextlib import contextmanager
from math import isfinite
from time import monotonic

from packages.aura_core.scheduler.operation_scope import current_operation_scope
from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import background_camera
from .camera_controller import Pose
from .drive_input import WindowDrive
from .drive_look import PITCH_DPS, YAW_DPS
from .motion_reader import align_pose
from .motion_sampler import MotionSampler
from .public_host import PublicHost


def _number(v):
    if type(v) not in (int, float) or not isfinite(v):
        raise ValueError("Invalid PC host measurement")
    return v


def _vector(row, name):
    x, y, z = row[name]
    return _number(x), _number(y), _number(z)


def decode_motion(sample, rows):
    """Preserve null gait selection, feet vs capsule origin, game time and camera rotation."""
    try:
        scene, player, camera = rows
        clock = _number(scene["time_s"])
        if (sample["map"] != scene["map"] or clock != _number(sample["time_s"])
                or not 0 <= _number(sample["sample_age_ms"]) < 150):
            raise ValueError("Stale or inconsistent sample")
        center = _vector(player, "center_cm")
        feet = _vector(player, "feet_cm")
        pitch, yaw, _ = _vector(camera, "rotation_deg")
        _, heading, _ = _vector(player, "rotation_deg")
        pose = Pose(pitch, yaw, center, heading, feet)
        raw = dict(level=scene["map"], clock_s=clock, paused=scene["paused"],
                   in_combat=scene["in_combat"], center=center, half_height=_number(player["capsule_half_height_cm"]),
                   velocity=_vector(player, "velocity_cm_s"), camera_xyz_cm=_vector(camera, "location_cm"),
                   mode=player["movement_mode"], custom_mode=player["custom_movement_mode"],
                   move_ignored=player["move_input_ignored"], look_ignored=player["look_input_ignored"],
                   max_walk_speed=_number(player["max_walk_speed_cm_s"]), max_speed=_number(player["max_speed_cm_s"]),
                   walk_selected=player.get("walk_selected"))
        for key in ("grounded", "falling", "walking", "swimming", "flying", "can_jump", "local_pawn",
                    "player_controlled", "cursor_visible"):
            raw[key] = player[key]
        if (raw["half_height"] <= 0 or type(raw["paused"]) is not bool
                or type(raw["in_combat"]) is not bool or type(raw["grounded"]) is not bool):
            raise ValueError("Missing motion flags")
        if player.get("body_yaw_deg") is not None:
            raw["body_yaw"] = _number(player["body_yaw_deg"])
        pose = align_pose(pose, raw)
        if not raw.get("aligned"):
            raise ValueError("Inconsistent local player anchors")
        return pose, raw
    except (KeyError, ValueError, TypeError, OverflowError) as exc:
        raise TargetRuntimeError("public_motion_invalid", "Incomplete or invalid PC movement data.") from exc


class HostMotionReader:
    def __init__(self, host):
        self.host = host
        self.ground_frames = None
        self.pid, self.generation = host.game_pid, host.epoch

    def prepare(self):
        if self.host.epoch != self.generation or self.host.game_pid != self.pid:
            raise TargetRuntimeError("motion_target_changed", "Public host scene or game changed.")

    def read(self):
        if self.ground_frames is not None:
            return decode_motion(*self.ground_frames.read(self.host))
        return decode_motion(*self.host.read("scene.get", "player.get", "camera.get"))


def _unknown(operation):
    return TargetRuntimeError("input_result_unknown", "Public host action lacks confirmation.",
                              {"operation": operation})


def _supports_look_rate(info):
    """Negotiate once from session.open. Never test a mode by sending input."""
    caps = info.get("look_rate")
    if (not isinstance(caps, dict) or type(caps.get("version")) is not int or caps["version"] != 1
            or caps.get("supported") is not True or caps.get("frame_driven") is not True):
        return False
    try:
        return (_number(caps["max_abs_yaw_deg_s"]) >= YAW_DPS
                and _number(caps["max_abs_pitch_deg_s"]) >= PITCH_DPS
                and 0 < _number(caps["max_frame_ms"]) <= 50
                and 0 < _number(caps["min_lease_ms"]) <= 20
                and _number(caps["max_lease_ms"]) >= 150)
    except (KeyError, ValueError, OverflowError):
        return False


_CONTINUOUS = "continuous_forward"


def _move_mode(info):
    """Require one host lease for continuous forward, sprint and look rates."""
    caps = info.get(_CONTINUOUS) if isinstance(info, dict) else None
    if (isinstance(caps, dict) and type(caps.get("version")) is int and caps["version"] == 1
            and caps.get("supported") is True and caps.get("mode") == _CONTINUOUS
            and caps.get("owns_sprint") is True and caps.get("unchanged") == "renew_only"
            and _supports_look_rate(info)):
        try:
            if (_number(caps["sprint_at"]) == 1 and 0 < _number(caps["min_lease_ms"]) <= 20
                    and _number(caps["max_lease_ms"]) >= 150):
                return _CONTINUOUS
        except (KeyError, ValueError, OverflowError):
            pass
    raise TargetRuntimeError("input_capability_unsupported", "Missing continuous forward or camera rate contract.")


class AxisWriter:
    """One control owner. A continuous host owns the axis and its sprint action together."""
    def __init__(self, host, shift_id, hz=20, *, check=None):
        self.host = host
        # The host owns sprint; no Shift binding or mid-cycle callback is needed.
        if type(hz) is not int or not 10 <= hz <= 60:
            raise ValueError("Expected a control rate of 10 to 60 Hz")
        self.move_mode = _move_mode(host.info)
        self._forward = 0.
        self.cid = None
        self._unconfirmed = None
        self.seq = 0
        self.opened = self.closed = self.sent = False
        self.stats = dict(axis_updates=0, extra_updates=0, skipped_updates=0, shift_down=0, shift_up=0,
                          moving_updates=0, moving_intervals=0, moving_ms=0., max_moving_gap_ms=0.,
                          forward_starts=0, forward_changes=0, forward_renewals=0, forward_stops=0)
        self._moving_at = None

    def open(self):
        if self.opened or self.closed:
            raise TargetRuntimeError("drive_invalid", "The writer cannot be reused.")
        self.opened = True

    def drive(self, right, forward, pitch, yaw, *, sprint=False, ttl_ms=150):
        if self._unconfirmed:
            raise _unknown(self._unconfirmed)
        if (not self.opened or self.closed or any(type(v) not in (int, float) for v in (right, forward, pitch, yaw))
                or right != 0 or not 0 <= forward <= 1 or type(ttl_ms) is not int
                or not all(-1 <= v <= 1 for v in (pitch, yaw)) or type(sprint) is not bool):
            raise TargetRuntimeError("drive_invalid", "Expected a bound forward-only input.")
        if not 20 <= ttl_ms <= 150:
            raise TargetRuntimeError("drive_expired", "No valid public control lease.")
        if sprint != (forward == 1.):
            raise TargetRuntimeError("drive_invalid", "Only full forward requests continuous sprint.")
        active = self._axes(forward, PITCH_DPS * pitch, YAW_DPS * yaw, ttl_ms)
        self._confirmed_forward(forward)
        return {"seq": self.seq, "active": active}

    def _confirmed_forward(self, forward):
        # These count acknowledged target transitions, never presumed player speed.
        if self._forward == forward:
            if forward:
                self.stats["forward_renewals"] += 1
            return
        if not self._forward:
            self.stats["forward_starts"] += 1
        elif not forward:
            self.stats["forward_stops"] += 1
        else:
            self.stats["forward_changes"] += 1
        if forward == 1. or self._forward == 1.:
            self.stats["shift_down" if forward == 1. else "shift_up"] += 1
        self._forward = forward

    def _axes(self, forward, pitch, yaw, ttl_ms):
        params = dict(right=0., forward=forward, lease_ms=ttl_ms, move_mode=self.move_mode,
                      look_mode="rate", yaw_deg_s=yaw, pitch_deg_s=pitch)
        first = self.cid is None
        method = "control.start" if first else "control.update"
        if not first:
            params.update(control_id=self.cid, seq=self.seq+1)
        self.sent = True
        self._unconfirmed = method
        sent = monotonic()
        r = self.host.request(method, params)
        cid, seq = r.get("control_id"), r.get("seq")
        if (not isinstance(cid, str) or not cid or type(seq) is not int or seq != self.seq+1
                or not first and cid != self.cid or type(r.get("active")) is not bool):
            raise _unknown(method)
        self.cid, self.seq = cid, seq
        # A valid owner ID permits cleanup even when the mode receipt is malformed.
        if r.get("look_mode") != "rate" or r.get("move_mode") != self.move_mode:
            raise _unknown(method)
        if (forward or pitch or yaw) and not r["active"]:
            raise _unknown(method)
        self._unconfirmed = None
        s = self.stats
        s["axis_updates"] += 1
        if forward > .01:
            s["moving_updates"] += 1
            if self._moving_at is not None:
                gap = (sent-self._moving_at)*1000
                s["moving_intervals"] += 1
                s["moving_ms"] += gap
                s["max_moving_gap_ms"] = max(s["max_moving_gap_ms"], gap)
            self._moving_at = sent
        else:
            self._moving_at = None
        return r["active"]

    def close(self):
        if self.closed:
            raise _unknown("control.stop")
        self.closed = True
        if self.sent:
            # An uncertain first receipt must not authorize a different owner's stop.
            if self.cid is not None:
                r = self.host.request("control.stop", {"control_id": self.cid})
                if r.get("released") is not True or r.get("active") is not False:
                    raise _unknown("control.stop")
            status = self.host.request("session.status", {})
            if (status.get("control_active") is not False or status.get("control_owned") is not False
                    or status.get("held_actions") != [] or status.get("control_faulted") is not False):
                raise _unknown("session.status" if self.cid is not None else "control.start")
            if not self._unconfirmed:
                self._confirmed_forward(0.)
        return {"active": False}


class PublicWindowDrive(WindowDrive):
    """Keep input bound to the same game while the user switches windows."""
    def __init__(self, session, stop, host, hz):
        self.target = session.target
        self.pid = background_camera.input_pid(self.target)
        self.camera = session._camera_enabled
        self.stop, self.scope = stop, current_operation_scope()
        self.hz, self.forward_axis = hz, True
        self.host = host
        self.desktop_host = self
        self.sampler = MotionSampler(HostMotionReader(host))
        self.service = dict(pid=self.pid, generation=host.epoch, desktop_pid=host.pid,
                            control_transport="public_host_v1", schema_version=host.info["schema_version"],
                            move_mode=_move_mode(host.info), look_mode="rate")
        self.public_input = {}
        self.check_manual_keys()
        _, (bindings,) = host.read("input.bindings")
        control = bindings.get("control") or {}
        if (not host.info.get("control_ready") or not host.info.get("write_ready")
                or control.get("can_acquire") is not True or control.get("held_actions") != []
                or control.get("active") is not False or control.get("owned") is not False):
            raise TargetRuntimeError("public_host_busy", "Public input is unavailable or already owned.")
        self.check_manual_keys()

    def writer(self, pid, generation):
        if pid != self.host.game_pid or generation != self.host.epoch:
            raise TargetRuntimeError("motion_target_changed", "Control session changed.")
        writer = AxisWriter(self.host, None, self.hz)
        self.public_input = writer.stats
        return writer


@contextmanager
def public_drive(session, stop, host_pid, hz):
    with PublicHost(session.target.binding.pid, host_pid) as host:
        yield PublicWindowDrive(session, stop, host, hz)
