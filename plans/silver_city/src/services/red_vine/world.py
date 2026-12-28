"""Walk from the Red Vine map landing to the host-confirmed interact prompt."""
from math import atan2, cos, dist, isfinite, radians, sin
from time import monotonic, sleep

from .....aura_base.src.platform.contracts import TargetRuntimeError
from ..dungeon_navigation import DungeonTrip, _spawn
from ..motion_reader import MotionReader
from ..motion_sampler import MotionSampler
from . import public_query as wire, world_query as query


HUD = "UMG_MainUIController_C"
ENTRANCE = "UMG_Balatro_DifficultySelect_Main_V2_C"
WORLD_PAGE = "wait/" + HUD


def _require(ok, message, code="red_vine_navigation"):
    if not ok:
        raise TargetRuntimeError(code, message)


def _controlled(sample, scene, player):
    return (0 <= sample.get("sample_age_ms", -1) <= 150
            and scene.get("map") == "SP_OW_Main" and scene.get("world_state") == 1
            and scene.get("paused") is False and scene.get("in_combat") is False
            and player.get("grounded") is True and player.get("player_controlled") is True
            and player.get("cursor_visible") is False and player.get("move_input_ignored") is False)


def _prompt(prompt):
    entries = prompt.get("entries")
    if entries == [] and prompt.get("matched") == 0:
        return None
    _require(prompt.get("unique") is True and prompt.get("matched") == 1
             and isinstance(entries, list) and len(entries) == 1, "互动项不唯一，未按互动键。")
    item = entries[0]
    _require(item.get("label") == "红藤秘弈" and item.get("leaving") is False and item.get("instance"),
             "当前互动项并非红藤秘弈，未按互动键。")
    ready = item.get("state") == 2 and item.get("selected") is True and item.get("bound") is True
    return item["instance"], ready


