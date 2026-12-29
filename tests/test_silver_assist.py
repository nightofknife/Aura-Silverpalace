"""Exercise the real reaction loop with scripted host frames, never a game window."""
import asyncio
from copy import deepcopy
import json
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from desktop import worker
from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import public_host
from plans.silver_city.src.services.combat import assist
from silver_combat_support import Harness, commands, frame, warning_frame


def switches(dodge=False, parry=False):
    return dict(auto_dodge=dodge, auto_parry=parry)


class Replay(Harness):
    def __init__(self):
        super().__init__()
        self.info["write_methods"] = ["input.tap"]
        self.info["input_tap"]["action_ids"] = [3, 4]
        self.control = assist.AssistControl()
        self.events = []
        self.reads = 0
        self.on_read = lambda: None

    def request(self, method, params, **kw):
        if method == "data.batch":
            if not self.frames:
                raise asyncio.CancelledError
            self.reads += 1
            if params["items"] == assist.BASE:
                self.cur = deepcopy(self.frames.pop(0))
            self.on_read()
        return super().request(method, params, **kw)

    def run(self, rows, *, dodge=False, parry=False, manual=lambda: False):
        self.frames = list(rows)
        with pytest.raises(asyncio.CancelledError):
            assist._run(self, assist.options_for(switches(dodge, parry)), self.control,
                        lambda: None, manual, lambda **data: self.events.append(data))


@pytest.fixture
def host(monkeypatch):
    host = Replay()
    monkeypatch.setattr(assist, "monotonic", lambda: host.now)
    monkeypatch.setattr(assist, "sleep", host.advance)
    monkeypatch.setattr(assist, "PublicHost", Mock(side_effect=AssertionError("No live host in tests")))
    return host


def warning(color):
    return [frame(ultimate=True, skill=True)] + [warning_frame(color, ultimate=True, skill=True)] * 28


def test_action_and_observation_events_are_sparse(host):
    hit = frame(health=1750)
    hit[5]["game_state"]["hit_count"] = 1
    hero = dict(actor_id="self", position_cm=hit[1]["center_cm"], montage="Hero_A_StepCounter_1",
                position_s=.1, length_s=.5, rate=1., scale=1.)
    hit.append(dict(available=True, complete=True, actors=[hero]))
    switch = frame(health=100)
    switch[3]["pawn_id"] = switch[5]["game_state"]["skill_pawn_id"] = 1002
    host.run(warning("yellow") + [hit]*10 + [switch], parry=True)
    events = [e for e in host.events if e["phase"] == "battle"]
    assert len(events) == 4
    first, sent, observed, changed = events
    assert first["health"] == 2000 and first["hits"] == 0
    assert sent["last_action"] == "parry" and sent["action_game_s"] == sent["game_s"]
    assert observed["hp_drop"] == 250 and observed["health"] == 1750 and observed["hits"] == 1
    assert observed["cue"] == "counter" and "last_action" not in observed
    assert changed["pawn_id"] == 1002 and "hp_drop" not in changed and "cue" not in changed


@pytest.fixture
def resume(host, monkeypatch):
    from contextlib import nullcontext
    import psutil

    target = SimpleNamespace(binding=SimpleNamespace(pid=host.game_pid, hwnd=70),
                             operation=nullcontext, ensure_available=Mock())
    game = SimpleNamespace(pid=host.game_pid, name=lambda: "SilverPalaceClient-Win64-Shipping.exe",
                           create_time=lambda: 1)
    service = SimpleNamespace(pid=host.pid, name=lambda: "AuraHost.exe", create_time=lambda: 2)
    monkeypatch.setattr(psutil, "Process", {game.pid: game, service.pid: service}.__getitem__)
    monkeypatch.setattr(worker.SilverCityWindow, "create", lambda cfg: target)
    monkeypatch.setattr(assist, "PublicHost", lambda *args: host)
    monkeypatch.setattr(assist, "_manual_input", lambda _: False)
    monkeypatch.setattr(assist, "check_target", lambda *args: None)
    monkeypatch.setattr(worker, "send", lambda *args, **kwargs: None)
    host.info.update(game_pid=game.pid, host_pid=service.pid, read_ready=True)
    host.frames = warning("yellow")
    request = host.request
    status = host.info.copy()
    monkeypatch.setattr(host, "request", lambda method, params, **kw:
                        status if method == "session.status" else request(method, params, **kw))
    req = dict(command="assist", run_id="fresh", game_pid=game.pid, host_pid=service.pid,
               game_started=621355968010000000, host_started=621355968020000000,
               resume_generation=7, args=switches(parry=True))
    token = worker._responses.set(worker.Responses(req))
    try:
        yield req, status, service
    finally:
        worker._responses.reset(token)


