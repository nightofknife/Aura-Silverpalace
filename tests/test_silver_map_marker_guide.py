"""Deterministic player movement and progress. No game process or input devices."""
from concurrent.futures import Future
from types import SimpleNamespace

import pytest

from desktop import markers


class Plans:
    def __init__(self):
        self.pending = None
        self.calls = []
        self.unreachable = set()
        self.pin = None

    def clear(self):
        self.pending = None

    def start(self):
        return True

    def submit(self, position, choices, preferred, pins, allow_pin):
        self.calls.append((position, preferred, allow_pin))
        goal = preferred or choices[0]
        pin = self.pin if allow_pin else None
        start = pin["feet_cm"] if pin else position
        self.pending = Future()
        result = dict(status="ok", path=[[start, goal["xyz_cm"]]], pin=pin, devices=[])
        if goal["uid"] in self.unreachable:
            result = dict(status="unreachable")
        self.pending.set_result((goal["uid"], result))


def args(**settings):
    return markers.validate(dict(dict(categories=["宝箱"], district="", priority="", follow=True), **settings))


@pytest.fixture
def guide(monkeypatch):
    points = {k: dict(uid=k, category="宝箱", district="东", zone="临河区" if k=="a" else "哨区",
                      trackable=True, xyz_cm=[x, 0, 0])
              for k, x in (("a", 10000), ("b", 11500), ("c", 13000))}
    points["pin"] = dict(uid="pin", category="图钉", district="东", zone="临河区", trackable=False, xyz_cm=[3000, 0, 0])
    flags = dict(a=False, b=False, c=True)
    reads = []

    def read(pid, ids):
        assert pid == 25
        reads.append(sorted(ids))
        return {uid: flags[uid] for uid in ids}

    monkeypatch.setattr(markers.evidence, "catalog", lambda: points)
    monkeypatch.setattr(markers.evidence, "progress", read)
    monkeypatch.setattr(markers, "read_pins", lambda pid: (True, ()))
    plans = Plans()
    g = markers.Guide(25, plans)
    g.configure(0, args())

    def at(t, x, y=0, z=0, *, movable=True, grounded=True, world="SP_OW_Main", generation=11):
        return g.observe(dict(quality="partial", sample=dict(center_source="player", generation=generation),
                              control=dict(context="world", local_pawn=True, can_move=movable),
                              world=dict(map_id=world), support=dict(grounded=grounded),
                              pose=dict(feet_xyz_cm=[x, y, z], character_yaw=90, yaw=-72)), t)

    return SimpleNamespace(at=at, guide=g, flags=flags, plans=plans, reads=reads)


def test_arrival_alone_never_counts_or_reuses_another_floor(guide):
    near = guide.at
    assert near(0, 8000)["hidden"] == ["c"]
    assert near(.2, 8100)["target"] == "a"
    guide.flags["a"] = True
    assert not near(1, 10000, z=650)["visited"]
    assert not near(2, 10000, world="subworld")["visited"]
    assert not near(3, 10000, movable=False)["visited"]
    assert not near(4, 10000, grounded=False)["visited"]
    assert guide.reads == [["a", "b", "c"]]
    guide.flags["a"] = False
    here = near(5, 10000)
    assert not here["visited"] and here["phase"] == "checked"
    guide.flags["a"] = None
    here = near(6, 10000)
    assert not here["visited"] and here["target"] == "a"
    guide.flags["a"] = True
    here = near(7, 10100)
    assert here["visited"] == ["a"] and here["total"] == 2
    assert near(7.3, 10500)["target"] == "b"
    guide.flags["b"] = True
    done = near(9, 11500)
    assert done["phase"] == "finished" and done["visited"] == ["a","b"]
    assert not done["path"] and not done["target"]


def test_manual_teleport_keeps_hint_then_replans_from_actual_feet(guide):
    guide.plans.pin = dict(name="可用图钉", feet_cm=[9200, 0, 0], marker_cm=[9150, -80, 0])
    guide.at(0, 0)
    before = guide.at(.2, 10)
    assert before["phase"] == "marker_pin" and before["pin"]["marker_cm"] == [9150, -80, 0]
    paused = guide.at(.4, 10, movable=False)
    assert paused["player"] is None and paused["pin"] == before["pin"]
    guide.at(4, 9200, grounded=False)
    assert len(guide.plans.calls) == 1
    guide.at(5, 9212, 8)
    after = guide.at(5.2, 9212, 8)
    assert after["path"][0][0] == [9212, 8, 0] and after["pin"] is None
    assert not guide.plans.calls[-1][-1] and not after["visited"]


def test_unreachable_is_retried_and_never_counted(guide):
    guide.plans.unreachable.update(("a","b"))
    guide.at(0, 500)
    guide.at(.2, 500)
    blocked = guide.at(.4, 500)
    assert blocked["phase"] == "marker_blocked" and blocked["blocked"] == 2 and not blocked["visited"]
    guide.plans.unreachable.clear()
    guide.at(2, 1700)
    assert guide.at(2.2, 1700)["target"] == "a"


