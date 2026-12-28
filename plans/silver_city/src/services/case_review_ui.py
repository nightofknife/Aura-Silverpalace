"""Verified UI actions for the direct-entry weekly dungeon on the public PC host."""
from dataclasses import dataclass
from math import atan2, degrees, hypot, isfinite
import re
from time import monotonic, sleep

from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import case_review_query as case
from .combat.observation import assists_off
from .daily_preparation_query import TIERS
from .dungeon_navigation import DungeonTrip, _number
from .training_public import TrainingUI, cmd


WORLD = "SP_OW_Main"
ARENA = "Dun_Crematorium01_Week_P"
LEVELS = "UMG_DungeonLevelSelectUI_Main_V2_C"
TEAM = "UMG_Team_Main_V2_C"
OFFER = "UMG_Dungeon_Popup_New_C"
VICTORY = "UMG_Dungeon_Settlement_Victory_C"
AWARD = "BP_InteractableActorRepeatableDungeon_Award_C"
PRIMARY = ["UMG_Popup_Bottom_Button", "Btn_1"]


def require(ok, message, code="review_state"):
    if not ok:
        raise TargetRuntimeError(code, message)


def weekly_count(text):
    # Both the numerator and denominator can have their own colour tags.
    plain = re.sub(r"</>|<S_[A-Za-z0-9_]+>", "", text or "")
    match = re.fullmatch(r"本周可收取奖励次数[：:]\s*([0-9])\s*/\s*([0-9])", plain)
    require(match and int(match[2]) == case.WEEKLY_MAX and int(match[1]) <= case.WEEKLY_MAX,
            "无法核实本周可领取次数，已停止。", "review_weekly")
    return int(match[1])


@dataclass(frozen=True)
class Selection:
    owner: int
    balance: int
    tier: int
    unlocked: frozenset[int]
    remaining: int


def parse_selection(value, label):
    tag, owner, group, energy, index, level, copies, cost, title, price, *tiers = value.split("|")
    tier = _number(index)
    require(tag == "case" and group == str(case.PAID_GROUP) and energy.isascii() and energy.isdecimal()
            and 1 <= tier <= len(tiers) <= len(TIERS) and level == f"{group}{tier}" and copies == "1"
            and cost == str(case.COST) and title == f"{case.PAID_STAGE}·{TIERS[tier-1]}"
            and 'icon_item_770003' in price and re.sub(r"<[^>]+>", "", price) == f"消耗：{case.COST}",
            "重案回顾的关卡、难度或消耗信息不匹配。")
    enabled = set()
    for i, row in enumerate(tiers, 1):
        key, available = row.split(",")
        require(key == f"{group}{i}" and available in ("0", "1"), "重案回顾的难度列表不完整。")
        if available == "1":
            enabled.add(i)
    return Selection(_number(owner), int(energy), tier, frozenset(enabled), weekly_count(label))


def reward_prompt(prompt):
    rows = prompt["entries"]
    if not rows:
        return False
    require(prompt.get("unique") is True and len(rows) == 1 and rows[0].get("selected") is True
            and rows[0].get("bound") is True and rows[0].get("leaving") is False
            and rows[0].get("label") == "领取奖励" and rows[0].get("action") == "1"
            and rows[0].get("state") == 2, "奖励点出现了其他互动项，未按互动键。")
    return True


