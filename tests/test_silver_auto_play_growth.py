"""Single-step auto-play growth and reserve scenarios with offline character and training receipts."""
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml

from plans.silver_city.src.services import daily_preparation
from plans.silver_city.src.services.auto_play import service as auto
from plans.silver_city.src.services.auto_play.growth import GROUPS, Growth, _reference
from plans.silver_city.src.services.growth import resources, service
from plans.silver_city.src.services.growth.planner import Catalog, Role, Snapshot

BOOK, FLUID, STANDARD, PICKUP = 11201001, 11740001, 14300001, 41030001
CASES = yaml.safe_load((Path(__file__).resolve().parents[1] / "docs/pre-design/auto-play-cases.yaml")
                       .read_text(encoding="utf8"))


def test_live_marker_is_not_teleport_spawn():
    from plans.silver_city.src.services.growth.entrance import nearby_options
    lua = pytest.importorskip("lupa.lua54").LuaRuntime()
    lua.execute("""
    row={ID=20101,State=2,bPendingAward=false}
    tag={TagID=104115,MapID=100,SubRegionID=100001001002,bUnlock=true,TagType=8,
         LocationX=155451.42,LocationY=53988.99,LocationZ=32072.24}
    point={ID=1112463,Type=106,TemplateID=241406002,POITaskID=0,MapID=100001001002,
           Position={x=155766.42,y=53988.99,z=31972.24}}
    local d={GetWorldDungeonInfo=function()return row end,IsWorldDungeonUnlock=function()return true end,
             IsDungeonGroupUnlock=function()return true end,GetDungeonTabIDByGroupID=function()return 3 end}
    local modules={RepeatableDungeonSystem=d,MapSubModule={GetTagData=function()return tag end},
                   LocationPointModule={SubSystems={TeleportPoint={TeleportPointInstTable={[1112463]=point}}}}}
    _SP={ModuleManager={CurrentModule={SubModules=modules}},NetWork={GetPlayerUID=function()return 19 end},
         DataManager={DataTableMap={P_RepeatableDungeonsGroupTable={[20101]={ID=20101,TeleportPointID=1112463}},
          C_RepeatableDungeonsGroupTable={[20101]={ID=20101,DungeonGroupName=123}}}},
         LocalizeUtil={GetLocalizeText=function()return '实战锻炼' end}}
    """)
    reader = SimpleNamespace(uid="19",request=lua.execute)
    assert nearby_options(reader,20101)["entrance_marker"] == (155451.42,53988.99,32072.24)
    lua.execute("tag.bUnlock=false")
    assert nearby_options(reader,20101) == {}
    lua.execute("tag.bUnlock=true tag.TagID=104114")
    assert nearby_options(reader,20101) == {}
    assert nearby_options(reader,20103) == {}


