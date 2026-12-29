"""Offline only; real host constructor replaced on every execution path."""
from copy import deepcopy
import json
from unittest.mock import Mock

import pytest
from plans.silver_city.src.services.combat import live
from plans.silver_city.src.services.combat import public_encounter as m


from silver_combat_support import TAPS, execute, frame, io, old_entry, trigger


@pytest.mark.parametrize("action_id", sorted(TAPS))
def test_original_solo_entry_uses_typed_host_only(io, old_entry, action_id):
    host, target = old_entry
    io.frames = trigger(action_id)
    events = []
    report = live.run_solo(target, m.SoloOptions(), expected_generation=5, host=host, log=events.append)
    name = TAPS[action_id][0]
    assert report["sent"] == report["decisions"] == {name: 1}
    assert report["reason"] == "outside_fight" and report["released"]
    assert io.presses == [action_id] and not io.closed
    assert events[0]["kind"] == "open" and events[-1]["kind"] == "end"
    assert target.ensure_available.called


def test_original_solo_observe_only_never_writes_or_resumes(io, old_entry):
    host, target = old_entry
    io.frames = [frame(420), frame(160, skill=True)]
    host.info.pop("input_tap")
    resume = Mock(side_effect=AssertionError("guide input"))
    report = live.run_solo(target, m.SoloOptions(), host=host, observe_only=True, resume_guide=resume)
    assert report["decisions"] == {"approach": 1, "skill": 1} and report["sent"] == {}
    assert not io.presses and all(method in ("data.batch","session.status") for method,_ in io.calls)
    resume.assert_not_called()


def test_original_solo_rejects_changed_client_or_epoch(io, old_entry):
    host, target = old_entry
    io.frames = [frame()]
    with pytest.raises(m.TargetRuntimeError):
        live.run_solo(target, m.SoloOptions(), host=host, expected_generation=17)
    target.binding.pid += 1
    with pytest.raises(m.TargetRuntimeError):
        live.run_solo(target, m.SoloOptions(), host=host)
    assert not io.calls


def test_original_solo_no_replay_on_lost_public_tap(io, old_entry):
    host, target = old_entry
    io.fail, io.frames = "tap", [frame(skill=True)] * 10
    with pytest.raises(m.TargetRuntimeError) as err:
        live.run_solo(target, m.SoloOptions(), host=host)
    assert err.value.code == "input_result_unknown" and io.presses == [5]


def test_old_entry_can_resume_only_after_returning_controls(io, old_entry):
    host, target = old_entry
    io.frames = [frame(skill=True)]
    calls = []

    def resume(deadline):
        assert not io.active and not io.held and deadline > io.now
        calls.append(io.now)
        if len(calls) == 1:
            io.frames = [frame(skill=True)]
            return True
        return False

    report = live.run_solo(target, m.SoloOptions(), host=host, resume_guide=resume)
    assert len(calls) == 2 and report["reason"] == "outside_fight"
    # The prior E cast still owns the original five-second skill cooldown.
    assert io.presses == [5, 2]


def test_approach_two_samples_then_yield_to_skill_then_exit(io,tmp_path):
    io.frames=[frame(620),frame(360),frame(skill=True),frame(enemy_hp=.5)]
    io.exit_incomplete=True
    report=execute(log_path=tmp_path/'fight.jsonl')
    assert report["seen"] and report["reason"]=="outside_fight" and report["released"]
    assert io.presses==[5] and io.stops==1 and io.closed
    nonreads=[name for name,args in io.calls if name not in ("data.batch","session.status")]
    assert nonreads==["control.start","control.update","control.stop","input.tap"]
    assert "damage_seen" in (tmp_path/'fight.jsonl').read_text(encoding="utf8")


def test_already_ended_means_no_writes(io):
    report=execute()
    assert report["reason"]=="outside_fight"and not report['seen']
    assert io.stops==0 and not io.presses


def test_full_gauge_only_when_confirmed(io):
    io.frames=[frame(ultimate=True,skill=True)]
    execute()
    assert io.presses==[6]


@pytest.mark.parametrize("field,value",[("game_available",False),("game_binding_matches",None),
                                        ("name","dodge"),("key","LK_Key_Mouse1")])
