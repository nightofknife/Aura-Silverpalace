"""Combat tests use artificial frames and local PC training excerpts only."""
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
import yaml

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services.combat import live
from plans.silver_city.src.services.combat.defense import DefenseOptions, DefensePolicy, Enemy, Frame
from plans.silver_city.src.services.combat.query import READ, READ_SOLO, parse_frame
from tools.silver_defense_replay import replay


def frame(t, color="none", distance=170., **kw):
    enemy = Enemy(34, 101, color, distance)
    return replace(Frame(t, "map", 1, (enemy,), True, True, True), **kw)


def play(rows, **options):
    policy = DefensePolicy(DefenseOptions(**options))
    return [(f.time_ms, r.action) for f in rows if (r := policy.step(f))]


def series(color, **kwargs):
    return [frame(0)] + [frame(t, color, **kwargs) for t in range(50, 1501, 50)]


def test_separate_switches_priority_and_no_unknown_fallback():
    yellow = series("yellow")
    assert play(yellow) == [(400, "parry")]
    assert play(yellow, auto_parry=False) == [(500, "dodge")]
    assert play(yellow, auto_dodge=False) == [(400, "parry")]
    assert play(yellow, auto_parry=False, auto_dodge=False) == []
    assert play(series("yellow", can_parry=False)) == [(500, "dodge")]
    assert play(series("yellow", can_parry=None)) == []
    assert play(series("red")) == [(500, "dodge")]
    assert play(series("red"), auto_dodge=False) == []
    assert play(series("blue")) == [(50, "interrupt")]
    assert play(series("blue"), auto_interrupt=False) == []
    assert play(series("blue", can_interrupt=False)) == []
    assert play(series("unknown")) == []


@pytest.mark.parametrize("color,action", [("red", "dodge"), ("yellow", "parry")])
def test_wait_for_approach_cancel_if_warning_ends(color, action):
    far = [frame(0)] + [frame(t, color, 600) for t in range(50, 801, 50)]
    assert not play(far + [frame(850), frame(900)])
    assert not play(far + [frame(850, color, 320)])
    assert not play(far + [frame(850, color, None), frame(900, color, 110)])
    assert play(far + [frame(850, color, 350), frame(900, color, 290)]) == [(900, action)]


def test_red_turnaround_inside_cap_rearms_once():
    red = series("red")[:13]
    # The attacker reaches only 2.78 m before turning round. A constant
    # close distance must not generate further presses.
    approach = [180, 200, 240, 278, 275, 266, 242, 215, 178, 140, 130, 121]
    red.extend(frame(700+i*100, "red", d) for i, d in enumerate(approach))
    assert play(red) == [(500, "dodge"), (1400, "dodge")]
    assert play(series("red", distance=200)) == [(500, "dodge")]


def test_guard_iii_second_strike_requires_separation_and_return():
    rows = [frame(0)] + [frame(t, "yellow", 110) for t in range(50, 601, 50)]
    # A single yellow telegraph across the first block, pushback, and second strike.
    distances = [127, 169, 202, 214, 216, 214, 212, 194, 170, 140]
    rows.extend(frame(700+i*100, "yellow", d) for i, d in enumerate(distances))
    assert play(rows) == [(400, "parry"), (1400, "parry")]
    assert play(rows, auto_parry=False) == [(500, "dodge"), (1400, "dodge")]
    assert play(series("yellow", distance=210)) == [(400, "parry")]
    assert play(rows[:-3] + [frame(1400, "yellow", 223)]) == [(400, "parry")]


@pytest.mark.parametrize("color,action", [("yellow", "parry"), ("red", "dodge")])
def test_action_lock_continues_observation_but_never_sends_input(color, action):
    locked = [frame(0)] + [frame(t, color, blocked="action_locked") for t in range(50, 551, 50)]
    assert not play(locked)
    assert play(locked + [frame(600, color)]) == [(600, action)]
    assert not play(locked + [frame(600)])
    assert not play(locked + [frame(800, color)])
    assert not play(locked[1:] + [frame(600, color)])


def test_new_color_is_a_fresh_windup():
    rows = series("yellow")[:11] + [frame(t, "red") for t in range(550, 1201, 50)]
    assert play(rows) == [(400, "parry"), (1000, "dodge")]