def test_resume_only_defense_on_verified_target(host, resume):
    req, _, service = resume
    for bad in [dict(command="combat"), dict(resume_generation=None), dict(resume_generation=True),
                dict(resume_generation=0), dict(resume_generation=-1), dict(resume_generation="7"),
                dict(game_started=0), dict(host_started=0)]:
        with pytest.raises(ValueError):
            worker.execute(dict(req, **bad))
    service.name = lambda: "wrong.exe"
    with pytest.raises(ValueError):
        worker.execute(req)
    service.name = lambda: "AuraHost.exe"
    assert not commands(host)
    with pytest.raises(asyncio.CancelledError):
        worker.execute(req)
    assert host.presses == [3]


@pytest.mark.parametrize("changed", [
    {"schema_version": "2026-12-28.32"}, {"game_pid": 14}, {"host_pid": 26}, {"bridge_generation": 8},
    {"read_ready": False}, {"write_ready": False}, {"control_ready": False}, {"control_owned": True},
    {"control_faulted": True}, {"control_active": True}, {"held_actions": [4]}])
@pytest.mark.parametrize("stage", ["open", "status"])
def test_resume_rejects_unverified_session(host, resume, changed, stage):
    req, status, _ = resume
    (host.info if stage == "open" else status).update(changed)
    with pytest.raises(TargetRuntimeError) as exc:
        worker.execute(req)
    assert exc.value.code == "assist_session_changed"
    assert not commands(host)


@pytest.mark.parametrize("dodge,parry,expected", [
    (False, False, []), (True, False, [4, 4]), (False, True, [3]), (True, True, [3, 4])
])
def test_four_combinations_through_real_controller(host, dodge, parry, expected):
    if not dodge and not parry:
        host.info["write_ready"] = False
        host.info["write_methods"] = []
    host.run(warning("yellow") + warning("red") + warning("blue"), dodge=dodge, parry=parry)
    assert host.presses == expected
    assert commands(host) == [("input.tap", dict(action_id=i, hold_ms=55)) for i in expected]
    assert all(e["auto_dodge"] == dodge and e["auto_parry"] == parry for e in host.events)


def test_yellow_falls_back_to_dodge_only_when_enabled(host):
    rows = warning("yellow")
    for row in rows:
        row[5]["bindings"][1]["game_available"] = False
    host.run(rows, parry=True, dodge=True)
    assert host.presses == [4]


def test_red_and_yellow_simultaneous_never_send_two_reactions(host):
    rows = warning("red")
    for i, row in enumerate(rows[:2]):
        row[4]["rows"].append(dict(row[4]["rows"][0], battle_uid="200", instance_id="23", warning=int(i>0)))
    host.run(rows, parry=True, dodge=True)
    assert host.presses == [4]


def test_stays_active_while_running_between_encounters(host):
    free = frame(active=False)
    free[1]["velocity_cm_s"] = [500, 0, 0]
    host.run(warning("yellow") + [free]*14 + [frame()] + warning("red"), dodge=True, parry=True)
    assert host.presses == [3, 4]
    assert "assist_wait" in [e["phase"] for e in host.events]


@pytest.mark.parametrize("pause", ["menu", "lock", "manual", "switch", "stale", "duplicate"])
def test_unsafe_frames_do_not_send_or_replay(host, pause):
    rows = warning("yellow")
    for i in range(9,len(rows)):
        row = rows[i] = deepcopy(rows[i])
        if pause == "menu":
            row[1]["cursor_visible"] = True
        elif pause == "lock":
            row[5]["game_state"]["can_act"] = False
        elif pause == "switch":
            row[3]["pawn_id"] = row[5]["game_state"]["skill_pawn_id"] = 1002
        elif pause == "duplicate":
            row[0]["tick"] = 10.17
    if pause == "stale":
        host.sample_age_ms = 51
    host.run(rows + [frame()], dodge=True, parry=True, manual=lambda: pause=="manual" and host.reads>8)
    assert commands(host) == []


def test_live_settings_and_stale_revision(host):
    def change():
        if host.reads == 2:
            host.control.update(1, switches(parry=True))
        if host.reads == 37:
            host.control.update(3, switches(dodge=True))
            host.control.update(2, switches(parry=True))
        if host.reads == 72:
            host.control.update(4, switches())
    host.on_read = change
    host.run([frame()]*5 + warning("yellow") + [frame()]*6 + warning("red") + warning("yellow"))
    assert host.presses == [3,4]
    assert [e["revision"] for e in host.events if e["phase"] == "assist_config"] == [0,1,3,4]
    assert host.events[-1]["sent"] == dict(dodge=1, parry=1)


def test_toggle_other_action_during_warning(host):
    host.on_read = lambda: host.control.update(1, switches(True,True)) if host.reads == 10 else None
    host.run(warning("yellow"), parry=True)
    assert host.presses == [3]