def test_mismatched_attacks_withheld(io,field,value):
    row=frame()
    row[-1]["bindings"][0][field]=value
    io.frames=[row]
    execute()
    assert not io.presses


def test_release_before_atomic_attack_and_action_report(io,tmp_path):
    request=frame()
    request[-1]["bindings"][0]["edge_supported"]=False
    casting=frame()
    casting[-1]["game_state"].update(running_skill_active=True,running_skill=42)
    damaged=deepcopy(casting)
    damaged[4]["rows"][0]["health"]=.6
    io.frames=[frame(485),request,casting,casting,damaged]
    log=tmp_path/"tap.jsonl"
    result=execute(log_path=log)
    assert [method for method,_ in io.calls if method not in ("data.batch","session.status")]==[
        "control.start","control.stop","input.tap"]
    assert io.presses==[2] and result["sent"]=={"attack":1} and result["released"]
    assert result["attack_followed_by_action"]==1 and result["enemy_hp_drop_frames"]==1
    events=[json.loads(line) for line in log.read_text(encoding="utf8").splitlines()]
    taps=[e for e in events if e["kind"]=="tap_receipt"]
    assert len(taps)==1 and taps[0]["tap_index"]==1 and taps[0]["hold_ms"]==35
    starts=[e for e in events if e["kind"]=="action_after_tap"]
    assert len(starts)==1 and starts[0]["tap_index"]==1 and starts[0]["skill"]==42
    assert not any(e["kind"]=="edge_pair" for e in events)


def test_tap_receipt_is_not_action_or_damage(io):
    io.frames=[frame(),frame(),frame()]
    result=execute()
    assert result["sent"]=={"attack":1}
    assert result["attack_followed_by_action"]==0 and result["enemy_hp_drop_frames"]==0


def test_later_skill_not_counted_as_attack_response(io):
    casting=frame()
    casting[-1]["game_state"].update(in_execute_skill=True,running_skill=17)
    io.frames=[frame()]+[frame(skill=True)]*10+[casting]
    result=execute()
    assert result["sent"]=={"attack":1,"skill":1}
    assert result["attack_followed_by_action"]==0


def test_late_action_and_unrelated_hp_drop_are_not_tap_success(io):
    quiet=frame()
    quiet[-1]["bindings"][0]["game_available"]=False
    late=frame(enemy_hp=.8)
    late[-1]["bindings"][0]["game_available"]=False
    late[-1]["game_state"].update(running_skill_active=True,running_skill=17)
    io.frames=[frame()]+[quiet]*30+[late]
    result=execute()
    assert result["sent"]=={"attack":1}
    assert result["attack_followed_by_action"]==0 and result["enemy_hp_drop_frames"]==1


@pytest.mark.parametrize("action_id",TAPS)
@pytest.mark.parametrize("observed,damaged",[(False,False),(True,False),(True,True),(False,True)])
def test_five_actions_separate_receipts_animations_and_hp(io,tmp_path,action_id,observed,damaged):
    name,key,hold=TAPS[action_id]
    after=frame(enemy_hp=.6 if damaged else 1.)
    after[-1]["game_state"].update(running_skill_active=observed,running_skill=620 if observed else -1)
    io.frames=trigger(action_id)+[after,after]
    log=tmp_path/"action.jsonl"
    result=execute(log_path=log)
    writes=[(k,v) for k,v in io.calls if k not in ("data.batch","session.status")]
    assert writes==[("input.tap",{"action_id":action_id,"hold_ms":hold})]
    assert io.presses==[action_id] and result["sent"]=={name:1} and result["released"]
    assert result["observed_actions"]==({name:1} if observed else {})
    assert result["attack_followed_by_action"]==int(action_id==2 and observed)
    assert result["enemy_hp_drop_frames"]==int(damaged)
    events=[json.loads(line) for line in log.read_text(encoding="utf8").splitlines()]
    inputs=[e for e in events if e["kind"] in ("edge_pair","tap_receipt","action_receipt")]
    assert len(inputs)==1 and inputs[0]["kind"]==("tap_receipt" if action_id==2 else "action_receipt")
    assert inputs[0]["action"]==name and inputs[0]["key"]==key and inputs[0]["hold_ms"]==hold
    assert inputs[0]["enemy"]==100 and inputs[0]["warning"]=={3:"yellow",4:"red"}.get(action_id,"none")
    transitions=[e for e in events if e["kind"]=="action_after_tap"]
    assert len(transitions)==int(observed)
    if observed:
        assert transitions[0]["action"]==name and transitions[0]["skill"]==620
        assert transitions[0]["tap_index"]==inputs[0]["tap_index"]==1


