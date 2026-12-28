"""Ground-walk ownership transitions. No real game or keyboard required."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import navigation_combat as handoff
from plans.silver_city.src.services.combat import live
from plans.silver_city.src.services.combat.solo import SoloOptions
from test_silver_navigation_interrupt import END, interrupt, route, scene, trip
from silver_combat_support import frame as sample, io, old_entry


@pytest.fixture
def automatic(trip, monkeypatch):
    trip.auto_combat = handoff.combat_options(True)
    trip.record = False
    trip.on_arrived = Mock()
    monkeypatch.setattr(handoff, "sleep", lambda _: None)
    return trip


def test_only_one_explicit_policy():
    assert handoff.combat_options(False, lambda _: True) is None
    chosen = SoloOptions(auto_ultimate=False)
    assert handoff.combat_options(chosen) is chosen
    for enabled, callback in [(1, None), ("auto", None), (True, Mock()), (chosen, Mock())]:
        with pytest.raises(ValueError):
            handoff.combat_options(enabled, callback)


@pytest.mark.parametrize("trigger", ["navigation_combat", "drive_expired"])
def test_late_flag_and_late_exit_are_observed_before_rejoining(automatic, monkeypatch, trigger):
    t = automatic
    game = t.session
    active = (585., 0., 0.)
    recovered = (688., 146., 0.)
    def walk(path, action):
        if t.walk.call_count == 1:
            game.live = scene(active, combat=True)
            raise TargetRuntimeError(trigger, "released", dict(input_released=True, station_cm=585.))
        assert path.points_cm[0] == recovered
        game.live = scene(END)
    t.walk.side_effect = walk
    def battle(target, options, **kwargs):
        assert target is game.target and options is t.auto_combat
        assert kwargs["expected_generation"] == 1
        kwargs["check"]()
        if fight.call_count == 1:
            return dict(reason="transition", frames=0)
        # The world clears its flag after the attack policy has already stopped.
        original = game.stream
        def delayed(**options):
            game.stream = original
            for _ in range(12):
                yield game.frame(game.live)
            game.live = scene(recovered)
            yield from original(**options)
        game.stream = delayed
        return dict(reason="outside_fight", frames=120)
    fight = Mock(side_effect=battle)
    monkeypatch.setattr(live, "run_solo", fight)
    result = t.run(END)
    assert t.walk.call_count == fight.call_count == 2
    assert result["encounters"][0]["trigger"] == trigger
    assert result["encounters"][0]["feet_cm"] == list(recovered)
    assert t.on_arrived.call_count == 1
    assert not t.nav.update.called
    stages = [call.args[0]["stage"] for call in t.listener.call_args_list]
    assert [s for s in stages if s.startswith(("combat_", "walk_"))] == [
        "combat_start", "combat_end", "combat_recovered", "walk_interrupted", "walk_resumed"]


def test_separate_fights_do_not_use_walk_retry_budget(automatic, monkeypatch):
    t = automatic
    def walk(path, action):
        if t.walk.call_count <= 4:
            t.session.live = scene((t.walk.call_count * 240., 0., 0.), combat=True)
            raise TargetRuntimeError("navigation_combat", "fight", dict(input_released=True, station_cm=240.))
        t.session.live = scene(END)
    t.walk.side_effect = walk
    def battle(*args, **kw):
        t.session.live["world"]["in_combat"] = False
        return dict(reason="outside_fight", frames=8)
    monkeypatch.setattr(live, "run_solo", battle)
    result = t.run(END)
    assert [f["encounter"] for f in result["encounters"]] == [1, 2, 3, 4]
    assert t.walk.call_count == 5 and t.on_arrived.call_count == 1


def test_displaced_after_battle_requires_new_plan(automatic, monkeypatch):
    t = automatic
    interrupt(t)
    displaced = (585., -1028., 0.)
    locate = t.nav.locate.side_effect
    def update(*args, **kwargs):
        t.nav.locate.side_effect = lambda *a, **k: dict(locate(*a, **k), route_revision=9)
        return route(displaced, 9)
    t.nav.update.side_effect = update
    def battle(*args, **kwargs):
        t.session.live = scene(displaced)
        return dict(reason="outside_fight", frames=76)
    monkeypatch.setattr(live, "run_solo", battle)
    result = t.run(END)
    assert result["encounters"][0]["displacement_cm"] == 1028.
    assert t.nav.update.call_args.args == (8, list(displaced))
    assert t.walk.call_args.args[0].revision == 9 and t.walk.call_args.args[0].points_cm[-1] == END


@pytest.mark.parametrize("failure,code", [
    ("menu", "navigation_combat_stopped"), ("duration", "navigation_combat_stopped"),
    ("outside_fight", "navigation_not_ready"), ("changed", "motion_target_changed"),
    ("manual", "movement_interrupted"), ("generation", "navigation_state_lost")])
def test_abort_without_second_drive_or_interaction(automatic, monkeypatch, failure, code):
    t = automatic
    interrupt(t)
    def battle(*args, **kwargs):
        if failure == "changed":
            t.session.target.binding.pid += 1
        if failure == "manual":
            t.check_keys.side_effect = TargetRuntimeError("movement_interrupted", "Esc")
        if failure == "generation":
            t.session.live = scene(END)
            t.session.live["sample"]["generation"] = 2
        kwargs["check"]()
        return dict(reason="outside_fight" if failure == "generation" else failure, frames=1)
    monkeypatch.setattr(live, "run_solo", battle)
    with pytest.raises(TargetRuntimeError) as err:
        t.run(END)
    assert err.value.code == code
    assert not t.encounters and not t.on_arrived.called and t.walk.call_count == 1


@pytest.mark.parametrize("code,released", [
    ("navigation_combat", False), ("navigation_combat", None),
    ("input_result_unknown", True), ("movement_interrupted", True)])
def test_automated_combat_never_takes_uncertain_input(automatic, monkeypatch, code, released):
    fight = Mock()
    monkeypatch.setattr(live, "run_solo", fight)
    interrupt(automatic, code=code, released=released)
    with pytest.raises(TargetRuntimeError) as err:
        automatic.run(END)
    assert err.value.code == code
    fight.assert_not_called()


def test_fight_during_final_settling_has_its_own_release(automatic, monkeypatch):
    t = automatic
    def coast(path, action):
        if t.walk.call_count == 1:
            t.walks.append(dict(released=True, progress_cm=500.))
            t.session.live = scene((500., 15., 0.), combat=True)
        else:
            t.session.live = scene(END)
    def finish(*args, **kwargs):
        t.session.live = scene((503., 2., 0.))
        return dict(reason="transition", frames=9)
    t.walk.side_effect = coast
    monkeypatch.setattr(live, "run_solo", finish)
    result = t.run(END)
    assert result["ok"] and t.walk.call_count == 2 and t.on_arrived.call_count == 1
    assert result["encounters"][0]["start_cm"] == [500., 15., 0.]


@pytest.mark.parametrize("cause", ["generation", "manual", "exit", "late"])
def test_real_solo_loop_respects_navigation_guard(monkeypatch, cause, io, old_entry):
    _, target = old_entry
    check = Mock()
    io.frames = [sample()]
    io.info["bridge_generation"] = 2 if cause == "generation" else 1
    request = io.request

    def exchange(method, params, **kwargs):
        if method == "data.batch":
            if cause == "manual":
                check.side_effect = TargetRuntimeError("movement_interrupted", "stop in flight")
            if cause == "late":
                raise TargetRuntimeError("public_sample_changed", "scene changed")
        return request(method, params, **kwargs)

    monkeypatch.setattr(io, "request", exchange)

    def execute():
        return live.run_solo(target, SoloOptions(), check=check, expected_generation=1, duration_s=2)

    if cause == "exit":
        result = execute()
        assert result["reason"] == "outside_fight" and result["frames"] == 1
        assert io.presses == [2] and check.call_count >= 4
    else:
        with pytest.raises(TargetRuntimeError) as exc:
            execute()
        assert exc.value.code == {"manual": "movement_interrupted", "generation": "combat_target_changed",
                                  "late": "public_sample_changed"}[cause]
        assert not io.presses
        if cause == "generation":
            assert not io.calls
    assert io.closed


@pytest.mark.parametrize("invalid", ["feet", "retry", "window"])
def test_bad_fresh_read_or_rebound_window_cannot_issue_an_attack(automatic, monkeypatch, invalid):
    t = automatic
    interrupt(t)
    t.session.target.binding.hwnd = 1
    def invalidate(frame):
        if invalid == "feet":
            frame["pose"] = None
        elif invalid == "window":
            t.session.target.binding.hwnd += 1
    t.session.final_change = invalidate
    def first_observation(*args, **kwargs):
        t.session.live["world"] = None
        t.session.live["sample"]["error"] = "read_failed"
        return dict(reason="transition", frames=0)
    fight = Mock(side_effect=first_observation)
    monkeypatch.setattr(live, "run_solo", fight)
    with pytest.raises(TargetRuntimeError) as exc:
        t.run(END)
    assert exc.value.code == ("motion_target_changed" if invalid == "window" else "navigation_state_lost")
    assert fight.call_count == int(invalid == "retry")
    assert not t.on_arrived.called and t.walk.call_count == 1


def test_recording_is_attached_to_the_same_arrival(automatic, monkeypatch, tmp_path):
    t = automatic
    interrupt(t)
    monkeypatch.chdir(tmp_path)
    t.record = True
    def battle(*args, **kwargs):
        kwargs["log"](dict(at_ms=12, action="attack"))
        t.session.live = scene((625., 14., 0.))
        return dict(reason="outside_fight", frames=1)
    monkeypatch.setattr(live, "run_solo", battle)
    receipt = t.run(END)["encounters"][0]
    assert receipt["recording"] == t.on_arrived.call_args.args[0]["encounters"][0]["recording"]
    log, = (tmp_path / "logs/silver_city/combat").glob("walk-*.jsonl")
    assert str(log) == receipt["recording"] and '"at_ms":12' in log.read_text(encoding="utf8")