@pytest.fixture
def game(tmp_path, monkeypatch):
    a = Role(1, "甲", 1, 0, 0, 3, 4, 1)
    b = replace(a, id=2, name="乙")
    cat = Catalog(1, {BOOK: 100}, {}, {(4, level): (100, 20) for level in range(1, 7)},
                  (3, 6), (2,), {(1, 0): {1: 10, FLUID: 2, PICKUP: 1}})
    data = SimpleNamespace(stock={BOOK: 0, FLUID: 0, STANDARD: 0, PICKUP: 1, 1: 100},
                           world=1, roles={1: a, 2: b}, energy=240,
                           access={group: "ready" for group in GROUPS.values()})
    data.reader = SimpleNamespace(catalog=cat, target=SimpleNamespace(operation=nullcontext),
                                  snapshot=lambda: Snapshot("acct", data.world, data.roles.copy(), data.stock.copy()))
    data.growth = Growth(SimpleNamespace(provider="bridge"), data.reader, directory=tmp_path)
    def choose_one(goals=()):
        energy, access = data.growth.availability()
        return data.growth.choose(goals, data.reader.snapshot(), min(energy, 30), access)
    data.choose = choose_one
    data.store = lambda: service.Store(tmp_path, "acct")
    data.ui = Mock()
    data.items = {20101: {BOOK: 1}, 20103: {1: 20}, 20601: {FLUID: 3}}

    def confirm(state, step, verb):
        assert verb == "confirm" and state == data.reader.snapshot() and data.store().data["pending"]
        for key, count in step.spend.items():
            data.stock[key] -= count
        data.roles[step.before.id] = step.after

    def train(session, *, category, stage, difficulty, target, reserve_energy, progress=None,
              multiplier, options, on_settled):
        assert session == "session" and data.store().data["pending"]
        group = daily_preparation.training_group(category, stage)
        copies = rounds = 0
        while copies < target:
            n = min(multiplier, target - copies)
            assert data.energy - reserve_energy >= 30 * n
            items = data.items[group]
            for key, count in items.items():
                data.stock[key] += count * n
            data.energy -= 30 * n
            rounds += 1
            copies += n
            if progress:
                progress(dict(phase="paid", multiplier=n, round=rounds, round_energy_spent=30*n))
            last = dict(claimed=True, group_id=group, status="completed", multiplier=n, energy_spent=n*30,
                        difficulty=2 if difficulty == "highest_unlocked" else difficulty,
                        rewards=[dict(item_id=k, count=v*n) for k, v in items.items()])
            if on_settled(last) is False:
                break
        return dict(reason="completed" if copies == target else "replan", copies=copies, rounds=rounds,
                    energy_spent=30*copies, last=last)

    data.ui.action.side_effect = confirm
    data.train = Mock(side_effect=train)
    monkeypatch.setattr(service, "_enter_character", lambda reader, skills: data.ui)
    monkeypatch.setattr(service, "_world", Mock())
    monkeypatch.setattr(resources, "_world", Mock())
    monkeypatch.setattr(resources, "_navigation_files", lambda gather: [])
    monkeypatch.setattr(resources, "_session", lambda *_: nullcontext("session"))
    monkeypatch.setattr(resources, "_availability",
                        lambda reader, groups: (data.energy, {k: data.access.get(k, "locked") for k in groups}))
    monkeypatch.setattr(daily_preparation, "run_training", data.train)
    return data


def test_empty_goals_ignore_saved_plan_and_spend_only_whole_copies(game):
    game.store().update(goals=[[1, 6]], skills={"1": "auto"})
    game.energy = 137
    for _ in range(4):
        choice = game.choose()
        assert choice["kind"] == "stock" and choice["cost"] == 30
        assert game.growth.execute(choice)["energy_spent"] == 30
    assert game.energy == 17 and game.choose() is None
    game.ui.action.assert_not_called()
    assert game.store().data["goals"] == [[1, 6]] and game.store().data["skills"] == {"1": "auto"}


def test_paid_supply_then_level_then_reserve_with_shared_energy(game):
    game.store().update(goals=[[2, 6]], skills={"2": "auto"})
    game.energy = 90
    for kind, cost in (("supply", 30), ("upgrade", 0), ("supply", 30), ("upgrade", 0), ("stock", 30)):
        choice = game.choose([(1, 3)])
        assert (choice["kind"], choice["cost"]) == (kind, cost)
        result = game.growth.execute(choice)
        assert not result["blocked"] and result["energy_spent"] == cost
    assert game.energy == 0 and game.growth.flow.energy == 90 and game.choose([(1, 3)]) is None
    assert game.roles[1].level == 3 and game.roles[1].stage == 0 and game.roles[2].level == 1
    assert game.store().data["goals"] == [[2, 6]] and game.store().data["skills"] == {"2": "auto"}
    assert game.ui.leave.call_count == 2 and not game.store().data["pending"]


def test_gated_role_next_goal_then_prepare_only_one_breakthrough(game):
    game.roles[1] = replace(game.roles[1], level=3)
    game.stock[BOOK] = 1
    goals = [(1, 6), (2, 2)]
    choice = game.choose(goals)
    assert choice["role"] == 2 and choice["kind"] == "upgrade"
    game.growth.execute(choice)
    choice = game.choose(goals)
    assert choice["kind"] == "stock" and choice["group_id"] == 20601
    game.growth.execute(choice)
    assert game.stock[FLUID] == 3 and game.choose(goals)["group_id"] == 20101
    game.world = 2
    choice = game.choose(goals)
    assert choice["kind"] == "breakthrough"
    game.growth.execute(choice)
    assert game.roles[1].cap == 6 and game.stock[FLUID] == 1


def test_shared_conversion_stock_allocated_once(game):
    game.roles = {k: replace(v, level=3) for k, v in game.roles.items()}
    game.stock[STANDARD] = 2
    assert game.choose([(1, 4)])["group_id"] == 20101
    choice = game.choose([(1, 4), (2, 4)])
    assert choice["group_id"] == 20601 and choice["role"] == 2