@pytest.mark.parametrize("color,action", [("red", "dodge"), ("yellow", "parry")])
def test_detect_retreat_even_while_player_is_gaining_ground(color, action):
    def ranged(t, x, y, player):
        dist = ((x - player)**2 + y**2)**.5
        mob = Enemy(34, 101, color, dist, position=(x, y))
        return frame(t, enemies=(mob,), position=(player, 0))

    # Both move in +X. The gap shrinks from 7.52 m to 6.11 m. Only
    # the world position reveals the attacker's 34 cm retreat.
    shots = [frame(-25)] + [ranged(i*50, 752 + min(34, 7*i), 0, 25*i) for i in range(11)]
    assert play(shots) == [(350, action)]
    assert play(shots, auto_dodge=False, auto_parry=False) == []
    assert play(shots, auto_parry=False) == [(350, "dodge")]
    for dx, dy in [(0, 0), (2, 0), (-8, 0), (5, 20)]:
        assert not play([frame(-25)] + [ranged(i*50, 752 + i*dx, i*dy, 25*i) for i in range(11)])
    assert not play([frame(-25)] + [ranged(i*50, 1700+i*15, 0, 25*i) for i in range(11)])


def test_optional_motion_requires_valid_matching_coordinates():
    source = raw(0, "red", "500")
    assert parse_frame(source).position is None
    trailer = "|P,120,-25,10960,420,375"
    point = parse_frame(source + trailer)
    assert point.position == (120, -25) and point.enemies[0].position == (420, 375)
    for suffix in ("|P,0,0", trailer + ",10960,420,375", trailer.replace("10960", "4"),
                   trailer.replace("375", "inf"), trailer.replace("420", "0")):
        with pytest.raises(ValueError):
            parse_frame(source + suffix)


def test_stalled_range_needs_continuously_stationary_source():
    def observe(t, x):
        mob = Enemy(34, 101, "yellow", x, position=(x, 0))
        return frame(t, enemies=(mob,), position=(0, 0))

    base = [frame(-20)] + [observe(t, 415) for t in range(0, 651, 50)]
    assert play(base) == [(450, "parry")]
    # A windup that shifts and returns to the same point cannot be
    # mistaken for a completely stationary firing position.
    assert not play(base[:5] + [observe(200, 426)] + base[6:])
    assert not play(base[:6] + [frame(250, "yellow", 415)] + base[7:])
    assert play(base[:7] + [observe(t, 402) for t in range(300, 501, 50)]) == [(450, "parry")]
    assert not play(base[:7] + [observe(t, 380) for t in range(300, 501, 50)])


def test_point_blank_lead_requires_position_and_no_step_in():
    base = [frame(-20)]
    for t in range(0, 381, 20):
        enemy = Enemy(34, 101, "yellow", 85, position=(85, 0))
        base.append(frame(t, enemies=(enemy,), position=(0, 0)))
    assert play(base) == [(260, "parry")]
    assert play(base, auto_parry=False) == [(260, "dodge")]
    assert play([frame(-20)] + [frame(t, "yellow", 85) for t in range(0, 381, 20)]) == [(340, "parry")]
    assert play(base[:6] + [frame(100, "yellow", 85)] + base[7:]) == [(340, "parry")]


def test_untelegraphed_burst_requires_real_repeated_knockback_and_dodge_permission():
    rows = [frame(i*100, distance=360+80*i, hits=i, health=5000-47*i, can_move=True)
            for i in range(6)]
    rows = [replace(r, enemies=(replace(r.enemies[0], health=.7),)) for r in rows]
    assert play(rows) == [(200, "dodge")]
    assert not play(rows, auto_dodge=False)
    for override in (dict(health=5000), dict(hits=12), dict(can_move=None),
                     dict(can_dodge=False), dict(blocked="action_locked")):
        assert not play([replace(r, **override) for r in rows])
    assert not play([replace(r, enemies=(replace(r.enemies[0], distance_cm=400),)) for r in rows])


@pytest.mark.parametrize("color,distances,expected", [
    ("yellow", [(0, 414), (100, 403), (200, 383), (283, 360), (350, 340),
                (466, 340), (500, 224), (516, 180)], (500, "parry")),
    ("red", [(0, 552), (100, 557), (216, 566), (300, 564), (400, 557),
             (516, 529), (600, 459), (633, 424), (666, 374), (700, 337),
             (733, 313), (750, 300), (833, 232)], (750, "dodge")),
])
def test_pc_lunge_timings(color, distances, expected):
    # PC 1.0.0.36, single-enemy exercises. Milliseconds from the first
    # per-enemy warning and horizontal separation rounded to centimetres.
    rows = [frame(-20)] + [frame(t, color, distance) for t, distance in distances]
    assert play(rows) == [expected]


