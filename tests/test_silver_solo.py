"""No live connection or OS input. Exercise the complete solo control loop."""
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from packages.aura_core.scheduler.validation import InputValidator
from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services.combat import live
from plans.silver_city.src.services.combat.defense import Enemy, Frame
from plans.silver_city.src.services.combat.query import parse_frame
from plans.silver_city.src.services.combat.solo import SoloOptions, SoloPolicy
from tools.silver_defense_replay import replay
from silver_combat_support import commands, frame as sample, io, old_entry, warning_frame


def mob(distance=120, uid=1, color="none", hp=1., angle=0, height=0):
    return Enemy(uid, 200 + uid, color, distance, hp, angle, height)


def frame(t, *enemies, **overrides):
    return replace(Frame(t, "test", 1001, enemies, True, True, True, can_attack=True,
                         can_move=True, can_skill=True, can_ultimate=True), **overrides)


def test_single_character_sequence():
    rule = SoloPolicy(SoloOptions())
    assert rule.step(frame(0, mob(470, angle=88))).direction == 2
    assert rule.step(frame(90, mob(305, angle=-43))).direction == 7
    assert rule.step(frame(185, mob())).action == "ultimate"
    assert rule.step(frame(185, mob())) is None
    assert rule.step(frame(200, mob())) is None
    assert rule.step(frame(550, mob())).action == "attack"
    assert rule.step(frame(800, mob())).action == "attack"
    assert rule.step(frame(1010, mob(), can_ultimate=False)).action == "attack"
    assert rule.step(frame(1250, mob())).action == "attack"
    assert rule.step(frame(1660)) is None
    assert rule.step(frame(1800, mob(), pawn=1002)) is None
    assert rule.stop_reason == "character_changed"


@pytest.mark.parametrize("first,second", [
    ("skill", "skill"), ("skill", "ultimate"), ("ultimate", "skill"), ("ultimate", "ultimate"),
])
def test_five_second_cast_interval_survives_target_change_and_reset(first, second):
    rule = SoloPolicy(SoloOptions())
    assert rule.step(frame(0, mob(), can_ultimate=first == "ultimate")).action == first
    assert rule.step(frame(400, mob(), can_ultimate=False)).action == "attack"
    rule.reset()
    assert rule.step(frame(4999, mob(uid=2), can_attack=False, can_ultimate=second == "ultimate")) is None
    assert rule.step(frame(5000, mob(uid=2), can_ultimate=second == "ultimate")).action == second


def test_repeated_ready_skill_leaves_room_for_basic_attacks():
    rule = SoloPolicy(SoloOptions(auto_ultimate=False))
    actions = [(t, a.action) for t in range(0, 10201, 20) if (a := rule.step(frame(t, mob())))]
    casts = [t for t, a in actions if a == "skill"]
    assert len(casts) == 3
    assert all(b-a >= 5000 for a, b in zip(casts, casts[1:]))
    assert sum(a == "attack" for _, a in actions) > 30


@pytest.mark.parametrize("color,expected", [("yellow", "parry"), ("red", "dodge")])
def test_cast_interval_does_not_block_defense(color, expected):
    policy = SoloPolicy(SoloOptions())
    assert policy.step(frame(0, mob())).action == "ultimate"
    actions = [a.action for t in range(50, 901, 50) if (a := policy.step(frame(t, mob(color=color))))]
    assert actions == [expected]
    assert policy.step(frame(1000, mob())).action == "attack"


def test_nearest_then_keep_target_and_reselect():
    rule = SoloPolicy(SoloOptions(auto_skill=False, auto_ultimate=False))
    assert rule.step(frame(0, mob(750), mob(150, 2))).enemy.uid == 2
    assert rule.step(frame(200, mob(110), mob(175, 2))).enemy.uid == 2
    assert rule.step(frame(400, mob(120), mob(100, 2, hp=0))).enemy.uid == 1
    assert rule.step(frame(600, mob(250, 2, height=800), mob(80, hp=None))) is None
    assert rule.step(frame(800, mob(600), can_move=False)) is None
    assert rule.step(frame(1000, mob(600, angle=None))) is None
    assert rule.step(frame(1200, mob(170, color="blue"))).action == "attack"
    assert rule.step(frame(1400, mob(), blocked="busy")) is None
    assert rule.step(frame(1600, mob(), can_attack=False)) is None


