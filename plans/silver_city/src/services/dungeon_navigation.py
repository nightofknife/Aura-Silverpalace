"""Navigate to one dungeon entrance, leaving challenge and reward decisions to the caller."""
import win32api
import win32con

from dataclasses import asdict, dataclass
from math import dist, isfinite
from time import monotonic, sleep

from packages.aura_core.scheduler.operation_scope import current_operation_scope
from ....aura_base.src.platform.contracts import TargetRuntimeError
from .training_public import cmd, open_training
from . import bridge_io, dungeon_query as query
from .device_navigation import controlled, feet


@dataclass(frozen=True)
class Dungeon:
    tab_id: int
    group_id: int
    category: str
    name: str
    unlocked: bool
    world_unlocked: bool


def _number(s):
    if not (s.isascii() and s.isdecimal() and 0 < int(s) < 2**31):
        raise ValueError("Invalid identifier")
    return int(s)


def _name(s):
    name = bytes.fromhex(s).decode("utf8")
    if not name.strip() or len(name) > 80 or not name.isprintable():
        raise ValueError("Invalid dungeon name")
    return name


def parse_catalog(text):
    """Reject incomplete or ambiguous catalogs before resolving a name."""
    header, sheet, *rows = text.split("|")
    if header != "catalog" or not 1 <= len(rows) <= 64:
        raise ValueError("Missing dungeon catalog")
    entries = {}
    for row in rows:
        tab, gid, category, name, unlocked, world = row.split(",")
        group = _number(gid)
        if group in entries or unlocked not in ("0", "1") or world not in ("0", "1"):
            raise ValueError("Inconsistent dungeon catalog")
        entries[group] = Dungeon(_number(tab), group, _name(category), _name(name),
                                 unlocked == "1", world == "1")
    return _number(sheet), list(entries.values())


def choose(entries, target):
    matches = [e for e in entries if target in (str(e.group_id), e.name)]
    if not matches:
        raise TargetRuntimeError("dungeon_missing", "历练目录中没有该关卡。请填写完整名称或关卡组编号。",
                                 {"target": target})
    if len(matches) != 1:
        raise TargetRuntimeError("dungeon_ambiguous", "关卡重名，请使用关卡组编号。",
                                 {"group_ids": [e.group_id for e in matches]})
    entry = matches[0]
    if not entry.unlocked:
        raise TargetRuntimeError("dungeon_locked", "该分类或关卡尚未解锁。", asdict(entry))
    if not entry.world_unlocked:
        raise TargetRuntimeError("dungeon_world_locked", "大世界入口尚未解锁，无法直接传送。", asdict(entry))
    return entry


def _spawn(stamp):
    header, main, side, tag, point, *coords = stamp.split("|")
    xyz = tuple(map(float, coords))
    if header != "map" or len(xyz) != 6 or not all(map(isfinite, xyz)):
        raise ValueError("Invalid map destination")
    _number(main)
    _number(side)
    return dict(tag_id=_number(tag), point_id=_number(point), expected_cm=xyz[:3], marker_cm=xyz[3:])