def test_no_reuse_across_pauses_missing_identity_or_time_discontinuity():
    yellow = series("yellow")
    assert not play(yellow[1:])
    for changed in (frame(301, "yellow", blocked="menu"), frame(301, "yellow", pawn=2),
                    frame(301, "yellow", level="other"), frame(301, enemies=()), frame(9, "yellow")):
        assert not play(yellow[:7] + [changed] + yellow[7:])
    assert not play(yellow[:7] + yellow[12:])
    assert not play(yellow[:7] + [frame(300, "yellow")] * 14)
    assert not play(yellow[:7] + [frame(350)] + yellow[8:13])


def test_simultaneous_warnings_choose_one_close_target():
    rows = []
    for t in range(0, 1001, 50):
        enemies = tuple(Enemy(i, i, c if t else "none", 140) for i, c in enumerate(("yellow", "red"), 1))
        rows.append(frame(t, enemies=enemies))
    assert play(rows, parry_delay_ms=405) == [(500, "dodge")]
    assert play(rows) == [(400, "dodge")]
    assert play(rows, auto_dodge=False) == [(400, "parry")]
    distant_red = [replace(f, enemies=(f.enemies[0], replace(f.enemies[1], distance_cm=560))) for f in rows]
    assert play(distant_red) == [(400, "parry")]
    assert play(series("red")) == [(500, "dodge")]


def raw(t, color="none", dist="165", flags="111", stamina=100):
    return f"C1|{t}|training|1001|{stamina}|7868|22|-1|1|{flags}|1|10960,3800102,{color},{dist},1"


def test_parse_observation_and_binding_failures():
    assert parse_frame(raw(2.5)).time_ms == 2500
    assert not parse_frame(raw(1, flags="011")).can_parry
    assert not parse_frame(raw(1, flags="101")).can_dodge
    assert not parse_frame(raw(1, flags="110")).can_interrupt
    assert not parse_frame(raw(1, stamina=4)).can_parry
    assert not parse_frame(raw(1, stamina=19)).can_dodge
    assert parse_frame(raw(1, dist="-")).enemies[0].distance_cm is None
    for bad in (raw(1, "green"), raw(1, dist="nan"), raw(1, dist="-1"), raw(1, flags="1-1"),
                raw("inf"), raw(1) + "|1,2,red,123,1", raw(1).replace("|1|10960", "|2|10960") + "|10960,1,red,5,1"):
        with pytest.raises(ValueError):
            parse_frame(bad)
    assert b"GetMonsterAttackWarningType(uid)" in READ
    assert b"GetIsWarning" not in READ and b"Simulate" not in READ


def run_mock(*, observe=False, lost=False, delayed=False, swapped=False):
    target = Mock(binding=SimpleNamespace(pid=456, hwnd=91))
    target.operation.return_value = nullcontext()
    now = [0.]
    sent = []
    frames = iter([raw(0)] + [raw(t / 1000, "yellow") for t in range(50, 701, 50)] + ["stop|menu"])

    def exchange(pid, command, *, mutating, **kwargs):
        assert pid == 456
        if command == b"STATUS\n":
            assert not mutating
            return dict(ok=True, pid=pid, generation=2, payload=dict(id="silver_city"))
        if command == READ:
            assert not mutating
            if delayed:
                now[0] += .075
            return dict(ok=True, generation=3 if swapped else 2, result=next(frames))
        assert mutating
        sent.append(command)
        assert len(sent) == 1
        return dict(ok=True, command="key_click", key="LK_Key_Mouse1", pressed=True, released=not lost)

    with patch.object(live.bridge_io, "exchange", exchange), patch.object(live, "monotonic", lambda: now[0]), \
            patch.object(live, "sleep", lambda dt: now.__setitem__(0, now[0] + dt)):
        result = live.run_defense(target, DefenseOptions(), duration_s=3, observe_only=observe)
    return sent, result


