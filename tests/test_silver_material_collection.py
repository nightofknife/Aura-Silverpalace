from collections import Counter
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from plans.silver_city.src.services import material_collection as m

A, B, C, D = m.NAMES
POINTS = [m.Point(i, item, (i, 0, 0), 1, 1, 1) for i, item in enumerate([A, A, B, B, C, D])]


def state(flags, a=6, b=0, pawn=1):
    return m.Snapshot(pawn, (0, 0, 0), {A: a, B: b, C: 3, D: 3}, dict(enumerate(flags)))


def test_live_table():
    points = m.catalog()
    assert Counter(p.item for p in points) == {A: 89, B: 81, C: 74, D: 75}
    assert len(m.query(points)) <= 32768


def test_contact_candidates_match_live_client_only_and_are_unique(monkeypatch):
    all_points = m.selected_points(dict.fromkeys(m.NAMES, 0))
    assert Counter(p.item for p in all_points) == {A: 89, B: 81, C: 74, D: 77}
    assert len({p.id for p in all_points}) == len(all_points)
    assert len(m.query(all_points)) <= 32768
    assert {p.id for p in m.EXTRA_CONTACTS} == {102044, 1206010}
    assert all(p.item == D for p in m.EXTRA_CONTACTS)
    assert not set(m.EXTRA_CONTACTS).intersection(m.selected_points({C: 1}))
    monkeypatch.setattr(m, "catalog", lambda: all_points)
    assert len(m.selected_points({D: 1})) == 77


def test_complete_world_query_and_live_snail_revalidation():
    """Run the actual single-packet query against a minimal local Lua world."""
    lua = pytest.importorskip("lupa.lua54").LuaRuntime()
    lua.execute("""
    local function no() return false end
    local function self() return 1 end
    local actor={K2_GetActorLocation=function() return {X=51,Y=52,Z=53} end}
    local player={GetIsInFight=no,IsInBattleProcess=no,IsRoleTransitioning=no,
                  GetCurrentCharacterPawnID=function() return true,91 end,
                  GetCharacterHealthInfo=function() return true,200 end}
    local class={StaticClass=self}
    UE={EWorldState={EWS_Normal=1,EWS_Fight=2},USPCharacterInfoFacade=class,USPEnterExitBattleSystem=class,
        UGameplayStatics={GetCurrentLevelName=function() return 'SP_OW_Main' end, IsGamePaused=no,
                          GetPlayerCharacter=function() return actor end}}
    w={WorldCollectObjTable={},CollectionObjectTable={},StaticServerItemMap={},CollectionStatisticsStatus={},
       GetCollectionObjectCompletionState=function() return true,true end}
    local bag={GetItemCount=function(_,i) return i-41030000 end}
    local mm={CurrentModule={SubModules={PlayerDetailDataModule=bag}},
              GetSubModule=function() return {SubSystems={WorldCollectionSystem=w}} end}
    _SP={CameraSystem={cppCameraSystem={}},GetSPGameSystem=function() return player end,
         ModuleManager=mm,WorldStateSystem={GetCurrentWorldState=self}}
    package.loaded.SMC_BW_CollectionObject={EnmCollectionStatus={ECS_CAN_COLLECT=1,
                  ECS_DESTROYED=3,ECS_LOCK=0,ECS_COLLECTED=2}}
    function put(id,t,b,c,x,y,z)
      w.WorldCollectObjTable[id]={CollectType=0,TemplateID=t,BlockID=b,ClientBlockID=c,PosX=x,PosY=y,PosZ=z}
      w.CollectionObjectTable[t]={RefreshConfigID=1003,AutoDestroy=true}
      w.StaticServerItemMap[id]={cfg_id=t,block_id=b,status=1}
    end
    """)
    points = m.selected_points(dict.fromkeys(m.NAMES, 0))
    for p in points:
        lua.globals().put(p.id, p.template, p.block, p.client, *p.xyz)
    program = m.query(points).decode().split(" ", 2)[2]

    def snapshot():
        return m.decode_snapshot(dict(ok=True, result=lua.execute(program)), points, pid=1, generation=9)

    current = snapshot()
    assert current.bag == {A: 1, B: 2, C: 3, D: 4} and list(current.states.values()) == ["A"]*321
    lua.execute("""
    w.WorldCollectObjTable[102044].PosX=1
    w.StaticServerItemMap[1206010].status=0
    """)
    current = snapshot()
    assert current.states[102044] == "?" and current.states[1206010] == "L"
    lua.execute("""
    w.WorldCollectObjTable[102044].PosX=142389
    w.StaticServerItemMap[102044]=nil
    w.CollectionStatisticsStatus[102044]=3
    w.StaticServerItemMap[1206010].status=2
    """)
    current = snapshot()
    assert current.states[102044] == "D" and current.states[1206010] == "C"
    lua.execute("w.CollectionObjectTable[1010201].RefreshConfigID=0")
    current = snapshot()
    assert current.states[102044] == current.states[1206010] == "?"


