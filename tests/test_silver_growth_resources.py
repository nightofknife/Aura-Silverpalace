"""Offline checks of world task adapters. Never spend energy or claim rewards."""
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plans.silver_city.src.services import daily_preparation as training, material_collection, daily_rewards
from plans.silver_city.src.services.growth import resources as res
from plans.silver_city.src.services.growth.planner import Snapshot


@pytest.mark.parametrize("value", ['{"1":5,"1":7}', {1: 1, "1": 1}, {True: 1}, {1: False},
                                  {41030001: 0}, {1: -1}, {"1.5": 1}, '[]'])
def test_reject_unbounded_or_invalid_target(value):
    with pytest.raises(ValueError):
        res.amounts(value)


@pytest.mark.parametrize("mesh", ["walk-main.detour", "walk-main.detour.gz"])
def test_navigation_accepts_export_and_repository_mesh(monkeypatch, tmp_path, mesh):
    from plans.silver_city.src.services import navigation_planner, material_index
    monkeypatch.setattr(navigation_planner, "DEFAULT_PC_NAVIGATION", tmp_path)
    monkeypatch.setattr(material_index, "DIRECTORY", tmp_path)
    revision = "a" * 64
    (tmp_path / "navigation-index.json").write_text('{"mesh_revision":"' + revision + '"}')
    assert res._navigation_files(False) == ["walk-main.detour"]
    (tmp_path / mesh).touch()
    assert res._navigation_files(False) == []
    package = material_index.bundle_path(revision)
    assert res._navigation_files(True) == [package.name]
    package.touch()
    assert res._navigation_files(True) == []


def test_alternatives_cap_shared_solution():
    items = {11740001: 3, 11740002: 3, 14050001: 4, 41030001: 1, 1: 8000}
    options = res.supply_options(dict(items=items, xp=12345), {14300001: 4})
    assert options["convert_materials"]["targets"] == {11740001: 3, 11740002: 1}
    assert options["collect_materials"]["targets"] == {41030001: 1}
    assert options["farm_dungeon_materials"]["target_xp"] == 12345
    assert options["synthesize_materials"]["targets"] == {14050001: 4}
    assert 14050001 not in options["shop_exchange"]["targets"]
    assert all(v["preview"] for v in options.values())


@pytest.fixture
def env(monkeypatch):
    reader = Mock()
    stock = {1: 50, 11201001: 0, 11201002: 1, 11740001: 0, 41030001: 2}
    reader.snapshot.side_effect = lambda: Snapshot("a", 2, {}, stock.copy())
    reader.catalog.books = {11201001: 2000, 11201002: 5000}
    monkeypatch.setattr(res, "_world", Mock())
    monkeypatch.setattr(res, "_navigation_files", lambda _: [])
    monkeypatch.setattr(res, "_session", lambda *_: nullcontext(object()))
    monkeypatch.setattr(res, "_availability", lambda r, groups: (90, {k: "ready" for k in groups}))
    return stock, reader


def dungeon(env, monkeypatch, *, targets=None, xp=7000, preview=False, items=None):
    stock, reader = env
    items = items or {11201002: 1, 1: 10}
    def one(*args, **kwargs):
        assert kwargs["target"] == 1
        for k, n in items.items():
            stock[k] += n
        last = dict(claimed=True, group_id=20101, difficulty=2,
                    rewards=[dict(item_id=k, count=n) for k, n in items.items()])
        return dict(last=last, copies=1, energy_spent=30, reason="completed")
    monkeypatch.setattr(training, "run_training", Mock(side_effect=one))
    return res.Supply(None, reader, "farm_dungeon_materials", targets or {}, xp, preview)


def test_exp_rechecks_each_round(env, monkeypatch):
    result = dungeon(env, monkeypatch).train(90, 0, "highest_unlocked")
    assert result["status"] == "completed" and result["remaining_xp"] == 0
    assert result["spent"] == {770003: 60} and result["gained"] == {1: 20, 11201002: 2}
    assert training.run_training.call_count == 2


@pytest.mark.parametrize("energy,reserve,expected", [(0, 0, "budget"), (29, 0, "budget"), (90, 61, "energy")])
def test_never_over_budget(env, monkeypatch, energy, reserve, expected):
    report = dungeon(env, monkeypatch).train(energy, reserve, 1)
    assert report["reason"] == expected and not report["spent"]
    training.run_training.assert_not_called()