@pytest.mark.parametrize("color,expected", [("yellow", "parry"), ("red", "dodge")])
def test_other_monster_can_preempt_chase_and_attacks(color, expected):
    rule = SoloPolicy(SoloOptions())
    assert rule.step(frame(0, mob(440), mob(590, 2))).action == "approach"
    actions = []
    for t in range(50, 1001, 50):
        result = rule.step(frame(t, mob(), mob(175, 2, color)))
        if result:
            actions.append((result.action, result.enemy.uid))
    assert actions == [(expected, 2)]
    assert rule.step(frame(1050, mob())).action == "ultimate"


def test_ranged_windup_reserves_click_time_while_fighting_a_different_enemy():
    rule = SoloPolicy(SoloOptions())
    assert rule.step(frame(0, mob(500), mob(710, 2))).action == "approach"
    for i in range(8):
        shooter = replace(mob(710+i*10, 2, "red"), position=(710+i*10, 0))
        near = mob(450 if i < 5 else 125)
        action = rule.step(frame(50+i*50, near, shooter, position=(0, 0)))
        if i < 5:
            assert action.action == "approach"
        elif i < 7:
            assert action is None
        else:
            assert action.action == "dodge" and action.enemy.uid == 2
            assert action.trigger == "retreat"
    assert rule.step(frame(700, mob(), mob(120, 2, "red", hp=0))).action == "ultimate"


def test_approach_stops_if_blocked_and_handles_progress():
    rule = SoloPolicy(SoloOptions())
    for i in range(30):
        assert rule.step(frame(i * 100, mob(600 if i < 12 else 510))).action == "approach"
    assert rule.step(frame(3300, mob(510))) is None
    assert rule.stop_reason == "approach_stalled"


@pytest.mark.parametrize("angle,expected", [(22, 1), (-22, 7)])
def test_correct_slow_sliding_near_sector_boundary_without_extending_deadline(angle, expected):
    rule = SoloPolicy(SoloOptions())
    for t in range(0, 2000, 50):
        action = rule.step(frame(t, mob(401-min(24,t/75), angle=angle), position=(t*.02, 0), skill=-1))
        assert action.direction == (0 if t < 750 else expected)
    assert rule.step(frame(2000, mob(377, angle=angle), position=(40,0))) is None
    assert rule.stop_reason == "approach_stalled"


def test_corrective_turn_does_not_interrupt_a_cast_or_a_real_advance():
    for skill, speed in ((123, 0.), (-1, .2)):
        rule = SoloPolicy(SoloOptions())
        for t in range(0, 1250, 50):
            assert rule.step(frame(t, mob(405, angle=22), position=(speed*t,0), skill=skill)).direction == 0


@pytest.mark.parametrize("color,action", [("yellow", "parry"), ("red", "dodge")])
def test_warned_approach_yields_to_defense_then_recovers(color, action):
    rule = SoloPolicy(SoloOptions())
    assert rule.step(frame(0, mob(640))).action == "approach"
    for i, distance in enumerate([472, 425, 385, 320, 280], 1):
        assert rule.step(frame(100 * i, mob(distance, color=color))).action == "approach"
    assert rule.step(frame(600, mob(210, color=color))).action == action
    assert not rule.approaching
    assert rule.step(frame(700, mob(500))) is None
    assert rule.step(frame(850, mob(500))).action == "approach"


@pytest.mark.parametrize("interruption", [frame(60), frame(60, mob(110)), frame(60, mob(499, uid=2)),
                                           frame(60, mob(499, angle=-91)), frame(60, mob(499), can_move=False),
                                           frame(60, mob(499), blocked="action_locked")])
def test_duplicate_retains_only_compatible_pursuit(interruption):
    rule = SoloPolicy(SoloOptions())
    assert rule.step(frame(0, mob(600, angle=21))).direction == 0
    assert rule.step(frame(60, mob(500, angle=24))).direction == 0
    assert rule.step(frame(60, mob(499, angle=22))) is None and rule.approaching
    assert rule.step(interruption) is None and not rule.approaching
    assert rule.step(frame(60, mob(499, angle=22))) is None and not rule.approaching
    assert rule.step(frame(80, mob(490, angle=32))).direction == 1