def test_read_only_menu_and_no_retry_after_lost_receipt():
    sent, result = run_mock()
    assert sent == [b"KEY_CLICK LK_Key_Mouse1 55 450\n"]
    assert result["sent"] == {"parry": 1} and result["reason"] == "menu"
    sent, result = run_mock(observe=True)
    assert not sent and result["decisions"] == {"parry": 1}
    assert not run_mock(delayed=True)[0]
    for option in ("lost", "swapped"):
        with pytest.raises(TargetRuntimeError):
            run_mock(**{option: True})


def test_replay_distinguishes_read_only_predictions_from_receipts():
    rows = [{"at_ms": 0, "raw": raw(0)}, {"at_ms": 50, "raw": raw(.05, "blue"),
            "intent": {"action": "interrupt", "enemy": {"uid": 10960}}}]
    result = replay(rows)
    assert not result["recorded_inputs"] and not result["changes"]
    assert result["replay_decisions"] == {"interrupt": 1}
    rows[-1]["receipt"] = {"released": True}
    result = replay(rows, DefenseOptions(auto_interrupt=False))
    assert result["recorded_inputs"] == {"interrupt": 1}
    assert result["changes"] == [{"at_ms": 50, "recorded": ("interrupt", 10960), "replay": None}]


def test_manifest_and_task_expose_independent_boolean_inputs():
    root = Path(__file__).resolve().parents[1] / "plans" / "silver_city"
    task = yaml.safe_load((root / "tasks/auto_defense.yaml").read_text("utf8"))
    manifest = yaml.safe_load((root / "manifest.yaml").read_text("utf8"))
    args = {p["name"]: p["default"] for p in task["meta"]["inputs"]}
    action = next(a for a in manifest["exports"]["actions"] if a["name"] == "auto_defense")
    assert args == {p["name"]: p["default"] for p in action["parameters"]}
    assert set(args) == set(task["steps"]["react"]["params"])
    for k in ("auto_parry", "auto_dodge", "auto_interrupt"):
        assert args[k] is True
        with pytest.raises(ValueError):
            DefenseOptions(**{k: "false"})


@pytest.fixture
def combat_lua():
    lua = pytest.importorskip("lupa.lua54").LuaRuntime()
    lua.execute("""
        function yes() return true end
        function no() return false end
        local actor={IsLocallyControlled=yes, IsPlayerControlled=yes,
                     K2_GetActorLocation=function() return {X=100,Y=100,Z=90} end}
        local function player() return actor end
        local gs={GetPlayerCharacter=player, GetPlayerPawn=player, IsGamePaused=no,
                  GetPlayerController=function() return {bShowMouseCursor=false,IsMoveInputIgnored=no,
                    GetControlRotation=function()return {Yaw=90} end} end,
                  GetTimeSeconds=function()return 2 end, GetCurrentLevelName=function()return "training" end}
        local f={GetIsInFight=yes,IsInBattleProcess=yes,IsRoleTransitioning=no,IsCharacterInExecuteSkill=no,
                 IsHeroDuringUltimateSkillPlayingSequence=no,GetCurrentCharacterPawnID=function()return true,hero or 1001 end,
                 IsOffensiveAssistEnabled=function()return assistAttack end,
                 IsDefenseAssistEnabled=function()return assistDefense end,
                 GetCharacterHealthInfo=function()return true,200 end, GetTeamResourcesStamina=function()return true,80 end,
                 GetAllBattleMonsterUIDs=function()
                    return {Length=function()return 3 end, Get=function(_,i)return 200+i end}
                 end,
                 GetBattleMonsterInstanceIDByUID=function(_,uid)return uid+500 end,
                 GetMonsterAttackWarningType=function(_,uid)assert(uid<300) return warning or uid-200 end,
                 GetMonsterCurrentLocation=function() return {X=160,Y=180,Z=95} end,
                 GetMonsterHealthPercent=function() return .75 end,
                 GetUltimateAmmoDepot=function()return 120,charge end,
                 CheckCurrentCharacterCanCastSkill=function(_,id)return id==10011051 and ready end,
                 CheckCurrentCharacterCanCastSkillGroup=function(_,group)return group==2 and groupReady end}
        local klass={StaticClass=function()return f end}
        UE={UGameplayStatics=gs, EWorldState={EWS_Fight=7}, ESPSkillGroupType={SkillGroup_B=2},
            ELogicKey={LK_Key_Mouse1=60,LK_Key_Mouse0=59,LK_Key_LeftShift=54,LK_Key_Q=3,LK_Key_E=5,LK_Move=1},
            ESPAttackWarningType={None=0,AttackWarningYellow=1,AttackWarningRed=2,AttackWarningBlue=3},
            USPCharacterInfoFacade=klass, USPEnterExitBattleSystem=klass, USPBattleMonsterSystem=klass,
            USPAdaptiveDifficultySystem=klass}
        assistAttack=false assistDefense=false groupReady=false
        mode=2
        local map={[2]={StrafeSkill=60,Dodge=54,Attack=59,SelfSkill=5,UltimateSkill=3,DirectionMove=1}}
        local inp={GetCurrentInputState=function()return mode end,
                   SubSystems={InputSystem={ActionNameToLogicKeyByInputStateMap=map}}}
        _SP={CameraSystem={cppCameraSystem={}},WorldStateSystem={GetCurrentWorldState=function()return 7 end},
             ModuleManager={GetSubModule=function()return inp end},
             DataManager={DataEnumTypeConfig={InputState={Fighting=2,NewPlayerGuideInFight=12}}},
             GetSPGameSystem=function(c)return c end}
    """)
    return lua


