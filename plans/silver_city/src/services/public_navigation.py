"""Bind an entire ground trip to one public PC host and scene epoch."""
from __future__ import annotations

from time import monotonic

from ....aura_base.src.platform.contracts import TargetRuntimeError
from .motion_sampler import MotionSampler
from .public_walk import HostMotionReader, decode_motion


class _StandReader(HostMotionReader):
    def read(self):
        started = monotonic()
        meta, rows = self.host.read("scene.get", "player.get", "camera.get", "input.bindings")
        world, player, camera, bindings = rows
        pose, raw = decode_motion(meta, [world, player, camera])
        game = bindings.get("game_state") or {}
        control = bindings.get("control") or {}
        self.evidence = {
            "source": "public:scene.get+input.bindings",
            # Include the full request latency as well as the host sample age.
            "observed_at": started - meta["sample_age_ms"] / 1000,
            "input_idle": (control.get("can_acquire") is True and control.get("active") is False
                           and control.get("owned") is False and control.get("held_actions") == []),
            "normal": (world.get("map") == "SP_OW_Main" and world.get("world_state") == 1
                       and world.get("in_combat") is False and world.get("paused") is False),
            "busy": not (game.get("available") is True and game.get("can_act") is True
                         and all(game.get(k) is False for k in ("move_input_ignored", "in_execute_skill",
                                                                 "ultimate_sequence", "running_skill_active"))),
        }
        return pose, raw


class _StandSampler(MotionSampler):
    """Use the same observed gameplay state as the feet. No assumed key prompt."""
    def sample(self):
        state = super().sample()
        sample = state["sample"]
        if not sample.get("error") and not sample.get("duplicate") and not sample.get("reset"):
            state["interaction"] = dict(selection="unknown", evidence=dict(self.reader.evidence))
        return state


class PublicGroundSession:
    """Explicit opt-in. Never mix an observation epoch with an unrelated input owner."""

    def __init__(self, base, guard, *, traffic_output_dir=None):
        self.base = base
        self.guard = guard
        self.target = base.target
        self.host = guard.host
        self.public_host_pid = self.host.pid
        self.traffic_output_dir = traffic_output_dir

    def motion_sampler(self, *, timeout_ms=400, interaction=True):
        return _StandSampler(_StandReader(self.host))

    def drive_character(self, policy, **options):
        if (not options.get("forward_axis") or options.get("interaction")
                or options.get("capture_handoff") or options.get("resume_sampler") is not None):
            raise TargetRuntimeError("navigation_scope", "Expected a public continuous ground drive.")
        self.guard.check_manual_keys()
        try:
            return self.base.drive_character(policy, public_host_pid=self.public_host_pid, **options)
        except TargetRuntimeError as exc:
            # A rejected update is recoverable only after both the releasing
            # writer and the independent session read have confirmed neutral.
            detail = exc.detail or {}
            if (exc.code != "public_host_rejected" or detail.get("reason") != "CONTROL_EXPIRED"
                    or detail.get("operation") != "control.update" or detail.get("input_released") is not True):
                raise
            status = self.host.request("session.status", {}, timeout=1.)
            if (status.get("control_active") is not False or status.get("control_owned") is not False
                    or status.get("held_actions") != [] or status.get("control_faulted") is not False):
                raise
            self.guard.check_manual_keys()
            raise TargetRuntimeError("drive_expired", "Public motion lease expired and was released.",
                                     dict(detail, original_code=exc.code)) from exc