@pytest.mark.parametrize("bad", [{}, {"sand": 1}, {"core": True, "core_count": True},
                                 {"snail": True, "snail_count": -1}, {"mistletoe": "true"}])
def test_task_selection_is_typed(bad):
    with pytest.raises(ValueError):
        m.select_targets(bad)
    assert m.select_targets(dict(mistletoe=True, mistletoe_count=3, sand=True, core_count=4)) == {A: 3, B: 0}


@pytest.mark.parametrize("drift", ["none", "generation", "pid", "payload", "binding"])
def test_check_only_reads_selected_points_without_driving(monkeypatch, drift):
    target = SimpleNamespace(operation=nullcontext, binding=SimpleNamespace(pid=77), ensure_valid=Mock())
    session = SimpleNamespace(target=target, ensure_ready=Mock(), release_all=Mock())
    monkeypatch.setattr(m, "catalog", lambda: POINTS)
    monkeypatch.setattr(m, "WindowDrive", lambda *args: pytest.fail("preview cannot take control"))
    monkeypatch.setattr(m, "FastestPlanner", lambda *a, **kw: pytest.fail("preview cannot start a planner"))
    calls = []
    def read(pid, data, *, operation, kind, timeout_ms, mutating):
        assert mutating is False and kind == "materials" and pid == 77
        calls.append(operation)
        if operation == "status":
            assert data == b"STATUS\n"
            return dict(pid=77, ok=True, lua_ready=True, generation=5,
                        payload=dict(id="other" if drift == "payload" else "silver_city"))
        assert data == m.query(POINTS[:2])
        if drift == "binding":
            target.binding.pid = 19
        return dict(ok=True, pid=19 if drift == "pid" else 77, generation=6 if drift == "generation" else 5,
                    result="7,11,0,0,3,4,0,0|A?")
    monkeypatch.setattr(m.bridge_io, "exchange", read)
    if drift == "none":
        reply = m.inspect_materials(session, {A: 2})
        row = reply["materials"][m.NAMES[A]]
        assert reply["stage"] == "preview" and not reply["complete"]
        assert (row["current"], row["gained"], row["available"], row["shortage"], row["unknown"]) == (3, 0, 1, 2, [1])
    else:
        with pytest.raises(m.TargetRuntimeError):
            m.inspect_materials(session, {A: 2})
    assert calls == (["status"] if drift == "payload" else ["status", "material_snapshot"])
    session.release_all.assert_not_called()


def test_stopped_during_visit_keeps_the_last_confirmed_delta_without_extra_reads():
    first = state("AAAAAA")
    receipt = state("DADAAA", 7, 1)
    events = []
    scan = Mock(return_value=first)
    def stop(*args):
        raise m.TargetRuntimeError("user_stop", "人工接管")
    with pytest.raises(m.TargetRuntimeError) as raised:
        m.harvest(POINTS, {A: 3, B: 1}, scan, stop, on_progress=events.append, last_confirmed=lambda: receipt)
    scan.assert_called_once()
    assert [r["stage"] for r in events] == ["start", "planning"]
    report = raised.value.detail["progress"]
    assert report["stage"] == "interrupted" and not report["complete"]
    assert report["materials"][m.NAMES[A]]["shortage"] == 2
    assert report["materials"][m.NAMES[B]]["complete"]
    assert raised.value.detail["material_progress"]["last_confirmed_gain"] == {m.NAMES[A]: 1, m.NAMES[B]: 1}


def test_progress_is_per_item_and_clear_is_not_confirmed_by_arrival():
    seq = iter([state("AAAADD"), state("DDAADD", a=9), state("DDACDD", a=9, b=1),
                state("DDACDD", a=9, b=1)])
    events = []
    result = m.harvest(POINTS, {A: 1, B: 0}, seq.__next__, lambda *_: "no_visible_stance", on_progress=events.append)
    assert result["stage"] == "finished" and not result["complete"]
    assert result["materials"][m.NAMES[A]]["gained"] == 3
    assert result["materials"][m.NAMES[B]]["unrouted"] == [2]
    assert events[0]["materials"][m.NAMES[A]]["gained"] == 0
    assert events[-1]["stage"] == "checked" and events[-1]["point_id"] == 2


def test_multi_and_overflow():
    stream = iter([state("AAAAAA"), state("CDAAAA", 8), state("DDCDAA", 8, 2)])
    visited = []
    r = m.harvest(POINTS, {A: 1, B: 0}, stream.__next__, lambda p, *_: visited.append(p.id))
    assert r["complete"] and visited == [0, 2]
    assert r["materials"][m.NAMES[A]]["gained"] == 2


