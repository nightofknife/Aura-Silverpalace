"""No game access. Exercise quantity-based hunting with the real series verifier."""
from collections import Counter
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plans.silver_city.src.services import hunt_status, hunt_tracking
from plans.silver_city.src.services.growth import hunting as h, resources
from plans.silver_city.src.services.growth.planner import Snapshot

ITEM = 14020004
K = 11140306


def test_all_families_are_disjoint_and_ordinary():
    atlas = hunt_status.catalog()
    groups = [h.candidates(atlas, 14020000 + i) for i in range(1, 6)]
    assert [len(g) for g in groups] == [29,26,26,42,22]
    assert len(set.union(*groups)) == 145
    assert h.candidates(atlas, 14050004) == groups[3]
    assert all(atlas[k]["refresh"] == 3002 and atlas[k]["world"] == 100 for k in set.union(*groups))


@pytest.fixture
def hunt(monkeypatch):
    atlas = hunt_status.catalog()
    ids = [ITEM+10000*i for i in range(4)]
    stock = dict.fromkeys(ids,0)
    reader = SimpleNamespace(catalog=SimpleNamespace(books={}), snapshot=lambda: Snapshot("a",3,{},stock.copy()))
    monkeypatch.setattr(h, "sleep", lambda seconds: None)
    monkeypatch.setattr(resources, "_world", lambda r: None)
    run = resources.Supply(None, reader, "hunt_materials", {ITEM: 2}, 0, False)
    run.details.update(scouts=[], receipts=[])
    hunter = h.Hunt(run, atlas, Mock(), Mock(), 456)
    hunter.scout = Mock(return_value=None)
    done = set()
    def scan():
        return dict(player_cm=[1,2,3], clusters=[
            dict(cluster=k, state="冷却中" if k in done else "现场有怪" if k==K else "未加载",
                 cd=k in done, distance_m=1, counts=[0 if k in done else len(v["roster"]),len(v["roster"])])
            for k,v in atlas.items()])
    hunter.scan = scan
    def track(session, nav, k, *, host_pid, fight, combat_log, timeout_s):
        assert k==K and host_pid==456 and fight
        for _ in range(2):
            combat_log(dict(kind="decision",frame=dict(enemies=[
                dict(uid=n,instance=t) for n,t in enumerate(atlas[k]["roster"])])))
        done.add(k)
        stock[ITEM] += 2
        return dict(reason="combat",combat=dict(reason="outside_fight",released=True,seen=True))
    monkeypatch.setattr(hunt_tracking, "track_cluster", Mock(side_effect=track))
    return hunter, stock


def test_stop_on_actual_gain_and_unique_enemies(hunt):
    hunter, stock = hunt
    assert hunter.collect(3,False) == "completed"
    assert hunter.run.finish("completed")["gained"] == {ITEM: 2}
    receipt, = hunter.run.details["receipts"]
    assert receipt["actual"]==K and receipt["gain"] == [2,0,0,0]
    assert len(receipt["enemies"]) == 3
    hunter.scout.assert_not_called()


def test_ingredients_and_standalone_quota_differ(hunt):
    hunter, stock = hunt
    stock[ITEM] = 1
    hunter.run.targets = {ITEM+10000:1}
    assert hunter.collect(3,True) == "ingredients_ready"
    assert hunter.collect(1,False) == "hunt_limit"
    assert hunter.run.remaining(hunter.run.refresh())[0] == {ITEM+10000:1}


def test_bad_encounter_never_counted(hunt):
    hunter, stock = hunt
    hunt_tracking.track_cluster.side_effect = None
    hunt_tracking.track_cluster.return_value = dict(reason="combat", combat=dict(reason="duration",released=True))
    with pytest.raises(ValueError,match="狩猎结算"):
        hunter.collect(1,False)
    assert not hunter.run.details["receipts"]


def test_direct_drop_gate_does_not_block_craft_inputs(hunt):
    hunter, stock = hunt
    assert [h._drop_gate(ITEM + i*10000) for i in range(4)] == [1, 1, 3, 6]
    hunter.run.targets = {ITEM+30000: 1}
    assert hunter.collect(1, False) == "world_level"
    hunt_tracking.track_cluster.assert_not_called()
    stock[ITEM] = 25
    assert hunter.collect(1, True) == "ingredients_ready"
    assert hunt_tracking.track_cluster.call_count == 1


def test_scout_tries_next_free_pin_and_selects_closest_floor():
    nav = Mock()
    nav.surfaces.side_effect = lambda pos, **kw: dict(candidates=[
        dict(feet_cm=(*pos[:2], 400)), dict(feet_cm=(*pos[:2], 90))])
    nav.locate.side_effect = lambda pos: dict(status="ok", feet_cm=pos)
    nav.preview.side_effect = lambda origin, *args, **kw: dict(
        status="ok", preview=True, links=[] if origin[0] == 6000 else ["SMRapidAscent"], estimated_seconds=3)
    pins = {10: (5000, 0, 0), 20: (6000, 0, 0)}
    assert h._scout_route(nav, (30000, 0, 0), (0, 0, 0), pins) == (20, (3200, 0, 90))


def test_no_teleport_on_unreachable_preview(hunt):
    hunter, _ = hunt
    x, y, z = hunter.atlas[K]["xyz_cm"]
    frame = dict(player_cm=[x+30000, y, z+96], clusters=[dict(cluster=K, cd=False, state="未加载")])
    hunter.pins = {10: (x+4600, y, z)}
    hunter.nav.surfaces.return_value = dict(candidates=[])
    assert h.Hunt.scout(hunter, frame, {K}) is frame
    assert hunter.run.details["scouts"][-1]["reason"] == "no_ground_route"
    hunter.session.fast_travel.assert_not_called()
    hunter.session.navigate.assert_not_called()


def test_unverified_or_missing_preview_cannot_start_navigation(monkeypatch,hunt):
    hunter, _ = hunt
    run = hunter.run
    run.preview = True
    monkeypatch.setattr(h, "_scan", lambda *_: hunter.scan())
    monkeypatch.setattr(h, "_navigation_files", lambda _: [])
    call = Mock(side_effect=AssertionError("unexpected movement"))
    monkeypatch.setattr(h, "_session", call)
    result = h.hunt(run, 5)
    assert result["status"]=="preview" and not result["gained"]
    assert result["details"]["candidates"][ITEM]["现场有怪"] == 1
    call.assert_not_called()


@pytest.mark.parametrize("targets", [{}, {ITEM:0}, {14030009:1}, {11403001:1}, {41030002:1}])
def test_reject_non_monster_ids_and_empty_quotas(targets):
    with pytest.raises(ValueError):
        resources.run_growth_resources(SimpleNamespace(provider="bridge"), "hunt_materials", targets)