@pytest.mark.parametrize("action_id",TAPS)
def test_wrong_binding_never_submits_that_action(io,action_id):
    io.frames=trigger(action_id)
    for row in io.frames:
        for binding in row[-1]["bindings"]:
            if binding["action_id"]==action_id:
                binding["game_binding_matches"]=False
    execute()
    assert action_id not in io.presses


def test_unsupported_tap_never_falls_back_to_edges(io):
    io.info["write_methods"].remove("input.tap")
    io.frames=[frame()]*3
    with pytest.raises(m.TargetRuntimeError):execute()
    assert io.closed and not io.presses and not io.active
    assert all(method in ("data.batch","session.status") for method,_ in io.calls)


@pytest.mark.parametrize("capability",[
    None,
    {"version":1,"supported":True,"action_ids":[2]},
    {"version":1,"supported":True,"action_ids":[2,3,4,6]},
    {"version":1,"supported":False,"action_ids":list(TAPS)},
    {"version":2,"supported":True,"action_ids":list(TAPS)},
])
def test_unavailable_skill_tap_is_never_guessed_from_edge_support(io,capability):
    io.info["input_tap"]=capability
    row=frame(skill=True)
    for binding in row[-1]["bindings"]:
        binding["edge_supported"]=True
    io.frames=[row]
    with pytest.raises(m.TargetRuntimeError) as err:execute()
    assert err.value.code=="public_attack_unsupported"
    assert not io.presses and io.closed
    assert all(method in ("data.batch","session.status") for method,_ in io.calls)


@pytest.mark.parametrize("action_id",TAPS)
def test_unknown_tap_not_replayed_or_replaced_by_edges(io,action_id):
    io.fail="tap"
    io.frames=trigger(action_id)*3
    with pytest.raises(m.TargetRuntimeError) as error:execute()
    assert error.value.code=="input_result_unknown" and error.value.detail["input_released"] is True
    assert io.presses==[action_id] and io.closed
    assert [method for method,_ in io.calls if method not in ("data.batch","session.status")]==["input.tap"]


@pytest.mark.parametrize("action_id",TAPS)
def test_tap_bad_release_does_not_publish_receipt_or_repeat(io,monkeypatch,tmp_path,action_id):
    invoke=io.request
    def request(method,params,**kw):
        reply=invoke(method,params,**kw)
        if method=="input.tap":
            reply["released"]=False
        return reply
    monkeypatch.setattr(io,"request",request)
    io.frames=trigger(action_id)*3
    log=tmp_path/"lost.jsonl"
    with pytest.raises(m.TargetRuntimeError) as error:execute(log_path=log)
    assert error.value.code=="input_result_unknown" and io.presses==[action_id]
    events=[json.loads(line) for line in log.read_text(encoding="utf8").splitlines()]
    assert not any(e["kind"] in ("edge_pair","tap_receipt","action_receipt","action_after_tap") for e in events)
    assert next(e for e in events if e["kind"]=="end")["sent"]=={}


@pytest.mark.parametrize("field,value",[
    ("action_id",3),("key","LK_Key_Mouse1"),("hold_ms",35),("pressed",1),
    ("active",True),("held_actions",[4]),("seq",True),
])
def test_dodge_rejects_mismatched_or_ambiguous_receipt(io,monkeypatch,field,value):
    invoke=io.request
    def request(method,params,**kw):
        reply=invoke(method,params,**kw)
        if method=="input.tap":
            reply[field]=value
        return reply
    monkeypatch.setattr(io,"request",request)
    io.frames=trigger(4)
    with pytest.raises(m.TargetRuntimeError) as err:execute()
    assert err.value.code=="input_result_unknown" and io.presses==[4]


