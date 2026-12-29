"""Offline desktop workflow. Never opens a host, launcher or client window."""
from collections import Counter
from dataclasses import replace
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from desktop import growth, release, route_map, worker
from plans.silver_city.src.services import runtime_paths
from plans.silver_city.src.services.growth import resources, service, skill_ui
from plans.silver_city.src.services.growth.planner import Catalog, Role, Snapshot, plan

BOOK = 11201002


def test_requests_have_separate_sequence_numbers_and_do_not_label_ready():
    a, b = [worker.Responses(dict(command="materials", run_id=k)) for k in ("a", "b")]
    x, y, z, hello = {}, {}, {}, {}
    a.stamp(x)
    b.stamp(y)
    a.stamp(z)
    worker.Responses(dict(command="check")).stamp(hello)
    assert (x["run_id"], x["seq"], z["seq"], y["run_id"], y["seq"]) == ("a", 1, 2, "b", 1)
    assert not hello and x["task"] == "materials"


@pytest.mark.parametrize("host,client,allowed", [(1, 2, True), (2, 1, False), (2, 2, False)])
def test_order_rechecked_in_worker(host, client, allowed, monkeypatch):
    import psutil
    def proc(pid):
        return SimpleNamespace(name=lambda: "AuraHost.exe" if pid == 4 else "SilverPalaceClient-Win64-Shipping.exe",
                               create_time=lambda: host if pid == 4 else client)
    monkeypatch.setattr(psutil, "Process", proc)
    req = dict(command="pose", run_id="new", game_pid=3, host_pid=4)
    if allowed:
        worker.check_order(req)
    else:
        with pytest.raises(ValueError, match="先启动常驻宿主"):
            worker.check_order(req)
    for invalid in (dict(host_pid=None), dict(host_pid=True), dict(host_pid=3), dict(host_pid=None, game_pid=None)):
        with pytest.raises(ValueError, match="先启动常驻宿主"):
            worker.check_order(dict(req, **invalid))
    def ended(pid):
        raise psutil.NoSuchProcess(pid)
    monkeypatch.setattr(psutil, "Process", ended)
    with pytest.raises(ValueError, match="已变化"):
        worker.check_order(req)


def test_reduced_map_clears_old_route_and_never_draws_teleports():
    events = []
    stream = route_map.RouteStream(lambda kind, **row: events.append((kind, row)))
    stream.observe(dict(player_cm=(1, 2, 3), point_id=9, stage="walking"))
    stream(dict(stage="plan", route=dict(status="ok", segments=[
        dict(corners_cm=[[1, 2, 3], [2, 4, 3]]), dict(link_id=55),
        dict(corners_cm=[[80, 40, 10], [90, 30, 10]]),
        dict(corners_cm=[[0, 4], [float("nan"), 0]]),
    ])))
    assert events[0][1]["map"]["path"] == [[[1, 2], [2, 4]], [[80, 40], [90, 30]]]
    assert events[0][1]["phase"] == "position"
    stream(dict(stage="plan", route=dict(status="ok", mesh_revision="old", segments=[
        dict(corners_cm=[[1, 2, 3], [2, 4, 3]])])))
    assert not stream.snapshot()["path"]
    stream(dict(stage="walk_replanned", feet_cm=(1, 3, 4)))
    assert stream.snapshot()["player"] == [1, 3]
    assert not stream.observe(dict(stage="finished"))["path"]
    assert route_map.xy([True, 0]) is None
    assert route_map.xy([float("inf"), 1]) is None
    assert not events[0][1]["map"].keys() - {"map_id", "revision", "point", "epoch", "path", "player"}


def test_release_data_contains_growth_files_and_contact_points():
    packed = {directory / name for directory, names in release.navigation_sources().items() for name in names}
    for file in ("alert.json", "clusters.json"):
        assert release.PLAN / "data/hunt-atlas" / file in packed
    assert {"tasks/growth_plan.yaml", "tasks/growth_resources.yaml"} <= set(release.PLAN_FILES)
    data = route_map.base_map()
    points = {row[0] for row in data["points"]}
    assert len(points) == len(data["points"])
    assert data["roads"] and data["map_id"] == route_map.MAP
    assert all(p.id in points for p in route_map.collection.EXTRA_CONTACTS)
    assert release.HOST_SHA256.upper() in (release.APP / "HostManager.cs").read_text("utf8")


