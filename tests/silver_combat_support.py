"""Offline only; real host constructor replaced on every execution path."""
from copy import deepcopy
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from plans.silver_city.src.services import bridge_io, public_host
from plans.silver_city.src.services.combat import live
from plans.silver_city.src.services.combat import public_encounter as m


# Independent of the production table so a swapped key or duration fails here.
TAPS = {
    2: ("attack", "LK_Key_Mouse0", 35),
    3: ("parry", "LK_Key_Mouse1", 55),
    4: ("dodge", "LK_Key_LeftShift", 55),
    5: ("skill", "LK_Key_E", 40),
    6: ("ultimate", "LK_Key_Q", 40),
}


def frame(distance=172, health=2000, enemy_hp=1., *, active=True, skill=False, ultimate=False):
    scene = dict(map="SP_OW_Main", paused=False, time_s=0., in_combat=active, world_state=7 if active else 1)
    pl = dict(center_cm=[0,0,96],feet_cm=[0,0,0],cursor_visible=False,local_pawn=True,player_controlled=True,
              velocity_cm_s=[0,0,0],grounded=True,move_input_ignored=False,look_input_ignored=False)
    cam = dict(rotation_deg=[0,0,0])
    resources = dict(stamina=100, stamina_valid=True, pawn_id="1001", pawn_id_valid=True,health=health,health_valid=True)
    enemy = dict(live_position=True, position_cm=[distance,0,96],alive=True,battle_uid="100",instance_id="12",
                 health=enemy_hp,warning=0)
    nearby = dict(source_available=active,complete=True,kind="enemy",scope="battle",failed=0,omitted=0,
                  source_omitted=0,rows=[enemy])
    gs=dict(in_combat=active,available=True,context="fighting",paused=False,can_act=True,move_input_ignored=False,
            assist_attack=False,assist_defense=False,battle_active=active,skill_pawn_id=1001,
            hit_count=0,control_yaw_deg=0.,move_binding_matches=True,
            ultimate_sequence=False,running_skill_active=False,in_execute_skill=False,
            skill_ready=skill,ultimate_ready=ultimate)
    binds = [dict(action_id=i, key=key,name=action,game_available=True,edge_supported=False,game_binding_matches=True)
             for i,(action,key,_) in TAPS.items()]
    return [scene,pl,cam,resources,nearby,dict(game_state=gs,bindings=binds)]


def trigger(action_id):
    """Drive the real policy. Warnings need a neutral frame and a visible onset."""
    if action_id in (3, 4):
        idle=frame()
        idle[-1]["bindings"][0]["game_available"]=False
        warning=deepcopy(idle)
        warning[4]["rows"][0]["warning"]=1 if action_id==3 else 2
        return [idle]+[warning]*23
    return [frame(skill=action_id==5,ultimate=action_id==6)]