def test_shortage_and_unknown(monkeypatch):
    monkeypatch.setattr(m, "sleep", lambda _: None)
    visited = []
    r = m.harvest(POINTS, {A: 2, B: 0}, lambda: state("AD?LAA"),
                  lambda p, _, attempt: visited.append((p.id, attempt)))
    assert not r["complete"]
    assert visited == [(0, 0), (0, 1)]
    assert r["materials"][m.NAMES[A]]["shortage"] == 2
    assert r["materials"][m.NAMES[B]]["unknown"] == [2]


def test_no_bag_delta(monkeypatch):
    monkeypatch.setattr(m, "sleep", lambda _: None)
    seq = iter([state("ADAAAA")])
    r = m.harvest(POINTS, {A: 0}, lambda: next(seq, state("CDAAAA")), lambda *_: "no_pickup")
    assert not r["complete"]


def test_character_change():
    seq = iter([state("AAAAAA"), state("DDAAAA", 8, pawn=2)])
    with pytest.raises(m.TargetRuntimeError):
        m.harvest(POINTS, {A: 1}, seq.__next__, lambda *_: None)


@pytest.mark.parametrize("targets", [{}, {A: True}, {B: -1}, {C: 1.5}, {99: 0}])
def test_invalid_input(targets):
    with pytest.raises(ValueError):
        m.collect(None, targets)

def test_snapshot_parsing_and_binding(monkeypatch):
    from types import SimpleNamespace
    guard = SimpleNamespace(check_manual_keys=lambda: None, pid=123, service={"generation": 5})
    reply = dict(ok=True, result="77,1,2,3,6,0,3,4|ACD?LA", generation=5)
    monkeypatch.setattr(m.bridge_io, "exchange", lambda *a, **kw: reply)
    result = m.observe(guard, b"", POINTS)
    assert result.bag == {A: 6, B: 0, C: 3, D: 4}
    assert result.states == dict(enumerate("ACD?LA"))
    reply["generation"] = 6
    with pytest.raises(m.TargetRuntimeError):
        m.observe(guard, b"", POINTS)


def test_no_surface_then_pickup():
    stream = iter([state("AAAAAA"), state("AAAAAA"), state("ACAAAA", 7)])
    seen = []

    def visit(p, *args):
        seen.append(p.id)
        return "no_surface" if p.id == 0 else "no_pickup"

    report = m.harvest(POINTS, {A: 1}, stream.__next__, visit)
    assert seen == [0, 1] and report["complete"]


def test_delayed_bag_credit(monkeypatch):
    monkeypatch.setattr(m, "sleep", lambda _: None)
    seq = iter([state("ADAAAA"), state("CDAAAA"), state("DDAAAA", 7)])
    assert m.harvest(POINTS, {A: 1}, seq.__next__, lambda *_: "no_pickup")["complete"]


def test_ambiguous_floor_is_not_a_goal():
    class Nav:
        def surfaces(self, xyz, **kwargs):
            return dict(status="ok", candidates=[dict(feet_cm=[0, 0, z], offset_cm=[0, 0, z]) for z in (0, -180)])
    assert not list(m.approaches(Nav(), POINTS[0], (0, 0, 0)))


def test_task_does_not_return_success_below_requested_total(monkeypatch):
    from plans.silver_city.src.actions import material_actions as action
    adapter = SimpleNamespace(open_session=lambda _: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(action, "resolve_runtime_config", lambda config: config)

    def partial(session, targets):
        assert targets == {A: 5, D: 0}
        return {"complete": False, "materials": {m.NAMES[A]: {"target": 5, "shortage": 2}}}

    monkeypatch.setattr(action, "collect", partial)
    with pytest.raises(m.TargetRuntimeError, match="还差 2 个") as exc:
        action.collect_materials(adapter, {}, mistletoe=True, mistletoe_count=5, snail=True)
    assert exc.value.code == "material_shortage"
    assert not exc.value.detail["progress"]["complete"]


def test_aura_preview_accepts_mixed_goals_without_starting_collection(monkeypatch):
    from plans.silver_city.src.actions import material_actions as action
    session = SimpleNamespace(close=Mock())
    adapter = SimpleNamespace(open_session=lambda config: session)
    monkeypatch.setattr(action, "resolve_runtime_config", lambda config: config)
    inspect = Mock(return_value={"stage": "preview", "complete": False})
    monkeypatch.setattr(action, "inspect_materials", inspect)
    monkeypatch.setattr(action, "collect", lambda *a: pytest.fail("preview started collection"))
    result = action.collect_materials(adapter, {}, sand=True, core=True, core_count=4, preview=True)
    assert result["stage"] == "preview"
    inspect.assert_called_once_with(session, {B: 0, C: 4})
    session.close.assert_called_once()