def test_disable_between_sampling_and_submission(host):
    # At 48 Hz the 19th sample reaches the yellow contact window.
    host.on_read = lambda: host.control.update(1, switches()) if host.reads == 19 else None
    host.run(warning("yellow"), parry=True)
    assert host.events[-1]["phase"] == "assist_idle"
    assert not commands(host)


def test_player_stops_attacking_before_impact(host):
    host.run(warning("yellow"), parry=True, manual=lambda: 3 <= host.reads <= 9)
    assert host.presses == [3]


def test_manual_input_at_final_check(host):
    calls = 0
    def manual():
        nonlocal calls
        calls += 1
        return calls > host.reads
    host.run(warning("yellow"), parry=True, manual=manual)
    assert calls > host.reads and not commands(host)


def test_stalled_game_stops_instead_of_reusing_frames(host):
    frozen = frame()
    frozen[0]["tick"] = 1
    with pytest.raises(TargetRuntimeError) as exc:
        host.run([frozen]*420, dodge=True)
    assert exc.value.detail["reason"] == "battle_state_unavailable" and not commands(host)


def test_one_switch_needs_only_its_own_binding(host):
    host.info["input_tap"]["action_ids"] = [4]
    host.run(warning("red"), dodge=True)
    assert host.presses == [4]


@pytest.mark.parametrize("version", ["2026-12-28.32", "2026-12-29.33"])
def test_both_versions_use_timeline_and_existing_tap(host, version):
    assert version in public_host.SUPPORTED_SCHEMAS
    host.info["schema_version"] = version
    host.run(warning("red"), dodge=True)
    assert host.calls[1][1]["items"][-1]["method"] == "combat.timeline"
    assert commands(host) == [("input.tap", {"action_id": 4, "hold_ms": 55})]


@pytest.mark.parametrize("reason", ["CONTROL_TAKEOVER", "CONTROL_EXPIRED"])
def test_host_rejection_stops_without_retry(host, reason, monkeypatch):
    host.info["schema_version"] = "2026-12-28.32"
    request = host.request
    rejected = []

    def reject(method, params, **kw):
        if method == "input.tap":
            rejected.append(params)
            raise TargetRuntimeError("public_host_rejected", "rejected", {"reason": reason})
        return request(method, params, **kw)

    monkeypatch.setattr(host, "request", reject)
    with pytest.raises(TargetRuntimeError, match="已停止") as exc:
        host.run(warning("yellow") + warning("red"), parry=True, dodge=True)
    assert exc.value.detail["reason"] == reason
    assert rejected == [{"action_id": 3, "hold_ms": 55}]


def test_busy_drops_only_that_warning_and_keeps_waiting(host, monkeypatch):
    original = host.request
    attempted = []

    def request(method, params, **kw):
        if method == "input.tap":
            attempted.append(params["action_id"])
            if len(attempted) == 1:
                raise TargetRuntimeError("public_host_rejected", "busy", {"reason": "CONTROL_BUSY"})
        return original(method, params, **kw)

    monkeypatch.setattr(host, "request", request)
    host.run(warning("yellow") + warning("red"), dodge=True, parry=True)
    assert attempted == [3, 4] and host.presses == [4]


@pytest.mark.parametrize("foreground", [70, 92, 0])
def test_esc_stops_even_in_waiting_state_and_checks_release(host, monkeypatch, foreground):
    from contextlib import nullcontext
    target = SimpleNamespace(binding=SimpleNamespace(pid=host.game_pid, hwnd=70),
                             operation=nullcontext, ensure_available=Mock())
    host.frames = [frame(active=False) for _ in range(6)]
    monkeypatch.setattr(assist, "PublicHost", lambda *args: host)
    monkeypatch.setattr(assist.win32gui, "GetForegroundWindow", lambda: foreground)
    monkeypatch.setattr(assist.win32api, "GetAsyncKeyState",
                        lambda key: 0x8000 if key == assist.win32con.VK_ESCAPE and host.reads >= 2 else 0)
    with pytest.raises(asyncio.CancelledError):
        assist.run_assist(target, host.pid, assist.options_for(switches(True,True)),
                          host.control, lambda **data: None)
    assert host.reads == 2 and host.closed and host.calls[-1][0] == "session.status"
    assert not commands(host)


def test_switching_focus_and_basic_attacking_does_not_end_defense(host, monkeypatch):
    monkeypatch.setattr(assist.win32gui, "GetForegroundWindow", lambda: (70, 92, 0)[host.reads % 3])
    monkeypatch.setattr(assist.win32api, "GetAsyncKeyState", lambda key: 0x8000 if key in (1, ord("W")) else 0)
    host.run(warning("yellow") + warning("red"), parry=True, dodge=True,
             manual=lambda: assist._manual_input(70))
    assert host.presses == [3, 4]