def test_portable_records_and_node_are_outside_developer_checkout(monkeypatch, tmp_path):
    binary = tmp_path / "运行库/_internal/navigation/node.exe"
    binary.parent.mkdir(parents=True)
    monkeypatch.setattr(runtime_paths.sys, "frozen", True, raising=False)
    monkeypatch.setattr(runtime_paths.sys, "_MEIPASS", str(binary.parents[1]), raising=False)
    monkeypatch.setattr(runtime_paths.sys, "executable", str(tmp_path / "运行库/SilverWorker.exe"))
    assert runtime_paths.cache_dir("growth") == tmp_path / "本地数据/growth"
    with pytest.raises(RuntimeError, match="缺少寻路"):
        runtime_paths.navigation_node()
    binary.touch()
    assert runtime_paths.navigation_node() == str(binary)


@pytest.mark.parametrize("invalid", [
    dict(goals=""), dict(goals="1501=21 1501=22"), dict(goals="1501=0"), dict(skills="1502=auto"),
    dict(skills="1501=5/2/2/1/4"), dict(max_reviews=4), dict(max_hunts=146), dict(auto_supply=1),
    dict(max_energy=False), dict(max_energy=10.5), dict(max_energy=30, auto_supply=False),
    dict(claim_rewards=1), dict(max_stamina=100), dict(max_coins=-1), dict(max_energy=2**31),
    dict(coin_source="bad"), dict(unknown=True), dict(mode="reconcile"), dict(mode="inspect")])
def test_desktop_growth_parameter_contract(invalid):
    args = dict(mode="plan", goals="1501=21", auto_supply=True, inspection="a"*32)
    with pytest.raises(ValueError):
        worker.check_input("growth", {**args, **invalid}, True)


@pytest.mark.parametrize("mode", ["execute", "reconcile"])
def test_growth_requires_literal_confirmation(mode):
    with pytest.raises(ValueError, match="先确认"):
        worker.check_input("growth", dict(mode=mode, inspection="a"*32), 1)


@pytest.fixture
def demo(tmp_path, monkeypatch):
    levels = {(5, lv): (5000, 10) for lv in range(20, 31)}
    cat = Catalog(1, {BOOK: 5000}, {1: "盎司", BOOK: "经验书"}, levels, (20, 30), (1,), {(1, 0): {1: 20}})
    role = Role(1501, "侦探", 20, 0, 0, 20, 5, 1)
    state = Snapshot("private-account", 1, {1501: role, 1502: replace(role, id=1502, name="乙")}, {1: 100, BOOK: 1})
    ctx = SimpleNamespace(session=growth.Session(tmp_path), state=state, events=[], ui=Mock())
    ctx.reader = SimpleNamespace(pid=100, generation=2, snapshot=lambda: ctx.state, catalog=cat)
    ctx.ui.menu.location.return_value = "world"
    def commit(before, step, op):
        assert op == "confirm" and before == ctx.state
        stock = Counter(before.stock)
        stock.subtract(step.spend)
        ctx.state = replace(before, roles={**before.roles, step.after.id: step.after}, stock=dict(stock))
    ctx.ui.action.side_effect = commit
    monkeypatch.setattr(service, "CharacterUI", lambda r: ctx.ui)
    monkeypatch.setattr(skill_ui, "SkillUI", lambda r: ctx.ui)
    monkeypatch.setattr(service, "_world", lambda r: None)
    monkeypatch.setattr(resources, "_world", lambda r: None)

    def request(mode, **args):
        fields = worker.check_input("growth", dict(mode=mode, **args), mode in ("execute", "reconcile"))
        return ctx.session.run(ctx.reader, None, fields, lambda k, **row: ctx.events.append(row))
    ctx.request = request
    inspect = request("inspect")
    assert not inspect["same_account"] and "private-account" not in json.dumps(inspect)
    ctx.inputs = dict(inspection=inspect["inspection"], goals="1501=21")
    return ctx


