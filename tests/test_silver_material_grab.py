"""Recorded inputs from the PC roof tests. No live game needed."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from plans.silver_city.src.services import material_collection as m, material_grab as grab


SAND = m.Point(1411008, 41030002, (56561, 95586, 36118), 1010403, 100001002004, 100001002004)
IDLE = grab.Frame("normal", False, 2, 1, -1, (56556.78, 96121.94, 36039.27),
                  (56626.54, 96344.05, 36097.83), -89.94, -8, 192.)
AIM = replace(IDLE, mode="focus", held=True, camera=(56614.87, 96226.12, 36074.37), yaw=-94.83, pitch=3.96)
# Elevate the fixture for the hold tests. The recorded low anchor is now walk-up only.
HIGH = replace(SAND, xyz=(56561, 95586, 36214))
HIGH_AIM = replace(AIM, pitch=AIM.pitch+AIM.error(HIGH.xyz)[0])


def line(v):
    return ",".join(map(str, [v.mode, int(v.held), v.count, v.status, v.stat,
                              *v.position, *v.camera, v.yaw, v.pitch, v.height]))


def test_calibrated_shoulder_parallax():
    dp, dy = AIM.error(SAND.xyz)
    assert abs(dp) < .1 and abs(dy) < .1
    assert abs(AIM.yaw+89.55) > 5
    assert grab._parse(line(AIM)) == AIM
    assert replace(AIM, camera=(0, 0, 0), yaw=-179).error((-100, 1, 0))[1] == pytest.approx(-1.573, abs=.001)


@pytest.mark.parametrize("text", [None, "blocked", "focus,1", line(AIM).replace("3.96", "nan")])
def test_bad_frame_is_never_a_receipt(text):
    with pytest.raises(m.TargetRuntimeError):
        grab._parse(text)


@pytest.fixture
def rig(monkeypatch):
    events = []
    frames = []
    time = [0.]
    monkeypatch.setattr(grab, "monotonic", lambda: time[0])
    monkeypatch.setattr(grab, "sleep", lambda dt: time.__setitem__(0, time[0]+dt))
    monkeypatch.setattr(grab.background_camera, "_status", lambda pid: {"generation": 7})
    guard = SimpleNamespace(pid=1, camera=True, service={"generation": 7}, check_manual_keys=lambda: None,
                            bound=lambda: None, send=lambda k, v: events.append((k, v)))
    turns = []

    def turn(goal, *, auto_release_alt):
        assert not auto_release_alt
        turns.append(goal)
        events.append("turn")

    session = SimpleNamespace(turn_camera=turn)

    def hud_check(target, *, auto_release_alt):
        assert target is session and not auto_release_alt
        return SimpleNamespace(check=lambda: events.append("hud"))

    monkeypatch.setattr(grab.background_camera, "BackgroundCamera", hud_check)
    rig = SimpleNamespace(guard=guard, session=session, frames=frames, events=events,
                          owner=grab.Grab(guard, HIGH, 77), release_failures=0, press=line(IDLE),
                          clock=time, turns=turns)

    def exchange(pid, data, *, operation, mutating, **kwargs):
        assert pid == 1
        if operation == "grab_release":
            assert mutating and data.startswith(b"KEY_RELEASE LK_Key_Mouse0 ")
            events.append("up")
            if rig.release_failures:
                rig.release_failures -= 1
                raise m.TargetRuntimeError("timeout", "release")
            return dict(ok=True, command="key_release", released=True, key="LK_Key_Mouse0")
        if operation == "grab_press":
            assert mutating and b"ESPInputTriggerType.Pressed" in data and b"EnterAbsorb" in data
            events.append("down")
            if isinstance(rig.press, Exception):
                raise rig.press
            return dict(ok=True, result=rig.press)
        assert not mutating and b"SimulateLogicKeyInput" not in data
        value = frames.pop(0) if frames else HIGH_AIM
        if isinstance(value, Exception):
            raise value
        return dict(ok=True, result=line(value))

    monkeypatch.setattr(grab.bridge_io, "exchange", exchange)
    return rig


def test_hold_follows_camera_until_credit_and_returns_idle(rig):
    rig.frames.extend([IDLE, IDLE, replace(IDLE, mode="focus")])
    rig.frames.extend([replace(AIM, yaw=-89, pitch=16)]*11)
    rig.frames.extend([AIM, replace(AIM, count=3, status=3, stat=3), replace(IDLE, count=3, status=3)])
    assert rig.owner.run(rig.session) == "bag_increased"
    assert rig.events[:2] == ["turn", "down"] and rig.events[-2:] == ["up", ("look", (0., 0.))]
    assert rig.turns[0].tolerance == 3.
    assert rig.events[2][1][0] < 0 and rig.events[2][1][1] < 0
    assert not rig.frames


def test_near_turn_keeps_hud_check_and_skips_precision_settle(rig):
    aligned = replace(IDLE, yaw=-92, pitch=13.5)
    rig.frames.extend([aligned, aligned, replace(HIGH_AIM, count=3), replace(aligned, count=3)])
    assert rig.owner.run(rig.session) == "bag_increased"
    assert rig.events == ["hud", "down", "up"]
    assert not rig.turns and not rig.frames
    assert rig.clock[0] == pytest.approx(.04)  # immediate idle read after release


def test_near_turn_checks_binding_and_stock_again_before_press(rig, monkeypatch):
    aligned = replace(IDLE, yaw=-92, pitch=13.5)
    rig.frames.extend([aligned, replace(aligned, count=3)])
    assert rig.owner.run(rig.session) == "instance_changed"
    assert rig.events == ["hud"]

    def blocked(*a, **kw):
        raise m.TargetRuntimeError("camera_alt_active", "expanded")

    monkeypatch.setattr(grab.background_camera, "BackgroundCamera", blocked)
    rig.frames.append(aligned)
    with pytest.raises(m.TargetRuntimeError, match="expanded"):
        rig.owner.run(rig.session)
    assert rig.events == ["hud"]


def test_near_turn_does_not_press_after_camera_drift(rig):
    aligned = replace(IDLE, yaw=-92, pitch=13.5)
    rig.frames.extend([aligned, replace(aligned, yaw=-15)])
    assert rig.owner.run(rig.session) == "aim_changed"
    assert rig.events == ["hud"]


def test_first_confirmed_focus_frame_can_steer_and_late_idle_waits(rig):
    focus = replace(HIGH_AIM, yaw=-90.)
    rig.frames.extend([IDLE, IDLE, replace(focus, held=False), focus, replace(focus, count=3),
                       replace(focus, held=False), replace(IDLE, count=3)])
    assert rig.owner.run(rig.session) == "bag_increased"
    assert rig.events[:2] == ["turn", "down"]
    assert rig.events[2][0] == "look" and rig.events[2][1][1] < 0
    assert rig.events[3:] == ["up", ("look", (0., 0.))]
    assert rig.clock[0] == pytest.approx(.16) and not rig.frames


def test_focus_start_with_excessive_angle_never_steers_away(rig):
    rig.frames.extend([replace(HIGH_AIM, yaw=90.)]*16)
    assert rig.owner.hold(IDLE) == "aim_changed"
    assert rig.events == ["down", "up"]


def test_high_target_credit_can_still_take_over_two_seconds(rig):
    rig.frames.extend([HIGH_AIM]*55 + [replace(HIGH_AIM, count=3)])
    assert rig.owner.hold(IDLE) == "bag_increased"
    assert rig.clock[0] > 2.2 and rig.events == ["down", "up"]


def test_deadline_and_esc_both_release(rig):
    assert rig.owner.hold(IDLE) == "no_pickup"
    assert rig.events == ["down", "up"]
    rig.frames.append(m.TargetRuntimeError("movement_interrupted", "Esc"))
    with pytest.raises(m.TargetRuntimeError, match="Esc"):
        rig.owner.hold(IDLE)
    assert rig.events == ["down", "up", "down", "up"]


def test_uncertain_press_not_replayed(rig):
    rig.press = m.TargetRuntimeError("input_result_unknown", "lost")
    rig.release_failures = 1
    with pytest.raises(m.TargetRuntimeError, match="lost"):
        rig.owner.hold(IDLE)
    assert rig.events == ["down", "up", "up"]


def test_double_release_failure_is_terminal(rig):
    rig.release_failures = 2
    rig.frames.append(replace(AIM, count=3))
    with pytest.raises(m.TargetRuntimeError) as err:
        rig.owner.hold(IDLE)
    assert err.value.code == "grab_release_unknown"


def test_no_press_when_already_focused_or_gone(rig):
    rig.frames.append(AIM)
    with pytest.raises(m.TargetRuntimeError):
        rig.owner.run(rig.session)
    rig.frames.append(replace(IDLE, status=-1, stat=3))
    assert rig.owner.run(rig.session) == "instance_changed"
    assert not rig.events


def test_refused_press_is_not_an_owned_hold(rig):
    rig.press = "not_ready"
    assert rig.owner.hold(IDLE) == "instance_not_ready"
    assert "up" not in rig.events


def test_snail_never_enters_aim_or_hold(rig):
    point = replace(HIGH, item=41030004)
    owner = grab.Grab(rig.guard, point, 77)
    assert owner.run(rig.session) == "contact_required"
    assert owner.hold(IDLE) == "contact_required"
    assert not rig.events


def test_low_target_and_arrival_height_change_cannot_press(rig):
    low = grab.Grab(rig.guard, SAND, 77)
    rig.frames.append(IDLE)
    assert low.run(rig.session) == "contact_required"
    assert low.hold(IDLE) == "contact_required"
    assert not rig.events
    # A final live check may observe a changed stance after the last read.
    rig.press = "contact_required"
    assert rig.owner.hold(IDLE) == "contact_required"
    assert "up" not in rig.events


@pytest.mark.parametrize("height", [140., 175., 192., 215.5])
def test_strict_height_uses_feet_and_unmodified_anchor(height):
    plant = replace(SAND, item=41030001)
    threshold = plant.xyz[2]-height*6/5
    assert not grab.high_target(plant, threshold, height)
    assert not grab.high_target(plant, threshold+1, height)
    assert not grab.high_target(plant, plant.xyz[2]+500, height)
    assert grab.high_target(plant, threshold-.1, height)
    for invalid in [None, 0, -10, float("nan")]:
        with pytest.raises(m.TargetRuntimeError):
            grab.high_target(plant, threshold, invalid)
