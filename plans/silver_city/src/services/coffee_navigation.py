"""One verified world-to-workshop trip before the first coffee round."""
from math import atan2, cos, dist, isfinite, radians, sin
from time import monotonic, sleep

from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import coffee_controls as cc, coffee_navigation_query as query
from .dungeon_navigation import DungeonTrip, _spawn
from .motion_reader import MotionReader
from .motion_sampler import MotionSampler


def _require(ok, message, code="coffee_navigation"):
    if not ok:
        raise TargetRuntimeError(code, message)


def _prompt(prompt):
    entries = prompt.get("entries")
    if entries == [] and prompt.get("matched") == 0:
        return None
    _require(prompt.get("unique") is True and prompt.get("matched") == 1 and len(entries or []) == 1,
             "互动项不唯一，未按互动键。")
    row = entries[0]
    _require(row.get("label") == "咖啡工坊" and row.get("leaving") is False and row.get("instance"),
             "当前互动项并非咖啡工坊，未按互动键。")
    if row["state"] == 2 and row.get("selected") is True and row.get("bound") is True:
        return row["instance"]
    return False  # Prompt is mounting. Stop moving while it becomes usable.


class CoffeeTrip(DungeonTrip):
    """Share the world's map and landing checks, keeping the coffee host for movement and F."""

    def __init__(self, workshop):
        super().__init__(workshop)
        self.coffee = workshop.ui
        self.host = self.coffee.host

    def _sampler(self):
        return MotionSampler(MotionReader(self.pid, target=self.target, timeout_ms=500, interaction=True))

    def _observe(self):
        _require(self._request("coffee_world", self.guide.LANDING) == "world",
                 "请在可自由移动的大世界或咖啡工坊选关页启动。")
        sample, (scene, player, camera, bindings, prompt) = self.host.read(
            "scene.get", "player.get", "camera.get", "input.bindings", "interaction.list")
        _require(0 <= sample["sample_age_ms"] <= 150 and scene.get("map") == "SP_OW_Main"
                 and scene.get("world_state") == 1 and scene.get("paused") is False
                 and scene.get("in_combat") is False and player.get("grounded") is True
                 and player.get("player_controlled") is True and player.get("cursor_visible") is False
                 and player.get("move_input_ignored") is False, "请在可自由移动的大世界或咖啡工坊选关页启动。")
        _require(any(b.get("action_id") == 1 and b.get("game_action") == "CommonInteract"
                     and b.get("key") == "LK_Key_F" and b.get("game_binding_matches") is True
                     and b.get("game_available") is True for b in bindings.get("bindings", ())),
                 "无法确认咖啡工坊的 F 互动键绑定。")
        return player, camera["rotation_deg"][1], prompt

    def _step(self, angle):
        self._check(verify=True)
        lease = self.host.request("control.start", dict(move_mode="continuous_move", right=.72*sin(angle),
                                  forward=.72*cos(angle), pitch=0., yaw=0., lease_ms=150))
        _require(lease.get("control_id"), "未确认移动控制，已停止。", "input_result_unknown")
        try:
            _require(lease.get("active") is True and lease.get("move_mode") == "continuous_move",
                     "未确认向咖啡工坊移动。", "input_result_unknown")
            sleep(.095)
        finally:
            stop = self.host.request("control.stop", {"control_id": lease["control_id"]})
            _require(stop.get("released") is True and stop.get("active") is False,
                     "未确认移动释放，未按互动键。", "input_result_unknown")

    def _approach(self, marker):
        # This spawn is only 2.62 m from the counter and outside the walk mesh.
        # Use short, self-expiring inputs and measure again after each stop.
        deadline = monotonic() + 6
        previous = None
        pending = None
        while monotonic() < deadline:
            player, yaw, prompt = self._observe()
            x, y, z = player["feet_cm"]
            gap = dist((x, y), marker[:2])
            _require(gap <= 370 and abs(z - marker[2]) <= 230 and isfinite(yaw),
                     "角色离开咖啡工坊入口范围，已停止。")
            # The avatar can coast for over a second after release. The prompt
            # may still be binding during that interval. Observe without input.
            if dist(player["velocity_cm_s"], (0, 0, 0)) > 3:
                sleep(.08)
                continue
            instance = _prompt(prompt)
            if instance is not None:
                _require(not pending or pending == instance, "咖啡工坊互动对象已改变。")
                if instance and pending == instance:
                    return player["feet_cm"]
                pending = instance
            elif pending is not None:
                raise TargetRuntimeError("coffee_prompt", "咖啡工坊互动提示已消失。")
            elif gap > 110:
                _require(previous is None or gap < previous - 5, "靠近咖啡工坊时移动受阻。")
                previous = gap
                self._step(atan2(marker[1] - y, marker[0] - x) - radians(yaw))
                sleep(.3)
                continue
            sleep(.08)
        raise TargetRuntimeError("coffee_prompt", "未确认咖啡工坊互动提示，未按互动键。")

    def _interact(self):
        self._check(verify=True)
        tap = self.host.request("input.tap", dict(action_id=1, hold_ms=60), timeout=1.5)
        _require(tap.get("action_id") == 1 and tap.get("key") == "LK_Key_F" and tap.get("pressed") is True
                 and tap.get("released") is True and tap.get("active") is False and tap.get("held_actions") == [],
                 "互动回执不完整，未重复按键。", "input_result_unknown")
        deadline = monotonic() + 8
        while monotonic() < deadline:
            sleep(.12)
            self._check()
            panels = self.coffee.panels()
            _require(not any("Popup" in p.kind for p in panels), "咖啡工坊互动后出现意外弹窗。")
            menus = [p for p in panels if p.kind == cc.MENU]
            if len(menus) == 1 and not any(p.kind == "UMG_MainUIController_C" for p in panels):
                title, = self.coffee.read(menus[0], cc.TITLE)
                if title and title.visible and title.text == "咖啡工坊":
                    return
        raise TargetRuntimeError("coffee_entry", "互动后未确认咖啡工坊选关页，未重复按键。")

    def enter(self):
        info = self.host.info
        _require((info.get("continuous_move") or {}).get("supported") is True
                 and {"control.start", "control.stop", "input.tap"} <= set(info.get("write_methods", ()))
                 and 1 in (info.get("input_tap") or {}).get("action_ids", ()),
                 "从大世界启动需要支持移动和互动的 AuraHost。")
        self._observe()
        self._once("coffee_map", query.OPEN_MAP, "opened")
        stamp = self._wait("coffee_destination", query.DESTINATION)
        try:
            dest = _spawn(stamp)
        except ValueError as exc:
            raise TargetRuntimeError("coffee_map", "无法确认咖啡工坊地图目标。") from exc
        _require(dest["tag_id"] == 105004 and dest["point_id"] == 109004
                 and dist(dest["expected_cm"], dest["marker_cm"]) <= 400,
                 "咖啡工坊传送点与互动点不符，未传送。")
        self._once("coffee_submit", query.submit(stamp), "submitted")
        landing = self._land(dest["expected_cm"])
        approach = self._approach(dest["marker_cm"])
        self._interact()
        return dict(status="level_select", **dest, **landing, interaction_cm=approach)