def test_plan_matches_existing_service_and_preserves_order(demo):
    args = dict(demo.inputs, goals="1502=21 1501=21")
    result = demo.request("plan", **args)
    rows = result["goals"]
    expected = plan([(1502, 21), (1501, 21)], demo.state, demo.reader.catalog)[0]
    assert [r["name"] for r in rows] == ["乙", "侦探"]
    assert [r["reachable"] for r in rows] == [r["reachable"] for r in expected["goals"]]
    assert "乙" in result["growth"]["next"] and "5,000" in result["growth"]["missing"]
    assert "private-account" not in json.dumps(result)
    demo.request("save", **args)
    inspect = demo.request("inspect")
    assert inspect["same_account"] and inspect["saved"] == [[1502, 21], [1501, 21]]
    assert not demo.events and not demo.ui.action.called
    with pytest.raises(ValueError, match="失效"):
        demo.request("plan", **args)


@pytest.mark.parametrize("change", ["account", "client", "generation", "stock", "goals", "budget", "role"])
def test_approved_plan_is_bound_to_game_and_inventory(demo, change):
    args = dict(demo.inputs, approval=demo.request("plan", **demo.inputs)["approval"])
    if change == "account":
        demo.state = replace(demo.state, account="another")
    if change == "client":
        demo.reader.pid += 1
    if change == "generation":
        demo.reader.generation += 1
    if change == "stock":
        demo.state = replace(demo.state, stock={**demo.state.stock, BOOK: 2})
    if change == "goals":
        args["goals"] = "1502=21"
    if change == "budget":
        args["max_coins"] = 100
    if change == "role":
        demo.state = replace(demo.state, roles={1501: replace(demo.state.roles[1501], level=21)})
    with pytest.raises(ValueError):
        demo.request("execute", **args)
    assert not demo.ui.enter.called and not demo.ui.action.called
    assert not list(demo.session.directory.glob("*.json"))


def test_preview_then_execute_rotates_approval_and_checks_receipts(demo):
    args = demo.inputs
    result = demo.request("plan", **args)
    assert not result["complete"]
    preview = demo.request("preview", approval=result["approval"], **args)
    assert preview["approval"] != result["approval"] and not demo.ui.action.called
    assert demo.ui.back.call_count == 1 and demo.ui.leave.call_count == 1
    result = demo.request("execute", approval=preview["approval"], **args)
    assert result["complete"] and result["growth"]["completed"] == 2
    assert demo.ui.action.call_count == 2 and demo.state.roles[1501].level == 21
    assert demo.state.stock[1] == 70 and demo.state.stock[BOOK] == 0
    with pytest.raises(ValueError):
        demo.request("execute", approval=preview["approval"], **args)
    assert demo.ui.action.call_count == 2


def test_pending_persists_during_inspect_and_only_manual_reconcile_unlocks(demo):
    args = demo.inputs
    demo.ui.action.side_effect = TimeoutError("lost")
    result = demo.request("plan", **args)
    with pytest.raises(TimeoutError):
        demo.request("execute", approval=result["approval"], **args)
    demo.session = growth.Session(demo.session.directory)
    assert demo.request("inspect")["pending"]
    read = demo.request("inspect")
    assert read["pending"]
    args = dict(args, inspection=read["inspection"])
    assert "approval" not in demo.request("plan", **args)
    with pytest.raises(ValueError):
        demo.request("save", **args)
    result = demo.request("reconcile", inspection=read["inspection"])
    assert not result["verified"] and not demo.request("inspect")["pending"]
    assert demo.ui.action.call_count == 1


@pytest.mark.parametrize("budget,expected", [(0, 0), (29, 0), (30, 1), (60, 2)])
def test_training_sublayer_advances_only_after_inventory_receipt(demo, monkeypatch, budget, expected):
    demo.state = replace(demo.state, stock={1: 100, BOOK: 0})
    args = dict(demo.inputs, auto_supply=True, goals="1501=22", max_energy=budget, reserve_energy=60)
    def train(cfg, source, **kw):
        assert source == "farm_dungeon_materials" and kw["budget"] == {resources.ENERGY: 30}
        assert kw["reserve_energy"] == 60
        for phase in ("battle", "paid", "settled"):
            n = int(phase == "settled")
            kw["on_resource"]("training", dict(multiplier=1, target=1, phase=phase,
                                               copies=n, rounds=n, energy_spent=30*n), "试炼")
        demo.state = replace(demo.state, stock={**demo.state.stock, BOOK: 1})
        return dict(gained={BOOK: 1}, spent={resources.ENERGY: 30}, status="completed",
                    reason="completed", returned_to_world=True)
    farm = Mock(side_effect=train)
    monkeypatch.setattr(resources, "run_resource_task", farm)
    result = demo.request("plan", **args)
    assert not farm.called
    result = demo.request("execute", approval=result["approval"], **args)
    assert result["budget"]["energy_spent"] == expected*30
    assert result["growth"]["supplies"] == farm.call_count == expected
    assert result["complete"] == (expected == 2)
    assert demo.state.roles[1501].level == 20 + expected
    assert len([e for e in demo.events if e.get("phase") == "paid"]) == expected
    assert all(e["step"] == "farm_dungeon_materials" for e in demo.events if "training" in e)
    assert "private-account" not in json.dumps(demo.events)