def test_reference_and_inventory_coverage_follow_world_and_template(game):
    cat = game.reader.catalog
    assert _reference(game.reader.snapshot(), cat) == (200, 40)
    game.world = 2
    assert _reference(game.reader.snapshot(), cat) == (500, 110)
    game.roles[2] = replace(game.roles[2], template=2)
    cat.recipes[2, 0] = {1: 30}
    assert _reference(game.reader.snapshot(), cat) == (1000, 240)
    game.stock.update({BOOK: 4, 1: 100})
    choice = game.choose()
    assert choice["group_id"] == 20101
    game.growth.execute(choice)
    assert game.choose()["group_id"] == 20103


def test_unknown_reference_alternates_available_sources(game):
    del game.reader.catalog.levels[4, 1]
    first = game.choose()
    assert first["group_id"] == 20101
    game.growth.execute(first)
    assert game.choose()["group_id"] == 20103


def test_no_progress_excludes_same_source_for_supply_and_reserves(game):
    game.items[20101] = {1: 20}
    choice = game.choose([(1, 3)])
    receipt = game.growth.execute(choice)
    assert receipt["blocked"] and receipt["energy_spent"] == 30
    assert game.choose([(1, 3)])["group_id"] == 20103
    game.items[20103] = {FLUID: 1}
    assert game.growth.execute(game.choose())["blocked"]
    assert game.choose() is None


@pytest.mark.parametrize("status", ["locked", "pending"])
def test_skip_unavailable_and_never_redeem_pending(game, status):
    game.access[20101] = status
    assert game.choose([(1, 2)])["group_id"] == 20103
    game.access[20103] = status
    assert game.choose([(1, 2)]) is None and game.choose() is None
    game.train.assert_not_called()


def test_reserve_and_access_rechecked_before_payment(game):
    game.energy = 61
    first = game.choose()
    assert game.growth.execute(first, reserve_energy=32)["blocked"]
    choice = game.choose()
    assert first["group_id"] != choice["group_id"]
    game.access[choice["group_id"]] = "pending"
    assert game.growth.execute(choice)["blocked"]
    game.access[choice["group_id"]] = "ready"
    assert game.choose() is None
    game.train.assert_not_called()
    assert not game.store().data["pending"]


def test_change_or_reuse_of_decision_never_submits(game):
    choice = game.choose()
    with pytest.raises(ValueError, match="失效"):
        game.growth.execute(dict(choice, cost=0))
    with pytest.raises(ValueError, match="失效"):
        game.growth.execute(choice)
    choice = game.choose()
    game.stock[1] += 1
    with pytest.raises(ValueError, match="库存"):
        game.growth.execute(choice)
    game.train.assert_not_called()


def test_uncertain_stock_receipt_protects_both_entrances(game):
    game.train.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        game.growth.execute(game.choose())
    assert game.store().data["pending"]["supply"]["group_id"] == 20101
    with pytest.raises(ValueError, match="未确认"):
        game.growth.execute(game.choose())
    with pytest.raises(ValueError, match="未确认"):
        service.run(game.reader, "execute", [(1, 2)], directory=game.growth.directory)
    assert game.train.call_count == 1


@pytest.mark.parametrize("goals", [[], [(1, 3)]])
def test_verified_debit_survives_failed_return_and_is_not_counted_twice(game, goals):
    game.growth.on_paid = Mock()

    def victory_timeout(*args, progress, **kwargs):
        progress(dict(phase="reward", multiplier=1))
        game.growth.on_paid.assert_not_called()
        progress(dict(phase="paid", multiplier=1, energy_spent=0))
        progress(dict(phase="paid", multiplier=1, energy_spent=0))
        raise TimeoutError("victory")

    game.train.side_effect = victory_timeout
    with pytest.raises(TimeoutError):
        game.growth.execute(game.choose(goals))
    game.growth.on_paid.assert_called_once_with(30)
    assert game.store().data["pending"]


def test_regular_growth_pending_also_protects_auto_play(game):
    game.store().update(pending={"step": "unknown"})
    game.stock[BOOK] = 1
    with pytest.raises(ValueError, match="未确认"):
        game.growth.execute(game.choose([(1, 2)]))
    game.ui.action.assert_not_called()