class RedVineTrip(DungeonTrip):
    """Only the map uses the world bridge. Movement and F share the active game session."""

    def __init__(self, live):
        super().__init__(live)
        self.host = live.host

    def _sampler(self):
        return MotionSampler(MotionReader(self.pid, target=self.target, timeout_ms=500, interaction=True))

    def _observe(self):
        _require(self._request("vine_world", self.guide.LANDING) == "world",
                 "请从可自由移动的大世界或红藤秘弈活动页启动。")
        sample, (scene, player, camera, bindings, prompt) = self.host.read(
            "scene.get", "player.get", "camera.get", "input.bindings", "interaction.list")
        _require(_controlled(sample, scene, player), "角色未处于可自由移动的大世界。")
        _require(any(b.get("action_id") == 1 and b.get("game_action") == "CommonInteract"
                     and b.get("key") == "LK_Key_F" and b.get("game_binding_matches") is True
                     and b.get("game_available") is True for b in bindings.get("bindings", ())),
                 "无法确认红藤秘弈的 F 互动键绑定。")
        return player, camera["rotation_deg"][1], prompt

    def _step(self, angle):
        self._check(verify=True)
        lease = self.host.request("control.start", dict(move_mode="continuous_move",
                                  right=.72 * sin(angle), forward=.72 * cos(angle),
                                  pitch=0., yaw=0., lease_ms=150))
        _require(lease.get("control_id"), "未确认移动控制，已停止。", "input_result_unknown")
        try:
            _require(lease.get("active") is True and lease.get("move_mode") == "continuous_move",
                     "未确认向红藤秘弈入口移动。", "input_result_unknown")
            sleep(.095)
        finally:
            # Release even when cancelled. A lost session cannot renew the 150 ms lease.
            stop = self.host.request("control.stop", {"control_id": lease["control_id"]})
            _require(stop.get("released") is True and stop.get("active") is False,
                     "未确认移动释放，未按互动键。", "input_result_unknown")

    def _approach(self, marker):
        # The spawn is about 454 cm from the marker. Recompute the heading and
        # wait for coasting to finish before considering another short step.
        deadline = monotonic() + 10
        previous = instance = None
        ready = False
        steps = 0
        while monotonic() < deadline:
            player, yaw, prompt = self._observe()
            pos = player["feet_cm"]
            gap = dist(pos[:2], marker[:2])
            _require(gap <= 600 and abs(pos[2] - marker[2]) <= 240 and isfinite(yaw),
                     "角色离开红藤秘弈入口范围，已停止。")
            if dist(player["velocity_cm_s"], (0, 0, 0)) > 3:
                ready = False
                sleep(.08)
                continue
            candidate = _prompt(prompt)
            if candidate is not None:
                current, bound = candidate
                _require(instance is None or instance == current, "红藤秘弈互动对象已改变。")
                if bound and ready:
                    return dict(interaction_cm=pos, distance_cm=gap, steps=steps)
                instance, ready = current, bound
            elif instance is not None:
                raise TargetRuntimeError("red_vine_prompt", "红藤秘弈互动提示已消失。")
            elif gap > 115:
                _require(steps < 6 and (previous is None or gap < previous - 5),
                         "靠近红藤秘弈入口时移动受阻。")
                previous = gap
                self._step(atan2(marker[1] - pos[1], marker[0] - pos[0]) - radians(yaw))
                steps += 1
                sleep(.3)
                continue
            sleep(.08)
        raise TargetRuntimeError("red_vine_prompt", "未确认红藤秘弈互动提示，未按互动键。")

    def _interact(self):
        # The client may recenter the desktop pointer when it switches from
        # world input to a menu. Maintain the in-game flag across that handoff.
        for _ in range(3):
            _require(self._request("vine_cursor", self.guide.MENU_CURSOR, write=True) == "world",
                     "互动前场景已改变，未按互动键。")
            sleep(.004)
        self._check(verify=True)
        tap = self.host.request("input.tap", dict(action_id=1, hold_ms=60), timeout=1.5)
        _require(tap.get("action_id") == 1 and tap.get("key") == "LK_Key_F" and tap.get("pressed") is True
                 and tap.get("released") is True and tap.get("active") is False and tap.get("held_actions") == [],
                 "红藤秘弈互动回执不完整，未重复按键。", "input_result_unknown")
        deadline = monotonic() + 1.5
        while monotonic() < deadline:
            if self._request("vine_cursor", self.guide.MENU_CURSOR, write=True) not in ("world", "switching"):
                break
            sleep(.004)

    def enter(self):
        info = self.host.info
        _require((info.get("continuous_move") or {}).get("supported") is True
                 and {"control.start", "control.stop", "input.tap", "ui.activate"} <= set(info.get("write_methods", ()))
                 and {"ui.panels", "ui.widget"} <= set(info.get("read_methods", ()))
                 and 1 in (info.get("input_tap") or {}).get("action_ids", ()),
                 "从大世界启动需要支持移动、互动和关闭活动页的 AuraHost。")
        self._observe()
        self._once("vine_map", query.OPEN_MAP, "opened")
        stamp = self._wait("vine_destination", query.DESTINATION)
        try:
            dest = _spawn(stamp)
        except ValueError as exc:
            raise TargetRuntimeError("red_vine_map", "无法确认红藤秘弈地图目标。") from exc
        _require(dest["tag_id"] == 1119 and dest["point_id"] == 109005
                 and dist(dest["expected_cm"], dest["marker_cm"]) <= 520,
                 "红藤秘弈传送点与互动点不符，未传送。")
        self._once("vine_submit", query.submit(stamp), "submitted")
        self.session.log(dict(event="vine_travel", point_id=dest["point_id"]))
        landing = self._land(dest["expected_cm"])
        self.session.log(dict(event="vine_landed", **dest, **landing))
        approach = self._approach(dest["marker_cm"])
        self._interact()
        return dict(**dest, **landing, **approach)