@pytest.mark.parametrize("key,blocked", [
    (assist.win32con.VK_LBUTTON, False), (ord("W"), False), (assist.win32con.VK_RBUTTON, True),
    (assist.win32con.VK_LSHIFT, True), (ord("E"), True), (ord("Q"), True)])
def test_manual_priority_is_local_to_game(host, monkeypatch, key, blocked):
    monkeypatch.setattr(assist.win32gui, "GetForegroundWindow", lambda: 70)
    monkeypatch.setattr(assist.win32api, "GetAsyncKeyState", lambda k: 0x8000 if k == key else 0)
    assert not assist._manual_input(92)
    host.run(warning("yellow"), parry=True, manual=lambda: assist._manual_input(70))
    assert host.presses == ([] if blocked else [3])


def test_final_preflight_after_update_and_manual_input(host):
    for action in ("attack","interrupt","ultimate","skill","approach"):
        assert not host.control.submit(host, 0, action, {action}, lambda: True)
    host.control.update(1, switches())
    assert not host.control.submit(host, 0, "parry", {"parry"}, lambda: True)
    assert not host.control.submit(host, 1, "parry", set(), lambda: True)
    assert not host.control.submit(host, 1, "parry", {"parry"}, lambda: False)
    assert commands(host) == []


def test_lost_tap_is_not_retried(host):
    host.fail = "tap"
    with pytest.raises(TargetRuntimeError) as exc:
        host.run(warning("yellow"), parry=True)
    assert exc.value.code == "input_result_unknown" and host.presses == [3]


def test_game_assists_block_input_until_conflict_clears(host):
    danger = frame()
    danger[5]["game_state"]["assist_defense"] = True
    host.run([danger] * 4 + warning("yellow"), parry=True)
    assert "assist_conflict" in [row["phase"] for row in host.events]
    assert host.presses == [3]


@pytest.mark.parametrize("bad", [{}, None, dict(auto_dodge=True), switches(dodge=1),
                                 switches(parry="false"), dict(switches(),auto_attack=True),
                                 dict(switches(),auto_interrupt=True), dict(switches(),auto_ultimate=True)])
def test_accepts_only_two_explicit_booleans(bad):
    with pytest.raises(ValueError):
        worker.check_input("assist", bad)
    with pytest.raises(ValueError):
        assist.AssistControl().update(1, bad)


def test_worker_routes_updates_to_the_current_run_only(monkeypatch):
    ready, changed, stopped = (threading.Event() for _ in range(3))
    messages = []

    def run(target, pid, initial, control, notify):
        assert pid == 25 and control.snapshot(initial)[0] == 0
        ready.set()
        assert changed.wait(3)
        rev, actual = control.snapshot(initial)
        assert rev == 1 and actual == assist.options_for(switches(parry=True))
        notify(revision=rev, phase="assist_config", message="ok")
        assert active_stop.wait(3)
        raise asyncio.CancelledError

    def lines():
        yield json.dumps(dict(command="assist",run_id="now",args=switches(),game_pid=13,host_pid=25))
        assert ready.wait(3)
        yield json.dumps(dict(command="assist_update",run_id="old",revision=5,args=switches(dodge=True)))
        yield json.dumps(dict(command="assist_update",run_id="now",revision=1,args=switches(parry=True)))
        yield json.dumps(dict(command="stop",run_id="old"))
        assert not active_stop.is_set()
        changed.set()
        yield json.dumps(dict(command="stop",run_id="now"))
        assert stopped.wait(3)
        yield json.dumps(dict(command="assist_update",run_id="now",revision=2,args=switches()))

    def capture(line, **kwargs):
        messages.append(json.loads(line))
        if messages[-1]["type"] in ("error","stopped","result"):
            stopped.set()

    active_stop = None
    original = worker.run_one
    def observe(req, stop):
        nonlocal active_stop
        active_stop = stop
        return original(req, stop)

    monkeypatch.setattr(worker,"run_one",observe)
    monkeypatch.setattr(worker,"check_order",lambda req:None)
    monkeypatch.setattr(worker,"_bound_process",lambda req,key:SimpleNamespace(pid=req[key+"_pid"]))
    monkeypatch.setattr(worker.SilverCityWindow,"create",lambda cfg:SimpleNamespace(binding=SimpleNamespace(pid=13)))
    monkeypatch.setattr(worker,"run_assist",run)
    monkeypatch.setattr(worker,"print",capture,raising=False)
    monkeypatch.setattr(worker.sys,"stdin",lines())
    worker.serve()
    assert [m["type"] for m in messages] == ["ready", "progress", "stopped"]
    assert "assist" in messages[0]["capabilities"]
    assert [(m["run_id"],m["seq"]) for m in messages[1:]] == [("now",1),("now",2)]