@pytest.mark.parametrize("command,starts,ends", [("training", "reward", "settled"), ("growth", "supply", "verified")])
def test_do_not_turn_rejected_requests_into_charges(command, starts, ends):
    req = dict(command=command, run_id="a", confirmed=True)
    stream = worker.Responses(req)
    token = worker._responses.set(stream)
    try:
        assert not worker.requires_review(req)
        stream.stamp(dict(phase=starts))
        assert worker.requires_review(req)
        assert not worker.requires_review(dict(req, confirmed=False))
        stream.stamp(dict(phase=ends))
        assert not worker.requires_review(req)
    finally:
        worker._responses.reset(token)


def test_arcade_progress_counts_only_confirmed_receipts_and_resets_each_run():
    stream = worker.Responses(dict(command="coffee", run_id="a"))
    receipt = dict(phase="round", claimed=True, stamina_cost=5)
    skipped = dict(phase="round", claimed=False, stamina_cost=0)
    stream.stamp(receipt)
    stream.stamp(skipped)
    assert (skipped["rounds"], skipped["claims"], skipped["stamina_spent"]) == (2, 1, 5)
    new = worker.Responses(dict(command="vine", run_id="b"))
    new.stamp(dict(phase="round", won=True))
    receipt = dict(phase="claim_confirmed", copies=2, stamina_cost=10)
    new.stamp(receipt)
    assert receipt["claims"] == 1 and receipt["stamina_spent"] == 10 and "rounds" not in receipt


def test_growth_materials_share_the_original_session():
    events = []
    reporter = growth.Events(lambda kind, **row: events.append(row), "execute")
    item = route_map.collection.FIELDS["mistletoe"]
    targets = {item: 12}
    reporter.supply(dict(source="collect_materials", params=dict(targets=targets)))
    row = dict(target=12, initial=10, current=18, gained=8, available=8, shortage=4,
               complete=False, remaining=[1, 2], unknown=[], locked=[])
    reporter.resource("materials", dict(complete=False, stage="credited", item=item, point_id=22,
                      player_cm=[100, 200, 300], materials={route_map.collection.NAMES[item]: row}), targets)
    reporter.resource("map", dict(stage="walking", feet_cm=[120, 200, 300]), targets)
    assert all(e["step"] == "collect_materials" for e in events)
    assert events[1]["materials"]["mistletoe"]["gained"] == 8
    assert events[2]["map"]["player"] == [120, 200] and events[2]["map"]["point"] == 22
    assert "materials" not in events[2]


def test_growth_skill_target_and_saved_plan_roundtrip(demo):
    from plans.silver_city.src.services.growth.skills import Skill
    role = replace(demo.state.roles[1501], skill_levels=(1, 1, 1, 1, 0), skill_bonus=(0,)*5)
    demo.state = replace(demo.state, roles={1501: role})
    nodes = tuple(Skill(i+1, f"技能{i+1}", value, 1, (0,), ({1: 1},))
                  for i, value in enumerate(role.skill_levels))
    demo.reader.catalog = replace(demo.reader.catalog, skills={1501: nodes})
    read = demo.request("inspect")
    args = dict(inspection=read["inspection"], goals="1501=20", skills="1501=1/1/1/1/1")
    result = demo.request("save", **args)
    assert "1/1/1/1/1" in result["goals"][0]["skills"]
    read = demo.request("inspect")
    assert read["saved_skills"]["1501"] == [1, 1, 1, 1, 1]
    args["inspection"] = read["inspection"]
    planned = demo.request("plan", **args)
    result = demo.request("execute", approval=planned["approval"], **args)
    assert result["complete"] and "技能5" in result["growth"]["last_change"]
    assert demo.state.roles[1501].skill_levels == (1, 1, 1, 1, 1)