@pytest.mark.parametrize("fail",["stop","control.start","control.update"])
def test_unknown_is_never_replayed(io,fail):
    io.frames=[frame(590)]*3+[frame(skill=True)]
    io.fail=fail
    with pytest.raises(m.TargetRuntimeError) as err:execute()
    assert err.value.code=="input_result_unknown"
    assert not io.presses and io.closed and not io.held
    assert sum(k=="control.start"for k,a in io.calls)<=1


def test_released_during_takeover(io):
    io.frames=[frame(skill=True)]*4
    def guard():
        if io.presses:raise m.TargetRuntimeError("movement_interrupted","manual")
    with pytest.raises(m.TargetRuntimeError) as exc:execute(guard=guard)
    assert exc.value.code=="movement_interrupted" and io.presses==[5] and not io.held
    assert exc.value.detail["input_released"] is True and io.closed


def test_old_generation_never_writes(io):
    io.epoch=12
    with pytest.raises(m.TargetRuntimeError):execute()
    assert io.closed and not io.presses and not io.calls


def test_busy_owner_untouched(io):
    io.info["control_owned"]=True
    with pytest.raises(m.TargetRuntimeError):execute()
    assert not io.calls


def test_no_animation_or_damage_keeps_original_policy_until_deadline(io,tmp_path):
    io.frames=[frame()]*160
    log=tmp_path/"idle.jsonl"
    with pytest.raises(m.TargetRuntimeError) as err:
        execute(timeout_s=2.5,log_path=log)
    assert err.value.detail["reason"]=="duration_limit"
    assert err.value.detail["input_released"] is True and io.closed
    assert len(io.presses)>5 and set(io.presses)=={2}
    events=[json.loads(line) for line in log.read_text(encoding="utf8").splitlines()]
    end=next(e for e in events if e["kind"]=="end")
    assert end["sent"]=={"attack":len(io.presses)} and end["released"]
    assert end["observed_actions"]=={} and end["attack_followed_by_action"]==end["enemy_hp_drop_frames"]==0


def test_own_combo_can_continue_but_one_animation_is_counted_once(io):
    first=frame()
    active=frame()
    active[-1]["game_state"].update(running_skill_active=True,running_skill=620)
    second=frame(enemy_hp=.9)
    second[-1]["game_state"].update(running_skill_active=True,running_skill=621)
    io.frames=[first]+[active]*21+[second]*6
    result=execute()
    assert len(io.presses)>=3 and set(io.presses)=={2}
    assert result["attack_followed_by_action"]==2
    assert result["enemy_hp_drop_frames"]==1


@pytest.mark.parametrize("key,value", [("can_act",False),("ultimate_sequence",True),
                                      ("in_execute_skill",True),("move_input_ignored",True)])
def test_attack_chain_respects_game_lock(io,key,value):
    busy=frame()
    busy[-1]["game_state"].update(running_skill_active=True,running_skill=620)
    busy[-1]["game_state"][key]=value
    if key=="move_input_ignored":
        busy[1][key]=value
    io.frames=[frame()]+[busy]*14
    execute()
    assert io.presses==[2]


def test_game_unavailable_prevents_follow_up_after_other_action(io):
    busy=frame()
    busy[-1]["game_state"].update(running_skill_active=True,running_skill=620)
    busy[-1]["bindings"][0]["game_available"]=False
    io.frames=[frame(skill=True)]+[busy]*15
    result=execute()
    assert io.presses==[5] and result["attack_followed_by_action"]==0


def test_no_damage_does_not_impose_a_second_deadline_or_inflate_observations(io,tmp_path):
    active=frame()
    active[-1]["game_state"].update(running_skill_active=True,running_skill=620)
    io.frames=[frame()]+[active]*710
    log=tmp_path/"one-animation.jsonl"
    with pytest.raises(m.TargetRuntimeError) as exc:
        execute(timeout_s=13,log_path=log)
    assert exc.value.detail["reason"]=="duration_limit"
    assert exc.value.detail["input_released"] is True and io.closed
    events=[json.loads(line) for line in log.read_text(encoding="utf8").splitlines()]
    end=next(e for e in events if e["kind"]=="end")
    assert end["released"] and end["duration_s"]>=13 and end["enemy_hp_drop_frames"]==0
    assert end["observed_actions"]=={"attack":1} and end["attack_followed_by_action"]==1
    assert end["sent"]=={"attack":len(io.presses)} and len(io.presses)>5