class DungeonTrip:
    def __init__(self, session, *, ui=None):
        self.ui, self.guide = ui, ui or query
        self.session = session
        self.target = session.target
        self.pid, self.hwnd = self.target.binding.pid, self.target.binding.hwnd
        self.generation = self._generation()

    def _generation(self):
        if self.ui:
            return self.ui.host.epoch
        r = bridge_io.exchange(self.pid, b"STATUS\n", operation="status", kind="dungeon",
                               timeout_ms=600, mutating=False)
        if (r.get("ok") is not True or r.get("pid") != self.pid or type(r.get("generation")) is not int
                or (r.get("payload") or {}).get("id") != "silver_city"):
            raise TargetRuntimeError("dungeon_bridge", "无法确认白银之城桥接。")
        return r["generation"]

    def _check(self, *, verify=False):
        if self.ui and win32api.GetAsyncKeyState(win32con.VK_ESCAPE) & 0x8000:
            raise TargetRuntimeError("dungeon_interrupted", "已按 Esc 停止历练。")
        scope = current_operation_scope()
        if scope:
            scope.checkpoint()
            control = scope.run_control
            if control and (control.paused or control.epoch != scope.input_epoch):
                raise TargetRuntimeError("dungeon_interrupted", "关卡导航已暂停。")
        self.target.ensure_available()
        binding = self.target.binding
        if ((binding.pid, binding.hwnd) != (self.pid, self.hwnd)
                or (verify and self._generation() != self.generation)):
            raise TargetRuntimeError("dungeon_changed", "游戏窗口或桥接会话已改变。")

    def _request(self, step, data, *, write=False):
        self._check(verify=write)
        if self.ui:
            return self.ui.request(data, write)
        r = bridge_io.exchange(self.pid, data, operation="dungeon_" + step, kind="dungeon",
                               timeout_ms=1400, mutating=write)
        result = r.get("result")
        if (r.get("ok") is not True or not isinstance(result, str) or r.get("pid", self.pid) != self.pid
                or r.get("generation", self.generation) != self.generation):
            code = "input_result_unknown" if write else "dungeon_read"
            raise TargetRuntimeError(code, "无法确认关卡导航结果，已停止。", {"step": step, "reason": r.get("reason")})
        return result

    def _wait(self, step, data, *, pending=()):
        # Post-fight banners can cover the HUD for longer than a menu transition.
        # Only extend read-only waits, never resubmit a button on a timeout.
        deadline = monotonic() + (25 if step in ("pending", "world") else 7)
        while True:
            value = self._request(step, data)
            if value not in ("wait", "X/root", "X/bounds", "X/disabled", *pending):
                if value.startswith("X/"):
                    raise TargetRuntimeError("dungeon_rejected", "关卡导航界面不匹配，已停止。",
                                             {"step": step, "reason": value})
                return value
            if monotonic() >= deadline:
                raise TargetRuntimeError("dungeon_timeout", "等待关卡界面超时。", {"step": step, "reason": value})
            sleep(.10)

    def _once(self, step, data, expected):
        value = self._request(step, data, write=True)
        if value != expected:
            raise TargetRuntimeError("dungeon_rejected", "关卡导航操作未获确认，已停止。",
                                     {"step": step, "reason": value})

    def _open_menu(self, key):
        if self.ui:
            if key != "f2":
                raise ValueError("Expected guide key")
            self._once("guide_key", cmd("open_guide"), "released")
            return
        # F and F2 are targeted window keys. Keep the handoff independent of
        # the desktop pointer and always release the key, including on pause.
        def cursor():
            return self._request("cursor", query.MENU_CURSOR, write=True)

        for _ in range(3):
            if cursor() != "world":
                raise TargetRuntimeError("dungeon_changed", "打开菜单前游戏输入状态已改变。")
            sleep(.004)
        self._check()
        self.session.key_down(key)
        start = monotonic()
        try:
            while monotonic() - start < .09:
                if cursor() not in ("world", "switching", "menu"):
                    break
                sleep(.004)
        finally:
            self.session.key_up(key)
        while monotonic() - start < 1.5:
            if cursor() not in ("world", "switching"):
                break
            sleep(.004)

    def _open(self):
        page = self._wait("start", self.guide.INSPECT)
        if page == "world":
            self._open_menu("f2")
            page = self._wait("guide", self.guide.INSPECT, pending=("world",))
        phase, identifier = page.split("|")
        owner = _number(identifier)
        if phase == "guide":
            self._once("open", self.guide.open_book(owner), "opened")
        elif phase != "book":
            raise ValueError("Unexpected guide")
        sheet, entries = parse_catalog(self._wait("catalog", self.guide.catalog(owner)))
        return owner, sheet, entries

    def _go(self, owner, sheet, entry):
        def card(step):
            return self.guide.card(owner, sheet, entry, step)

        self._once("category", card("category"), "selected")
        ready = self._wait("card", card("ready"))
        if ready == "scroll":
            self._once("scroll", card("scroll"), "scrolled")
            ready = self._wait("card", card("ready"), pending=("scroll",))
        if ready != "ready":
            raise TargetRuntimeError("dungeon_card", "目标关卡卡片不可用。")
        if self.ui:
            # The virtualized list may briefly report the old card before its animation settles.
            sleep(.25)
            if self._wait("stable_card", card("ready")) != "ready":
                raise TargetRuntimeError("dungeon_card", "关卡卡片位置尚未稳定。")
        self._once("go", card("go"), "going")
        return self._wait("destination", self.guide.destination(entry))

    def _sampler(self):
        if self.ui:
            from .public_navigation import _StandReader, _StandSampler

            return _StandSampler(_StandReader(self.ui.host))
        return self.session.motion_sampler(interaction=True, timeout_ms=500)

    def _land(self, expected):
        # Actor position changes several seconds before input returns. Wait for
        # three consecutive stationary, grounded samples and the ordinary HUD.
        sampler = self._sampler()
        previous, stable = None, 0
        # A single missed 10 Hz slot exceeds the sampler's 150 ms continuity
        # limit. Leave headroom during level streaming without weakening checks.
        for state in sampler.stream(hz=24, duration_ms=60000):
            self._check()
            generation = state["sample"].get("generation")
            if generation is not None and generation != self.generation:
                raise TargetRuntimeError("dungeon_changed", "传送期间桥接会话已改变。")
            if generation is None or not controlled(state):
                previous, stable = None, 0
                continue
            actual = feet(state)
            stable = stable + 1 if previous is not None and dist(previous, actual) < 3 else 1
            previous = actual
            if stable < 3 or self._request("land", self.guide.LANDING) != "world":
                continue
            self._check(verify=True)
            xy, dz = dist(actual[:2], expected[:2]), actual[2] - expected[2]
            if xy <= 100 and abs(dz) <= 150:
                return dict(actual_cm=actual, error_xy_cm=xy, delta_z_cm=dz)
        raise TargetRuntimeError("dungeon_unconfirmed", "已提交快速移动，未确认角色在关卡入口落地。")

    def run(self, target):
        owner, sheet, entries = self._open()
        if not target:
            return dict(status="catalog", entries=[asdict(e) for e in entries])
        entry = choose(entries, target)
        stamp = self._go(owner, sheet, entry)
        if stamp == "levels":
            self._check(verify=True)
            return dict(status="level_select", **asdict(entry))
        destination = _spawn(stamp)
        self._once("submit", self.guide.destination(entry, submit=stamp), "submitted")
        try:
            receipt = self._land(destination["expected_cm"])
        except TargetRuntimeError as exc:
            exc.detail.update(submitted=True, group_id=entry.group_id, **destination)
            raise
        return dict(status="landed", **asdict(entry), **destination, **receipt)


def navigate_dungeon(session, target=""):
    """Accept an exact localized group name or ID. An empty target opens the catalog only."""
    if type(target) not in (str, int) or (type(target) is int and not 0 < target < 2**31):
        raise TargetRuntimeError("dungeon_invalid", "请填写关卡名称或编号。")
    with open_training(session, "navigate") as ui:
        try:
            return DungeonTrip(session, ui=ui).run(str(target).strip())
        except ValueError as exc:
            raise TargetRuntimeError("dungeon_data", "无法验证历练目录或地图目标。") from exc