class Harness:
    game_pid, pid, epoch = 13, 25, 5
    now=10.
    neutral=dict(control_owned=False,control_active=False,control_faulted=False,held_actions=[])
    def __init__(self):
        self.info=dict(self.neutral,write_ready=True,control_ready=True,bridge_generation=7,
                       schema_version=public_host.SCHEMA_VERSION,
                       write_methods=["input.edge","input.tap","control.start","control.update","control.stop"],
                       input_tap=dict(version=1,supported=True,action_ids=list(TAPS)),
                       continuous_move=dict(version=1,supported=True,mode="continuous_move",owns_sprint=False,
                                            unchanged="renew_only",min_lease_ms=20,max_lease_ms=150),
                       continuous_forward=dict(version=1,supported=True,mode="continuous_forward",sprint_at=1,
                                               owns_sprint=True,unchanged="renew_only",min_lease_ms=20,max_lease_ms=150),
                       look_rate=dict(version=1,supported=True,frame_driven=True,max_abs_yaw_deg_s=120,
                                      max_abs_pitch_deg_s=64,max_frame_ms=50,min_lease_ms=20,max_lease_ms=150))
        self.frames=[]
        self.presses=[]
        self.calls=[]
        self.active=False
        self.held=[]
        self.stops=0
        self.closed=False
        self.expired=False
        self.fail=""
        self.sample_age_ms=15
        self.read_delay=0.
        self.sample_at=[]
        self.exit_incomplete=False
    def __enter__(self):return self
    def __exit__(self,*args):
        self.closed=True
        self.held=[]
        self.active=False
    def advance(self,s):self.now+=s
    def request(self,method,params,**kwargs):
        self.now+=.001
        self.calls.append((method,dict(params)))
        if method=="data.batch":
            self.advance(self.read_delay)
            if len(params["items"]) in (6, 7):
                self.cur=deepcopy(self.frames.pop(0)if self.frames else frame(active=False))
                if len(params["items"]) == 7:
                    assert params["items"][6] == {"method":"combat.timeline", "args":{}}
                    if len(self.cur) == 6:
                        self.cur = [*self.cur, {"available":False,"complete":False}]
                if self.cur[0]["in_combat"]:
                    self.sample_at.append(self.now)
                if self.exit_incomplete and not self.cur[0]["in_combat"]:
                    raise m.TargetRuntimeError("public_sample_incomplete","no battle entities")
            self.cur[0]["time_s"]=self.cur[0].get("tick",self.now)
            return dict(sample_age_ms=self.sample_age_ms),self.cur[:len(params["items"])]
        if method=="session.status":return dict(self.neutral,control_owned=self.active,control_active=self.active,held_actions=self.held[:])
        if method=="control.stop":
            self.stops+=1
            self.active=False
            self.held=[]
            if self.fail=="stop":raise m.TargetRuntimeError("input_result_unknown","stop unknown")
            return dict(released=True,active=False)
        if method in ("control.start","control.update"):
            assert not self.held and params.get("move_mode") == "continuous_move" and 'look_mode' not in params
            assert params['pitch'] == params['yaw'] == 0
            assert params['right']**2 + params['forward']**2 == pytest.approx(1)
            assert 20<=params['lease_ms']<=150
            assert (method=="control.start") == (not self.active)
            self.active=True
            if self.fail==method:raise m.TargetRuntimeError("input_result_unknown","lost")
            return dict(control_id="local",seq=params.get("seq",1),active=True,look_mode="axis",move_mode="continuous_move")
        if method=="input.tap":
            assert not self.held and not self.active
            action=params["action_id"]
            assert type(action) is int and action in TAPS
            _,key,hold=TAPS[action]
            assert params=={"action_id":action,"hold_ms":hold}
            self.presses.append(action)
            if self.fail=="tap":raise m.TargetRuntimeError("input_result_unknown","lost tap")
            self.advance(hold/1000)
            return dict(action_id=action,key=key,hold_ms=hold,pressed=True,released=True,
                        active=False,held_actions=[],seq=len(self.presses))
        raise AssertionError(f"Unexpected combat method {method}")


@pytest.fixture
def io(monkeypatch):
    io=Harness()
    monkeypatch.setattr(m,"monotonic",lambda:io.now)
    monkeypatch.setattr(m,"sleep",io.advance)
    monkeypatch.setattr(m,"PublicHost",lambda *args:io)
    monkeypatch.setattr(live, "PublicHost", lambda *args: io)
    monkeypatch.setattr(live, "_host_pid", lambda: io.pid)
    monkeypatch.setattr(live.win32api,"GetAsyncKeyState",lambda k:0)
    monkeypatch.setattr(bridge_io, "exchange", Mock(side_effect=AssertionError("legacy I/O")))
    return io


def execute(*,guard=lambda:None, **kw):
    return m.fight(13,25,guard=guard,expected_epoch=5,**kw)


@pytest.fixture
def old_entry(io, monkeypatch):
    # Real caller dispatch, fake transport. Opening any real endpoint is a test failure.
    h = public_host.PublicHost(13, 25)
    h.info, h.epoch, h.request = io.info, io.epoch, io.request
    target = SimpleNamespace(operation=nullcontext, ensure_available=Mock(), binding=SimpleNamespace(pid=13, hwnd=70))
    return h, target



@pytest.fixture
def charged(io, monkeypatch):
    monkeypatch.setitem(TAPS, 8, ("interrupt", "LK_Key_Mouse0", 600))
    io.info["input_tap"].update(action_ids=list(TAPS), interrupt_hold_ms=600)
    return io


def warning_frame(color, distance=165, **kwargs):
    row = frame(distance, **kwargs)
    row[4]["rows"][0]["warning"] = {"none": 0, "yellow": 1, "red": 2, "blue": 3}[color]
    return row


def commands(io):
    return [(m, p) for m, p in io.calls if m not in ("data.batch", "session.status")]