def _close_button(live, menu):
    """Resolve the button from scratch in the current scene, without submitting it."""
    host = live.host
    # The activity keeps an empty high popup layer. Its read-only navigation
    # guard distinguishes the empty container from a real blocking dialog.
    live._ready(wire.nav(menu.raw, "open_saved" if menu.unfinished else "open", check=True))
    instance = menu.raw.split("|")[1]
    sample, (pages,) = host.read("ui.panels")
    entries = [p for p in pages["panels"] if p.get("kind") == ENTRANCE]
    _require(pages.get("complete") is True and 0 <= sample.get("sample_age_ms", -1) <= 150
             and len(entries) == 1 and entries[0].get("name") == instance and entries[0].get("oid")
             and not any(p.get("kind") == HUD or p.get("name") == "Image_DisableInput" for p in pages["panels"]),
             "红藤秘弈活动页已改变，未关闭。")
    owner = entries[0]["oid"]
    paths = [["Top", "WBP_Common_Title", "Txt_System"], ["Top", "WBP_Common_Btn_CloseGroup", "Btn_ClickArea"]]
    items = [dict(method="ui.widget", args=dict(panel_oid=owner, path=p)) for p in paths]
    sample, (title, button) = host.request("data.batch", dict(items=items), timeout=1)
    _require(0 <= sample.get("sample_age_ms", -1) <= 150 and title.get("text") == "红藤秘弈"
             and button.get("button") is True and button.get("name") == "Btn_ClickArea" and button.get("oid")
             and all(w.get("panel_oid") == owner and w.get("visible") is True and w.get("enabled") is True
                     and w.get("geometry_ready") is True for w in (title, button)),
             "未确认红藤秘弈活动页的标题和关闭按钮。")
    return owner, button["oid"]


def _scene_changed(exc):
    return (exc.code == "public_host_rejected" and exc.detail.get("operation") == "data.batch"
            and exc.detail.get("reason") == "SCENE_CHANGED")


def return_to_world(live, menu):
    """Leave only the confirmed challenge list. Never dismiss an intervening dialog."""
    # The table and the activity can have different scene epochs. Only a
    # rejected read may re-resolve the same menu on the same game and host.
    live.exit_scene()
    try:
        owner, button = _close_button(live, menu)
    except TargetRuntimeError as exc:
        if not _scene_changed(exc):
            raise
        live.exit_scene()
        owner, button = _close_button(live, menu)
    live._check()
    receipt = live.host.request("ui.activate", dict(widget_oid=button), timeout=1.8)
    _require(receipt.get("executed") is True and receipt.get("delivered") is True
             and receipt.get("widget_oid") == button and receipt.get("page_oid") == owner,
             "未确认关闭红藤秘弈，未重复点击。", "input_result_unknown")
    live.log(dict(event="vine_returning"))
    # Loading the world after a real round can outlast the activity closing
    # animation. Poll only fresh observations, never repeat the activation.
    deadline = monotonic() + 30
    stable = 0
    rebound = False
    while monotonic() < deadline:
        sleep(.15)
        live._check()
        if live._request(wire.PAGE) != WORLD_PAGE:
            stable = 0
            continue
        try:
            sample, (pages, scene, player) = live.host.read("ui.panels", "scene.get", "player.get")
        except TargetRuntimeError as exc:
            if _scene_changed(exc) and not rebound:
                # Acknowledged close and visible world HUD: observation only.
                live.exit_scene()
                stable, rebound = 0, True
                continue
            if exc.code != "public_sample_incomplete" and not (
                    exc.code == "public_host_rejected" and exc.detail.get("reason") in ("BRIDGE_BUSY", "TIMEOUT")):
                raise
            stable = 0
            continue
        kinds = {p.get("kind") for p in pages["panels"]}
        clear = (pages.get("complete") is True and HUD in kinds and ENTRANCE not in kinds
                 and not any(p.get("name") == "Image_DisableInput" or p.get("layer") == "CanvasPanel_LayerLoading"
                             for p in pages["panels"]) and _controlled(sample, scene, player))
        stable = stable + 1 if clear else 0
        if stable >= 2:
            live.log(dict(event="vine_world_returned"))
            return
    raise TargetRuntimeError("red_vine_return", "未确认恢复大世界控制，未重复点击。")