@pytest.mark.parametrize("reach,distances", [
    (200, [204, 341, 414, 445, 449, 399, 361, 332, 291]),
    (415, [521, 662, 699, 613, 532, 528, 642, 795, 789, 773, 689, 613, 547]),
])
def test_knockback_while_chasing_does_not_hide_progress(reach, distances):
    # Separate stretches of the same Guard II run, ending outside the
    # initial attack radius but moving closer after the enemy pushed back.
    rule = SoloPolicy(SoloOptions(reach_cm=reach))
    for i, distance in enumerate(distances):
        assert rule.step(frame(i * 275, mob(distance))).action == "approach"
    assert rule.step(frame(len(distances) * 275, mob(145))).action == "ultimate"


def test_retreat_alone_is_not_progress():
    rule = SoloPolicy(SoloOptions())
    for i in range(20):
        assert rule.step(frame(100 * i, mob(300 + 50 * i))).action == "approach"
    assert rule.step(frame(2000, mob(1300))) is None
    assert rule.stop_reason == "approach_stalled"


def test_real_knockback_restores_time_to_approach_but_stationary_damage_does_not():
    rule = SoloPolicy(SoloOptions())
    for i in range(25):
        # Repeated knockbacks during Gravity III, followed by a clear path.
        hits = min(4, max(0, (i - 5) // 3))
        assert rule.step(frame(i * 100, mob(360 + hits * 150), hits=hits)).action == "approach"
    assert rule.step(frame(2500, mob(750), hits=4)).action == "approach"
    assert not rule.stop_reason
    stuck = SoloPolicy(SoloOptions())
    for i in range(21):
        stuck.step(frame(i * 100, mob(550), hits=i))
    assert stuck.stop_reason == "approach_stalled"


def packet(t, distance=100, keys="111111", angle="0"):
    return f"C2|{t}|test|1001|80|1500|1|-1|1|{keys}|1|1234,567,none,{distance},1,{angle},0"


def test_defensive_only_packet_has_no_attack_permissions():
    old = "C1|0|test|1001|80|1500|1|-1|1|111|1|1234,567,none,-,-"
    assert SoloPolicy(SoloOptions()).step(parse_frame(old)) is None
    assert SoloPolicy(SoloOptions()).step(parse_frame(packet(0, keys="111--1"))).action == "attack"
    for bad in (packet(0, angle="nan"), packet(0, angle="181"), packet(1, keys="111"),
                packet(1, keys="111231"), packet(1).replace(",1,0,0", ",1,0,inf")):
        with pytest.raises(ValueError):
            parse_frame(bad)


def test_offline_replay_uses_recorded_distance_and_switches():
    rows = [
        dict(at_ms=0, raw=packet(0, 500, angle=45), options=dict(reach_cm=300, auto_ultimate=False),
             intent=dict(action="approach", enemy=dict(uid=1234), direction=1),
             receipt=dict(command="approach")),
        dict(at_ms=100, raw=packet(.1, 280), intent=dict(action="skill", enemy=dict(uid=1234))),
    ]
    result = replay(rows)
    assert not result["changes"] and result["recorded_inputs"] == {"approach": 1}
    assert result["replay_decisions"] == {"approach": 1, "skill": 1}
    assert replay(rows, disabled=["auto_skill"])["changes"][0]["replay"] == ("attack", 1234)


@pytest.mark.parametrize("scenario", ["normal", "read_only", "disconnected", "menu", "rebind"])
def test_transport_and_movement_cleanup(io, old_entry, monkeypatch, scenario):
    host, target = old_entry
    io.frames = [sample(650), sample(480), sample(ultimate=True), sample(), sample()]
    for row, t in zip(io.frames, [0., .04, .12, .5, .75]):
        row[0]["tick"] = t
    read = host.request

    def exchange(method, params, **kwargs):
        if io.active and method == "data.batch":
            if scenario == "disconnected":
                raise TargetRuntimeError("public_host_unavailable", "No response")
            if scenario == "rebind":
                target.binding.hwnd += 1
            if scenario == "menu":
                io.frames[0][1]["cursor_visible"] = True
        return read(method, params, **kwargs)

    monkeypatch.setattr(host, "request", exchange)
    trace = []
    if scenario in ("disconnected", "rebind", "menu"):
        with pytest.raises(TargetRuntimeError):
            live.run_solo(target, SoloOptions(), host=host)
        assert [k for k, _ in commands(io)] == ["control.start", "control.stop"]
        assert not io.active
        return
    result = live.run_solo(target, SoloOptions(), host=host, observe_only=scenario == "read_only", log=trace.append)
    assert replay(trace)["changes"] == []
    if scenario == "read_only":
        assert not commands(io) and not result["sent"]
    else:
        assert [k for k, _ in commands(io)] == ["control.start", "control.update", "control.stop"] + ["input.tap"]*3
        assert io.presses == [6, 2, 2]
        assert result["sent"] == dict(ultimate=1, attack=2)


@pytest.mark.parametrize("color,expected", [("red", 4), ("yellow", 3)])
def test_continuous_pursuit_across_duplicate_ticks_releases_before_defense(io, old_entry, color, expected):
    host, target = old_entry
    trace = []
    io.frames = [sample(820)]
    io.frames[0][0]["tick"] = 0.
    for i in range(1, 33):
        row = warning_frame(color, 820-i*20)
        row[0]["tick"] = .02*i
        io.frames.extend([row, row])
    result = live.run_solo(target, SoloOptions(), host=host, log=trace.append)
    assert result["decisions"]["approach"] > 12 and io.stops == 1
    names = [k for k, _ in commands(io)]
    assert names.count("control.start") == 1 and names.count("control.update") < 32
    assert names[-2:] == ["control.stop", "input.tap"] and io.presses == [expected]
    assert replay(trace)["changes"] == []


def test_real_time_gap_includes_late_receipt_and_replays(io, old_entry, monkeypatch):
    host, target = old_entry
    trace, presses = [], []
    invoke = host.request

    def delayed(method, params, **kwargs):
        if method == "input.tap" and params["action_id"] in (5, 6):
            presses.append(io.now)
            io.advance(.125)
        if method == "data.batch" and io.now < 20.8:
            row = sample(skill=True, ultimate=bool(presses))
            row[0]["tick"] = (io.now-10)*1.75
            io.frames.append(row)
        return invoke(method, params, **kwargs)

    monkeypatch.setattr(host, "request", delayed)
    result = live.run_solo(target, SoloOptions(), host=host, duration_s=13, log=trace.append)
    assert len(presses) == 3 and result["sent"]["attack"] > 0
    assert [i for i in io.presses if i != 2] == [5, 6, 5]
    assert all(b - a >= 5.125 for a, b in zip(presses, presses[1:]))
    assert replay(trace)["changes"] == []


def test_same_fight_guide_does_not_restart_cast_cooldown(io, old_entry):
    host, target = old_entry
    io.frames = [sample(skill=True)]

    def resume(deadline):
        assert deadline == 55 and not io.active
        io.advance(.6)
        unsafe = sample()
        unsafe[5]["game_state"]["assist_attack"] = True
        io.frames.extend([sample(skill=True), unsafe])
        return True

    result = live.run_solo(target, SoloOptions(), host=host, duration_s=45, resume_guide=resume)
    assert result["reason"] == "assist_not_off" and io.presses == [5, 2]


def test_task_defaults():
    plan = Path(__file__).resolve().parents[1] / "plans/silver_city"
    task = yaml.safe_load((plan / "tasks/auto_combat.yaml").read_text("utf8"))
    exports = yaml.safe_load((plan / "manifest.yaml").read_text("utf8"))["exports"]
    entry = next(a for a in exports["actions"] if a["name"] == "auto_combat")
    ok, args = InputValidator(None).validate_inputs_against_meta(task["meta"]["inputs"], {})
    assert ok and args == {p["name"]: p["default"] for p in entry["parameters"]}
    assert args.keys() == task["steps"]["fight"]["params"].keys()
    assert "auto_interrupt" not in args and args["auto_parry"] and args["auto_dodge"]
    assert task["meta"]["concurrency"] == "exclusive"
    for arg in (dict(reach_cm=False), dict(auto_skill=1), dict(auto_ultimate="false")):
        with pytest.raises(ValueError):
            SoloOptions(**arg)