def test_observe_per_enemy_uid_not_global_warning(combat_lua):
    lua = combat_lua
    script = READ.decode().split(" ", 2)[2]
    result = parse_frame(lua.execute(script))
    assert [e.warning for e in result.enemies] == ["yellow", "red", "blue"]
    assert all(e.distance_cm == 100 and e.instance == e.uid + 500 for e in result.enemies)
    assert result.position == (100, 100) and all(e.position == (160, 180) for e in result.enemies)
    assert result.hits is None and result.skill is None
    lua.globals().mode = 13
    assert lua.execute(script) == "stop|menu"


def test_solo_query_tracks_quiet_targets_and_skills(combat_lua):
    lua = combat_lua
    script = READ_SOLO.decode().split(" ", 2)[2]
    lua.execute("warning=0 ready=true charge=78")
    result = parse_frame(lua.execute(script))
    assert result.can_attack and result.can_move and result.can_skill and not result.can_ultimate
    assert result.position is None and all(e.position is None for e in result.enemies)
    assert all(e.warning == "none" and e.distance_cm == 100 and e.height_cm == 5
               and e.health == .75 and e.bearing_deg == pytest.approx(-36.869898, abs=.001)
               for e in result.enemies)
    lua.execute("ready=false charge=120")
    result = parse_frame(lua.execute(script))
    assert not result.can_skill and result.can_ultimate
    lua.execute("ready=nil charge=nil")
    result = parse_frame(lua.execute(script))
    assert result.can_skill is None and result.can_ultimate is None
    lua.execute("hero=1004 groupReady=true")
    assert parse_frame(lua.execute(script)).can_skill is True
    lua.execute("mode=13")
    assert lua.execute(script) == "stop|menu"


@pytest.mark.parametrize("query", [READ, READ_SOLO])
def test_warning_coordinates_track_each_uid_and_respect_observation_limit(combat_lua, query):
    combat_lua.execute("""
        n=32
        local b=UE.USPBattleMonsterSystem.StaticClass()
        b.GetAllBattleMonsterUIDs=function()
            return {Length=function()return n end, Get=function(_,i)return 200+i end}
        end
        b.GetMonsterCurrentLocation=function(_,uid) return {X=101032.3+uid,Y=-76240.8,Z=140.1} end
        warning=2
    """)
    script = query.decode().split(" ", 2)[2]
    result = combat_lua.execute(script)
    assert len(result) < 7500
    frame = parse_frame(result)
    assert len(frame.enemies) == 32
    assert all(e.position == pytest.approx((101032.3+e.uid, -76240.8)) for e in frame.enemies)
    combat_lua.execute("n=33")
    assert combat_lua.execute(script) == "stop|too_many_enemies"


@pytest.mark.parametrize("source", ["assistAttack=true", "assistDefense=true", "assistAttack=nil"])
def test_solo_requires_both_game_assists_off(combat_lua, source):
    combat_lua.execute(source)
    assert combat_lua.execute(READ_SOLO.decode().split(" ", 2)[2]) == "stop|assist_not_off"
