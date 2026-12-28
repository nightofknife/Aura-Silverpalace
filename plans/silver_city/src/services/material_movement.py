"""V9 material trips. AuraHost owns every ground leg, including device approaches."""
from __future__ import annotations

from contextlib import contextmanager
from time import monotonic

from ....aura_base.src.platform.contracts import TargetRuntimeError
from .combat.live import _host_pid
from .device_navigation import _stand_back, at_trigger, controlled, feet
from .device_travel import DeviceTravel
from .fixed_walker import FixedWalker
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
        result = self.session.fast_travel(nav, pin)
        _require_stop(result)
        self.epoch = None
        return result

    def ground(self, nav, goal, *, timeout_ms, on_event):
        self.guard.check_manual_keys()

        def observe(event):
            if event["stage"] == "start":
                self._scene(event["state"]["sample"]["generation"])
            elif event["stage"] == "walk_end" and self.on_stop is not None:
                # The control writer has already released its lease. This is
                # the only point between driving and a possible correction
                # where the material service may synchronously check the bag.
                report = event["report"]
                if (report.get("stationary") is True and report.get("released") is True
                        and report.get("background") is True and report.get("system_input") is False
                        and not report.get("handoff")):
                    self.guard.check_manual_keys()
                    self.on_stop()
            if on_event:
                on_event(event)

        result = self.session.navigate(
            nav, goal, public_host_pid=self.pid, fast_travel=False, devices=(), max_transfers=0,
            local_avoidance=True, auto_combat=True, record=False, timeout_ms=timeout_ms, on_event=observe)
        _require_stop(result)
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
        with FastestPlanner(nav._data, node=getattr(nav, "node", "node"), actor=FixedWalker(), character=nav.character,
                            rollout_workers=0) as ordered:
            if ordered.info["mesh_revision"] != nav.info["mesh_revision"]:
                raise TargetRuntimeError("material_session", "装置路线与当前步行地图不一致。")
            trip = _MaterialTransfers(
                self, nav, ordered, devices=devices, hook_map=hook_map, mode=mode,
                link_ids=via_devices, max_transfers=max_transfers, timeout_ms=timeout_ms,
                record=False, on_event=on_event)
            return trip.run(goal, via_devices=via_devices)


class _MaterialTransfers(DeviceTravel):
    """Retain the device state machine and use ordinary public trips between prompts."""

    def __init__(self, movement, ground_nav, ordered, **options):
        self.movement, self.ground_nav = movement, ground_nav
        super().__init__(movement.session, ordered, check=movement.guard.check,
                         check_keys=movement.guard.check_manual_keys, **options)
        self.generation = movement.guard.service["generation"]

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
        remaining = int((self.deadline - monotonic()) * 1000)
        if remaining <= 0:
            raise TargetRuntimeError("navigation_timeout", "采集装置路线已超时。")
        result = self.movement.ground(self.ground_nav, path.points_cm[-1], timeout_ms=remaining,
                                      on_event=self.listener)
        self.walks.append(result)
        self.emit("walk_end", report=result)
        # The public drive released its lease. DeviceTravel must now sample
        # the real stance, confirm the unique selection and verify the exit.
        return None

    def recover_walk(self, exc, action=None, **kwargs):
        # Ground navigation already handled its own combat and interruptions.
        # A second recovery here could replay a failed leg on another owner.
        raise exc