def test_no_progress_and_partial(env, monkeypatch):
    report = dungeon(env, monkeypatch, items={1: 10}).train(90, 0, 1)
    assert report["reason"] == "no_progress" and report["remaining_xp"] == 7000
    assert training.run_training.call_count == 1
    report = dungeon(env, monkeypatch).train(30, 0, 1)
    assert report["status"] == "partial" and report["remaining_xp"] == 2000


def test_locked_terrain_and_preview(env, monkeypatch):
    task = dungeon(env, monkeypatch)
    monkeypatch.setattr(res, "_navigation_files", lambda _: ["navigation-index.json"])
    assert task.train(90, 0, 1)["reason"] == "navigation_missing"
    monkeypatch.setattr(res, "_availability", lambda r, groups: (90, {k: "locked" for k in groups}))
    assert task.train(90, 0, 1)["reason"] == "locked"
    task.preview = True
    assert task.train(90, 0, 1)["status"] == "preview"
    training.run_training.assert_not_called()


def test_bad_receipt_stops(env, monkeypatch):
    task = dungeon(env, monkeypatch)
    training.run_training.side_effect = None
    training.run_training.return_value = dict(reason="completed", copies=1, energy_spent=30,
        last=dict(group_id=20101, claimed=True, rewards=[dict(item_id=11201001, count=1)]))
    with pytest.raises(ValueError, match="结算"):
        task.train(90, 0, 1)
    assert training.run_training.call_count == 1


def test_collection_counts_deltas_not_visits(env, monkeypatch):
    stock, reader = env
    monkeypatch.setattr(res, "_spots", lambda *_: {41030001: dict(available=1)})
    def gather(session, targets):
        assert targets == {41030001: 3}
        stock[41030001] += 1
        return dict(complete=False)
    monkeypatch.setattr(material_collection, "collect", gather)
    report = res.Supply(None, reader, "collect_materials", {41030001: 3}, 0, False).gather()
    assert report["status"] == "partial" and report["remaining"] == {41030001: 2}
    assert report["gained"] == {41030001: 1}


def test_account_change_or_negative_is_not_a_receipt():
    before = Snapshot("a", 1, {}, {1: 5})
    for bad in (replace(before, account="b"), replace(before, stock={1: 4})):
        with pytest.raises(ValueError):
            res._changes(before, bad)


def test_daily_receipt(env, monkeypatch):
    stock, reader = env
    def run(groups, preview):
        assert groups == ["daily"] and preview is False
        stock[1] += 200
        return dict(message="ok")
    monkeypatch.setattr(daily_rewards, "RewardTask", lambda *a, **kw: SimpleNamespace(run=run))
    result = res.Supply(None, reader, "daily_rewards", {}, 0, False).rewards(["daily"])
    assert result["gained"] == {1: 200} and result["returned_to_world"]


def test_unloaded_pass_is_not_reported_as_zero():
    task = daily_rewards.RewardTask(Mock())
    task.request = Mock(return_value="unloaded")
    assert task.read("battle_pass", allow_unloaded=True)[1] == dict(unloaded=True, pending=None)


def test_obtain_popup_uses_exact_exit():
    from test_silver_umg import _LUA
    from plans.silver_city.src.services.umg_query import _OBTAIN_EXIT
    lua = pytest.importorskip("lupa.lua54").LuaRuntime()
    lua.execute(_LUA + """
panel.kind='UMG_Common_ObtainItemsUI_C'
frame=node('UMG_Common_ObtainItemsUI_Frame',panel)
node('Button_List',frame,'Button')
node('Btn_Exit',frame,'Button')
""")
    assert lua.execute(_OBTAIN_EXIT + "return obtainExit(panel):GetName()") == "Btn_Exit"
    lua.execute("frame.vis=1")
    assert lua.execute(_OBTAIN_EXIT + "return obtainExit(panel)") is None


def test_route_keys_use_bridge_even_when_key_release_is_needed(monkeypatch):
    from plans.silver_city.src.services.growth.route_keys import RouteKeys
    from plans.silver_city.src.services import bridge_io
    reader = Mock(pid=44, uid="98", generation=1)
    reader.target.is_foreground.return_value = reader.target.is_minimized.return_value = False
    bus = Mock(side_effect=[dict(ok=True, result="sent"),
                            dict(ok=True, command="key_release", key="LK_Key_W", released=True)])
    monkeypatch.setattr(bridge_io, "exchange", bus)
    keys = RouteKeys(reader)
    keys.key_down("w")
    keys.release_all()
    assert b"LK_Key_W" in bus.call_args_list[0].args[1]
    assert bus.call_args_list[1].args[1].startswith(b"KEY_RELEASE LK_Key_W")
    assert not keys.held