def test_pure_attack_options_suppress_other_ready_actions(io):
    io.frames=[frame(skill=True,ultimate=True)]
    opts=m.SoloOptions(auto_dodge=False,auto_parry=False,auto_skill=False,auto_ultimate=False)
    result=execute(options=opts)
    assert io.presses==[2] and result["sent"]=={"attack":1}


@pytest.mark.parametrize("age,delay",[(165,0.),(51,0.),(15,.052)])
def test_stale_frames_never_enable_writes(io,age,delay):
    io.sample_age_ms=age
    io.read_delay=delay
    io.frames=[frame()] * 20
    with pytest.raises(m.TargetRuntimeError):execute(timeout_s=.25)
    assert not io.presses and not io.active


@pytest.mark.parametrize("stale", [False, True])
def test_unresponsive_client_stops_without_repeating_input(io, stale):
    row = frame(distance=440)
    if stale:
        io.sample_age_ms = 80
    else:
        row[0]["tick"] = 1.
    io.frames = [row] * 300
    with pytest.raises(m.TargetRuntimeError) as error:
        execute(timeout_s=30)
    assert error.value.detail["reason"] == "battle_state_unavailable"
    assert 14 <= io.now < 15 and not io.presses and not io.active
    assert io.stops == (0 if stale else 1)


def test_time_spent_releasing_approach_counts_against_action_budget(io,monkeypatch):
    invoke=io.request
    def delayed_stop(method,params,**kw):
        reply=invoke(method,params,**kw)
        if method=="control.stop":
            io.advance(.052)
        return reply
    monkeypatch.setattr(io,"request",delayed_stop)
    io.frames=[frame(510),frame(skill=True)]
    result=execute()
    assert io.stops==1 and not io.presses and result["released"]
    assert result["sent"]=={}


def test_idle_policy_follows_original_48_hz_cadence(io):
    quiet=frame()
    quiet[-1]["bindings"][0]["game_available"]=False
    io.frames=[quiet]*25
    result=execute()
    assert result["frames"]==25 and not io.presses
    assert io.sample_at[-1]-io.sample_at[0]==pytest.approx(.5,abs=.003)


def test_available_attack_does_not_require_previous_animation_ownership(io):
    active=frame()
    active[-1]["game_state"].update(running_skill_active=True,running_skill=503)
    io.frames=[active]*4
    result=execute()
    assert io.presses==[2] and result["observed_actions"]=={}
    assert result["attack_followed_by_action"]==0


def test_low_health_loss_stops_and_releases(io):
    io.frames=[frame(425,540),frame(440,270)]
    with pytest.raises(m.TargetRuntimeError) as err:execute()
    assert err.value.detail['reason']=="critical_health"and io.stops==1


def test_bad_warning_or_enemy_source_is_never_an_attack(io):
    row=frame()
    row[4]["rows"][0]["warning"]=12
    second=frame()
    second[4]["complete"]=False
    third=frame()
    third[4]["source_available"]=False
    io.frames=[row,second,third]
    result=execute()
    assert result['skipped']==3 and not io.presses


def test_expired_observation_cannot_start_a_new_action(io):
    io.frames=[frame(skill=True)]
    with pytest.raises(m.TargetRuntimeError) as e:execute(timeout_s=.0002)
    assert e.value.detail["reason"] == "duration_limit" and not io.presses


def test_pressure_during_lost_release_does_not_hide_original_error(io,monkeypatch):
    io.frames=[frame(skill=True)]
    invoke=io.request
    def fail(method,params,**kw):
        if method=="input.tap":
            raise m.TargetRuntimeError("input_result_unknown","lost")
        if method in ("control.stop","session.status"):
            raise m.TargetRuntimeError("public_host_closed","closed")
        return invoke(method,params,**kw)
    monkeypatch.setattr(io,"request",fail)
    with pytest.raises(m.TargetRuntimeError) as e:execute()
    assert e.value.code=="input_result_unknown" and e.value.detail["input_released"] is False
    assert e.value.detail["cleanup_error"]=="public_host_closed"
    assert io.closed