def test_blocked_gather_does_not_retry_or_enter_shop(game, monkeypatch):
    game.stock.update({PICKUP: 0, FLUID: 2})
    game.world = 2
    game.roles[1] = replace(game.roles[1], level=3)
    dispatch = Mock(return_value=dict(returned_to_world=True, status="blocked", reason="exhausted",
                                      gained={}, spent={}))
    monkeypatch.setattr(resources, "run_resource_task", dispatch)
    goals = [(1, 4)]
    assert game.growth.execute(game.choose(goals))["blocked"]
    assert dispatch.call_count == 1 and dispatch.call_args.args[1] == "collect_materials"
    assert game.choose(goals)["kind"] == "stock"


@pytest.mark.parametrize("case", CASES["stock_cases"], ids=lambda c: c["id"])
def test_stock_cases_from_design(game, case):
    expect = case["expected"]
    if "next_break_missing" in case:
        game.roles[1] = replace(game.roles[1], level=3)
        # The target crosses two breakthroughs, but only the nearest one needs a reserve.
        game.reader.catalog = replace(game.reader.catalog, caps=(3, 6, 9), gates=(2, 3),
                                      recipes={(1, 0): {FLUID: case["next_break_missing"]["fluid"]},
                                               (1, 1): {FLUID: case["later_break_missing"]["fluid"]}})
        goals = [(1, 7)]
        game.items[20601] = {FLUID: case["confirmed_drop"]["fluid"]}
        choice = game.choose(goals)
        assert choice["group_id"] == 20601
        game.growth.execute(choice)
        after = game.choose(goals)
        assert after["kind"] == "stock" and after["role"] is None
        assert expect["next_action"] == "stock_general" and after["group_id"] in (20101, 20103)
        assert int(after["group_id"] == 20601) == expect["more_fluid_runs"]
        return

    prices = {20101: "xp", 20103: "money"}
    xp, money = case["reference"]
    for lv in (1, 2):
        game.reader.catalog.levels[4, lv] = (xp // 2, money // 2)
    game.stock[BOOK] = case["available"][0] // 100
    game.stock[1] = case["available"][1]
    for gid, price in prices.items():
        if price in case.get("locked", []):
            game.access[gid] = "locked"
    choice = game.choose()
    assert (prices[choice["group_id"]] if choice else "blocked") == expect["first"]
    if "after_drop" in expect:
        xp, money = case["confirmed_drop"]
        game.items[choice["group_id"]] = {BOOK: xp // 100, 1: money}
        game.growth.execute(choice)
        assert prices[game.choose()["group_id"]] == expect["after_drop"]
    if "spent" in expect:
        assert game.growth.flow.energy == expect["spent"]


@pytest.mark.parametrize("case", CASES["energy_cases"], ids=lambda c: c["id"])
def test_full_round_from_design_charges_once_per_receipt(game, tmp_path, monkeypatch, case):
    """Real Run, Planner and Journal; all state reads and game actions are synthetic."""
    game.energy = case["energy"]
    ids = {"A": 1, "B": 2}
    targets = {}
    for name in case["goals"]:
        cid = ids[name]
        if name in case.get("world_blocked", []):
            game.roles[cid] = replace(game.roles[cid], level=3)
            targets[cid] = 4
        else:
            # Simulate a first level requiring exactly the configured number of one-book drops.
            game.reader.catalog.levels[4, 1] = (case["goal_copies_needed"] * 100, 20)
            targets[cid] = 2
    if case.get("old_growth_goals"):
        game.store().update(goals=[[ids[key], 2] for key in case["old_growth_goals"]])
    monkeypatch.setattr(auto, "_world", Mock())
    monkeypatch.setattr(service, "DEFAULT_DIR", tmp_path)
    monkeypatch.setattr(auto, "cache_dir", lambda key: tmp_path / key)
    options = auto.Options(goals=" ".join(f"{k}={v}" for k, v in targets.items()), games="off", multiplier=1)
    journal = auto.Journal("acct", tmp_path / "journal")
    run = auto.Run(game.growth.config, game.reader, journal, progress=Mock())
    run.activities.status = lambda: dict(stamina=0, coins=0, securities=0, houses={}, income=False,
                                         dispatch=False, daily=False, battle_pass=False,
                                         daily_points=0, daily_claimed=[], daily_tiers=[])
    report = run.start("execute", options, run.read())
    expected = case["expected"]
    copies = [row["step"] for row in journal.data["history"] for r in row["receipts"] if r["action"] == "training"
              for _ in range(r["energy_spent"] // CASES["energy_price"])]
    assert copies == ["supply"] * expected["goal_copies"] + ["stock"] * expected["stock_copies"]
    assert game.energy == expected["left"]
    assert report["energy_spent"] == len(copies) * CASES["energy_price"] == case["energy"] - game.energy
    assert [name for name, cid in ids.items() if game.roles[cid].level == 2] == expected.get("upgraded", [])
    assert [name for name in case["goals"] if game.roles[ids[name]].level < targets[ids[name]]] == expected.get("keep", [])
    assert not journal.pending and not game.store().data["pending"]


@pytest.fixture
def batch(game, monkeypatch, tmp_path):
    monkeypatch.setattr(auto, "_world", Mock())
    monkeypatch.setattr(service, "DEFAULT_DIR", tmp_path)
    monkeypatch.setattr(auto, "cache_dir", lambda key: tmp_path / key)
    game.journal = auto.Journal("acct", tmp_path / "journal")
    game.progress = []
    run = auto.Run(game.growth.config, game.reader, game.journal, progress=game.progress.append)
    run.activities.status = lambda: dict(stamina=0, coins=0, securities=0, houses={}, income=False,
                                         dispatch=False, daily=False, battle_pass=False,
                                         daily_points=0, daily_claimed=[], daily_tiers=[])
    game.run = run
    return game


@pytest.mark.parametrize("fixed", [True, False])
@pytest.mark.parametrize("target,maximum,reserve,rate,expected", [
    (6,180,0,2,[60,60,60]), (6,160,0,2,[60,60,30]), (6,0,0,1,[30]*6),
    (0,59,0,2,[30]), (0,0,181,2,[30]),
    (0,0,130,2,[60,30]), (1,0,0,2,[30]), (0,0,0,2,[60]*4)])
def test_one_training_session_per_batch(batch, fixed, target, maximum, reserve, rate, expected):
    batch.access[20103] = "locked"
    args = dict(category="日常筹备", stage="实战锻炼") if fixed else {}
    opt = auto.Options(**args, target=target, max_energy=maximum, reserve_energy=reserve,
                       difficulty=2, multiplier=rate, auto_parry=False, auto_skill=False)
    run = batch.run
    preview = run.start("plan", opt, run.read())
    assert (preview["planned_energy"], preview["planned_rounds"]) == (sum(expected), len(expected))
    assert not batch.train.called and not batch.journal.path.exists()
    result = run.start("execute", opt, run.read())
    fields = batch.train.call_args.kwargs
    assert batch.train.call_count == 1 and fields["target"] == sum(expected)//30
    assert fields["multiplier"] == preview["planned_multiplier"] == expected[0] // 30
    assert batch.store().data["last_supply"]["multiplier"] == fields["multiplier"]
    assert batch.journal.data["options"]["multiplier"] == rate
    assert fields["difficulty"] == 2 and fields["options"] == opt.combat
    assert result["training_rounds"] == len(expected) and result["run_energy_spent"] == sum(expected)
    assert result["training_copies"] == sum(expected)//30 and result["complete"]
    receipts = batch.journal.data["history"][0]["receipts"]
    assert [r["energy_spent"] for r in receipts if r["action"] == "training"] == expected
    assert result["stock_xp"] == sum(expected)//30*100
    assert not batch.journal.pending and not batch.store().data["pending"]


@pytest.mark.parametrize("settings", [{}, {"goals": "1=2"}, {"category": "日常筹备", "stage": "实战锻炼"}],
                         ids=["stock", "supply", "fixed"])
@pytest.mark.parametrize("energy,copies", [(29, 0), (30, 1), (59, 1), (60, 2)])
def test_training_multiplier_at_dispatch(batch, settings, energy, copies):
    batch.energy = energy
    options = auto.Options(**settings)
    plan = batch.run.start("plan", options, batch.run.read())
    assert plan["planned_copies"] == plan["planned_multiplier"] == copies
    result = batch.run.start("execute", options, batch.run.read())
    assert result["run_energy_spent"] == copies * 30
    if not copies:
        batch.train.assert_not_called()
        assert not batch.journal.data["history"]
        return
    assert f"首场 ×{copies}" in plan["summary"]
    batch.train.assert_called_once()
    request = batch.train.call_args.kwargs
    assert (request["target"], request["multiplier"]) == (copies, copies)


@pytest.mark.parametrize("planned,actual,expected", [(59, 60, 1), (60, 59, 1), (60, 29, 0)])
def test_final_balance_check_can_only_reduce_training_command(game, planned, actual, expected):
    action = game.growth.choose([], game.reader.snapshot(), planned, game.access)
    assert action["multiplier"] == planned // 30
    game.energy = actual
    result = game.growth.execute(action)
    assert result["energy_spent"] == expected * 30
    if not expected:
        game.train.assert_not_called()
        assert not game.store().data["pending"]
        return
    request = game.train.call_args.kwargs
    assert (request["target"], request["multiplier"]) == (expected, expected)
    assert game.store().data["last_supply"]["multiplier"] == expected


def test_single_copy_command_rejects_double_payment_report(batch):
    def wrong_rate(*args, progress, **kwargs):
        progress(dict(phase="paid", round=1, multiplier=2, round_energy_spent=60))

    batch.train.side_effect = wrong_rate
    with pytest.raises(ValueError, match="历练领取份数异常"):
        batch.run.start("execute", auto.Options(target=1), batch.run.read())
    assert batch.store().data["pending"]["supply"]["multiplier"] == 1
    assert batch.journal.pending and not batch.journal.pending["receipts"]
    batch.train.assert_called_once()


def test_partial_batch_stops_after_two_payments_and_only_one_inventory_receipt(batch):
    def broken(*a, progress, on_settled, **kwargs):
        batch.stock[BOOK] += 2
        progress(dict(phase="paid", round=1, multiplier=2))
        on_settled(dict(group_id=20101, claimed=True, difficulty=2, multiplier=2, energy_spent=60,
                        status="completed", rewards=[dict(item_id=BOOK, count=2)]))
        progress(dict(phase="paid", round=2, multiplier=2))
        progress(dict(phase="paid", round=2, multiplier=2))
        raise TimeoutError
    batch.train.side_effect = broken
    with pytest.raises(TimeoutError):
        batch.run.start("execute", auto.Options(), batch.run.read())
    cold = auto.Journal("acct", batch.journal.path.parent)
    assert cold.totals["energy_spent"] == 120 and cold.totals["stock_xp"] == 200
    assert cold.pending and batch.store().data["pending"] and batch.train.call_count == 1


@pytest.mark.parametrize("submitted", [False, True, None])
def test_second_entrance_must_have_unsubmitted_proof_and_resume_only_unpaid_copies(batch, submitted):
    game_train = batch.train.side_effect
    def late_control(*args, **kwargs):
        if batch.train.call_count > 1:
            return game_train(*args, **kwargs)
        first = game_train(*args, **dict(kwargs, target=2))
        raise auto.TargetRuntimeError("daily_control", "等待站稳", dict(
            daily_preparation=dict(group_id=20101, challenge_submitted=submitted, claimed=False),
            training_progress=dict(rounds=1, copies=2, energy_spent=first["energy_spent"])))
    batch.train.side_effect = late_control
    opt = auto.Options(target=6, category="日常筹备", stage="实战锻炼")
    if submitted is not False:
        with pytest.raises(auto.TargetRuntimeError):
            batch.run.start("execute", opt, batch.run.read())
        assert batch.journal.pending and batch.store().data["pending"]
        assert batch.train.call_count == 1 and batch.energy == 180
        return
    result = batch.run.start("execute", opt, batch.run.read())
    assert result["complete"] and result["run_energy_spent"] == 180 and result["training_rounds"] == 3
    assert [c.kwargs["target"] for c in batch.train.call_args_list] == [6, 4]
    assert batch.energy == 60 and batch.stock[BOOK] == 6 and not batch.journal.pending


def test_entrance_failure_reapproaches_once_then_continues_free_collection(batch, monkeypatch):
    batch.train.side_effect = auto.TargetRuntimeError("daily_control", "等待站稳", dict(
        daily_preparation=dict(group_id=20101, challenge_submitted=False, claimed=False),
        training_progress=dict(rounds=0, copies=0, energy_spent=0)))
    def pickup(*args, targets, **kwargs):
        assert targets == {PICKUP: 1}
        batch.stock[PICKUP] += 1
        return dict(returned_to_world=True, status="completed", reason="completed", gained=targets, spent={})
    monkeypatch.setattr(resources, "run_resource_task", pickup)
    opt = auto.Options(mistletoe=1, category="日常筹备", stage="实战锻炼")
    report = batch.run.start("execute", opt, batch.run.read())
    assert report["collected_mistletoe"] == 1 and batch.train.call_count == 2
    assert not report["complete"] and batch.energy == 240 and not batch.journal.pending


@pytest.mark.parametrize("partial", [True, False])
def test_free_gather_only_actual_additions_count_and_zero_never_clears_map(batch, monkeypatch, partial):
    batch.stock.update({PICKUP: 7, PICKUP + 1: 4})
    def pickup(config, source, *, targets, **kwargs):
        assert source == "collect_materials" and targets == {PICKUP: 2, PICKUP+1: 1}
        gains = {PICKUP:1} if partial else targets
        for k, n in gains.items():
            batch.stock[k] += n
        return dict(returned_to_world=True, status="partial" if partial else "completed",
                    reason="route_incomplete" if partial else "completed", gained=gains, spent={})
    dispatch = Mock(side_effect=pickup)
    monkeypatch.setattr(resources, "run_resource_task", dispatch)
    opt = auto.Options(reserve_energy=240, mistletoe=2, sand=1)
    report = batch.run.start("execute", opt, batch.run.read())
    assert report["complete"] is not partial and report["collected_mistletoe"] == (1 if partial else 2)
    assert report["collected_sand"] == int(not partial) and report["run_energy_spent"] == 0
    assert dispatch.call_count == 1 and not batch.train.called and not batch.journal.pending


def test_goal_gather_credited_even_when_consumed_in_breakthrough(batch, monkeypatch):
    batch.stock.update({PICKUP: 0, FLUID: 2})
    batch.world = 2
    batch.roles[1] = replace(batch.roles[1], level=3)
    def pickup(config, source, *, targets, **kwargs):
        assert source == "collect_materials" and targets == {PICKUP: 1}
        batch.stock[PICKUP] += 1
        return dict(returned_to_world=True, status="completed", reason="completed", gained=targets, spent={})
    dispatch = Mock(side_effect=pickup)
    monkeypatch.setattr(resources, "run_resource_task", dispatch)
    report = batch.run.start("execute", auto.Options(goals="1=4", mistletoe=1, reserve_energy=240), batch.run.read())
    assert dispatch.call_count == 1 and report["collected_mistletoe"] == 1
    assert batch.stock[PICKUP] == 0 and batch.roles[1].stage == 1


def test_pickup_progress_uses_initial_bag_and_counts_incidental_extra_only_once(batch, monkeypatch):
    def pickup(config, source, *, targets, on_resource, **kwargs):
        name = "金枝槲寄生"
        for stage in ("planning", "walking", "credited", "checked", "finished"):
            count = 2 if stage in ("credited", "checked", "finished") else 0
            row = dict(stage=stage, item=PICKUP, materials={name: dict(target=1, gained=count)})
            on_resource("materials", row, targets)
        batch.stock[PICKUP] += 2
        return dict(returned_to_world=True, status="completed", reason="completed", gained={PICKUP:2}, spent={})
    monkeypatch.setattr(resources, "run_resource_task", pickup)
    report = batch.run.start("execute", auto.Options(mistletoe=1, reserve_energy=240), batch.run.read())
    assert report["collected_mistletoe"] == 2 and "金枝槲寄生 2/1" in report["summary"]
    updates = [r for r in batch.progress if r["phase"] == "running"]
    assert len(updates) == 5 and "已入库" in updates[2]["message"] and "2/1" in updates[2]["summary"]
    assert all(r["collected_mistletoe"] == 0 for r in updates)  # only durable after the outer inventory check
    assert not batch.journal.pending and batch.stock[PICKUP] == 3


def test_one_shot_ignores_prior_daily_training_but_keeps_daily_accounting(batch):
    book = batch.journal
    for _ in range(7):
        book.begin("stock", "上一轮", {})
        book.confirm(dict(action="training", energy_spent=30))
        book.finish("已结")
    options = auto.Options(max_energy=180, target=6, category="日常筹备", stage="实战锻炼")
    report = batch.run.start("execute", options, batch.run.read(), persist=False, remaining_budget=(180,0))
    assert report["energy_spent"] == 390 and report["run_energy_spent"] == 180 and batch.energy == 60
    assert book.data["options"]["target"] == 0 and report["training_rounds"] == 3