class ReviewPage(DungeonTrip):
    """One binding for one scene. Never carry widget IDs through a map change."""

    def __init__(self, session, ui, *, reserve_energy=0):
        super().__init__(session, ui=ui)
        self.host = ui.host
        self.required_energy = case.COST + reserve_energy
        # The .30 host publishes review_session as a read-only practice query.
        self.reader = TrainingUI(self.host, "practice")

    def balance(self):
        tag, amount, _, _ = self.reader.request(cmd("review_session")).split("|")
        require(tag == "session" and amount.isascii() and amount.isdecimal(), "无法确认当前精力。")
        return int(amount)

    def check_state(self, scene, bindings, expected_map, state):
        self._check(verify=True)
        require(scene.get("map") == expected_map and scene.get("world_state") == state
                and scene.get("in_combat") is False, "历练场景已改变，已停止操作。")
        require(assists_off(bindings.get("game_state")), "请先关闭游戏内进攻辅助和辅助化解。", "review_assist")

    def idle(self):
        self._check(verify=True)
        s = self.host.request("session.status", {})
        require(s.get("write_ready") is True and s.get("held_actions") == []
                and all(s.get(k) is False for k in ("control_owned", "control_active", "control_faulted")),
                "游戏控制权未归还，已停止操作。", "review_control")

    def panels(self):
        self._check()
        page = self.host.read("ui.panels")[1][0]
        require(page.get("complete") is True, "无法核实当前游戏界面。")
        return [p for p in page["panels"] if p.get("visible") is True]

    def panel(self, kind, timeout=8):
        end = monotonic() + timeout
        while True:
            pages = self.panels()
            require(not any(p["kind"] == "UMG_Popup_Decision_C" for p in pages),
                    "出现额外确认弹窗，已停止，未确认弹窗。")
            matches = [p for p in pages if p["kind"] == kind]
            if len(matches) == 1:
                return matches[0]["oid"]
            require(not matches and monotonic() < end, "未确认唯一的历练界面。", "review_panel")
            sleep(.12)

    def widgets(self, panel, *paths):
        self._check()
        items = [dict(method="ui.widget", args=dict(panel_oid=panel, path=path)) for path in paths]
        sample, rows = self.host.request("data.batch", dict(items=items), timeout=1.5)
        require(0 <= sample["sample_age_ms"] <= 150 and len(rows) == len(paths)
                and all(w.get("panel_oid") == panel for w in rows), "历练界面已变化，请核对当前状态。")
        return rows

    def activate(self, panel, path, caption, expected_map):
        label, button = self.widgets(panel, path+["Text_Info"], path+["Btn_ClickArea"])
        require(label.get("visible") and label.get("text") == caption and button.get("name") == "Btn_ClickArea"
                and all(button.get(k) is True for k in ("button", "visible", "enabled", "geometry_ready")),
                f"未确认可用的「{caption}」按钮。")
        scene, bindings = self.host.read("scene.get", "input.bindings")[1]
        self.check_state(scene, bindings, expected_map, 9)
        self.idle()
        receipt = self.host.request("ui.activate", dict(widget_oid=button["oid"]), timeout=1.8)
        require(receipt.get("executed") is True and receipt.get("delivered") is True
                and receipt.get("widget_oid") == button["oid"] and receipt.get("page_oid") == panel,
                f"「{caption}」操作未获确认，未重试。", "input_result_unknown")

    def selection(self):
        page = self.panel(LEVELS)
        text = self._wait("review_levels", cmd("review_levels", group=case.PAID_GROUP))
        title, limit = self.widgets(page, ["UMG_Common_Top", "WBP_Common_Title", "Txt_System"], ["LimitCountTips"])
        require(title.get("visible") and title.get("text") == case.PAID_STAGE and limit.get("visible"),
                "请打开「告别与焚毁」或先回到大世界。")
        return parse_selection(text, limit["text"])

    def open_levels(self):
        if not any(p["kind"] == LEVELS for p in self.panels()):
            entry = self.run(str(case.PAID_GROUP))
            require(entry["status"] == "level_select" and entry["tab_id"] == case.TAB
                    and entry["name"] == case.PAID_STAGE and entry["category"] == case.CATEGORY,
                    "未进入指定的重案回顾。")
        return self.selection()

    def enter(self, selected, tier):
        require(tier in selected.unlocked, f"{case.PAID_STAGE}·{TIERS[tier-1]} 尚未解锁。", "daily_locked")
        if selected.tier != tier:
            self._once("review_choose", cmd("review_choose", group=case.PAID_GROUP, tier=tier,
                                             owner=selected.owner), "picked")
            sleep(.4)
        current = self.selection()
        require(current.tier == tier and tier in current.unlocked and current.remaining == selected.remaining
                and current.remaining > 0 and current.balance >= self.required_energy, "进入前难度、次数或精力已变化。")
        self.idle()
        self._once("review_enter", cmd("review_enter", group=case.PAID_GROUP, tier=tier,
                                       owner=current.owner), "entered")
        team = self.panel(TEAM, 14)
        sleep(.5)
        require(self.balance() >= self.required_energy, "精力不足，未开始战斗。")
        self.activate(team, ["Btn_StartFight"], "开始战斗", WORLD)

    def marker(self):
        # The selected map's award is at the centre. Require its actual
        # post-fight actor, even if the player was knocked outside scan range.
        args = dict(kind="interactable", scope="loaded", radius_cm=2500, center_cm=[0, 0, 0],
                    max_dz_cm=950, limit=64)
        end = monotonic() + 18
        while monotonic() < end:
            self._check()
            items = [dict(method="scene.get", args={}), dict(method="entity.nearby", args=args)]
            scene, nearby = self.host.request("data.batch", dict(items=items), timeout=1.4)[1]
            require(scene["map"] == ARENA and not scene["in_combat"], "战斗结束后的场景不符。")
            rows = nearby["rows"]
            awards = [x for x in rows if x.get("class_name") == AWARD and x.get("active") is True
                      and x.get("hidden") is False and x.get("live_position") is True]
            require(len(awards) <= 1 and len(rows) < 64, "本场奖励点不唯一。")
            if awards and scene["world_state"] == 1:
                x, y, z = awards[0]["position_cm"]
                require(all(isfinite(v) for v in (x, y, z)) and hypot(x, y) < 400, "奖励点偏离场地中心。")
                return x, y, z
            sleep(.2)
        raise TargetRuntimeError("review_no_reward", "未检测到本场胜利奖励点，已停止。")

    def approach_reward(self):
        self.idle()
        tx, ty, tz = self.marker()
        held = set()
        best, started = float("inf"), monotonic()
        progress = started
        try:
            while True:
                scene, player, camera, bindings, prompt = self.host.read(
                    "scene.get", "player.get", "camera.get", "input.bindings", "interaction.list")[1]
                self.check_state(scene, bindings, ARENA, 1)
                require(player.get("cursor_visible") is False, "未处于可移动状态。")
                x, y, z = player["center_cm"]
                gap = hypot(tx - x, ty - y)
                require(gap <= 6000 and abs(z - tz) < 480, "奖励点距离异常。")
                if reward_prompt(prompt) or gap <= 90:
                    break
                now = monotonic()
                if gap < best-30:
                    best, progress = gap, now
                require(gap < best+100 and now-progress < 1.5 and now-started < 18, "靠近本场奖励点时移动停滞。")
                bearing = degrees(atan2(ty-y, tx-x)) - camera["rotation_deg"][1]
                keys = set(("w", "wd", "d", "sd", "s", "sa", "a", "wa")[round(bearing/45) % 8])
                for key in held - keys:
                    self.session.key_up(key)
                    held.remove(key)
                for key in keys - held:
                    self._check()
                    self.session.key_down(key)
                    held.add(key)
                sleep(.04)
        finally:
            self.session.release_all()
        sleep(.4)
        scene, player, bindings, prompt = self.host.read(
            "scene.get", "player.get", "input.bindings", "interaction.list")[1]
        self.check_state(scene, bindings, ARENA, 1)
        require(player.get("cursor_visible") is False and reward_prompt(prompt), "未确认领取奖励互动提示。")
        self.idle()
        tap = self.host.request("input.tap", dict(action_id=1, hold_ms=60), timeout=1.5)
        require(tap.get("action_id") == 1 and tap.get("key") == "LK_Key_F"
                and tap.get("pressed") is True and tap.get("released") is True
                and tap.get("active") is False and tap.get("held_actions") == [],
                "奖励互动回执不完整，未重复按键。", "input_result_unknown")

    def claim(self, result, notify):
        require(self.ui.mode == "paid", "当前会话不能领取奖励。")
        self.approach_reward()
        popup = self.panel(OFFER)
        sleep(.75)
        title, amount, price, one, two = self.widgets(
            popup, ["UMG_Popup_Top", "TextBlock_Title"], ["UMG_Popup_Slot_1", "Txt_Magnification"],
            ["UMG_Popup_Slot_1", "Txt_Content"], ["UMG_Popup_Slot_1"], ["UMG_Popup_Slot_2"])
        require(title["text"] == "领取奖励" and amount["text"] == "1"
                and price["text"] == f'消耗<img id="icon_item_770003"/> x{case.COST}获取奖励'
                and all(w.get("visible") is True for w in (title, amount, price, one))
                and one["rect_px"][2] > 0 and two.get("visible") is False and two["rect_px"][2] == 0,
                "未确认本场仅有单份 60 精力奖励，未领取。")
        before = self.balance()
        require(before >= self.required_energy and self.panel(OFFER, 0) == popup, "精力不足或奖励界面已改变。")
        result.update(energy_before_claim=before, multiplier=1)
        # Never retry an uncertain spend, even if the same page is still visible.
        try:
            self.activate(popup, PRIMARY, "领取奖励", ARENA)
        except TargetRuntimeError as exc:
            if exc.code == "input_result_unknown":
                result["claim_submitted"] = None
            raise
        result["claim_submitted"] = True
        victory = self.panel(VICTORY, 15)
        sleep(.75)
        after = self.balance()
        # Natural regeneration can coincide with the single verified charge.
        require(before - after in (case.COST, case.COST-1), "结算后精力变化不符，请核对本场奖励。")
        result.update(energy_after=after, energy_spent=case.COST, claimed=True)
        notify("paid")
        self.activate(victory, ["Btn_Exit"], "确认", ARENA)