def test_defer_and_static_layers_and_new_binding(guide):
    guide.at(0, 8300)
    assert guide.at(.2, 8400)["target"] == "a"
    guide.guide.configure(1, args(defer="a"))
    guide.at(.3, 8400)
    frame = guide.at(.6, 8400)
    assert frame["target"] == "b" and not frame["visited"]
    guide.flags["a"] = True
    assert guide.at(2, 10000)["visited"] == ["a"]
    guide.guide.configure(2, args(categories=["图钉"]))
    frame = guide.at(3, 10000)
    assert not frame["total"] and not frame["target"] and not frame["path"]
    guide.guide.configure(3, args(follow=False))
    assert guide.at(4, 10000)["visited"] == ["a"]
    guide.flags["a"] = guide.flags["c"] = False
    fresh = guide.at(5, 10000, generation=12)
    assert not fresh["visited"] and not fresh["hidden"] and fresh["total"] == 3


def test_config_change_discards_stale_plans_and_deviation_replans(guide):
    guide.at(0, 8500)
    guide.guide.configure(1, args(priority="b"))
    guide.at(.1, 8500)
    assert guide.at(.2, 8500)["target"] == "b"
    guide.at(1, 8500, y=700)
    assert len(guide.plans.calls) == 2
    guide.at(2.1, 8500, y=750)
    assert len(guide.plans.calls) == 3 and guide.plans.calls[-1][0] == [8500,750,0]


def test_overlay_does_not_start_navigation(guide):
    guide.guide.configure(1, args(follow=False))
    frame = guide.at(0, 10000)
    assert frame["player"] == [10000,0,0] and frame["yaw"] == 90
    assert not frame["path"] and not guide.plans.calls
    guide.flags["a"] = True
    assert not guide.at(2,10000)["visited"]


def test_shorten_route_as_player_advances_and_clear_at_target(guide):
    guide.at(0, 8000)
    assert guide.at(.3, 8100)["walk_m"] == 19
    moving = guide.at(.7, 9000)
    assert moving["walk_m"] == 10 and moving["path"][0][0] == [9000, 0, 0]
    arrived = guide.at(1.4, 9990)
    assert not arrived["visited"] and not arrived["path"] and arrived["target"] == "a"


def test_pin_snapshot_can_recover_without_user_restarting(guide, monkeypatch):
    pin = dict(name="可用图钉", feet_cm=[9200, 0, 0], marker_cm=[9150, -80, 0])
    states = iter([(False, ()), (True, (SimpleNamespace(unlocked=True, summary=lambda: pin),))])
    monkeypatch.setattr(markers, "read_pins", lambda pid: next(states))
    guide.at(0, 0)
    assert guide.at(.2, 100)["phase"] == "walking"
    guide.plans.pin = pin
    assert guide.at(3.1, 150)["phase"] == "planning"
    assert guide.at(3.3, 150)["pin"] == pin


def test_ending_a_partial_route_is_not_arrival_or_evidence(guide):
    guide.at(0, 8000)
    guide.at(.2, 8200)
    guide.guide.route.update(partial=True, goal_cm=[9000,0,0], path=[[[8000,0,0],[9000,0,0]]])
    guide.flags["a"] = True
    handoff = guide.at(1, 9000)
    assert handoff["phase"] == "marker_approach" and not handoff["path"]
    assert not handoff["visited"] and handoff["target"] == "a"
    assert guide.reads == [["a", "b", "c"]]
    assert guide.at(2, 10000)["visited"] == ["a"]


def test_area_switch_removes_other_targets_and_restores_visit_history(guide):
    guide.guide.configure(1, args(zone="临河区", district="东"))
    assert guide.at(0, 8000)["total"] == 1
    assert guide.reads == [["a"]]
    guide.flags["a"] = True
    assert guide.at(2, 10000)["visited"] == ["a"]
    guide.guide.configure(2, args(zone="哨区"))
    switched = guide.at(3, 10000)
    assert guide.reads[-1] == ["b","c"]
    assert switched["hidden"] == ["c"] and not switched["visited"]
    assert guide.at(3.2, 10000)["target"] == "b"
    guide.guide.configure(3, args(zone="临河区"))
    assert guide.at(4,10000)["visited"] == ["a"]
    with pytest.raises(ValueError):
        args(zone="未收录")


def test_motion_frame_has_independent_camera_and_character_headings(guide):
    guide.guide.configure(1, args(follow=False))
    assert guide.at(0, 0)["moving"] is False
    motion = guide.at(.2, 100)
    assert motion["moving"] and motion["yaw"] == 90 and motion["camera_yaw"] == -72
    assert not guide.at(.4, 102)["moving"]
    assert not guide.at(.6, 9900)["moving"]
    pause = guide.at(.8, 9900, movable=False)
    assert pause["camera_yaw"] is None and not pause["moving"]
