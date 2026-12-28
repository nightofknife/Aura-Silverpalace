"""Rank, material and receipt regressions, including the 50/50 skill tree."""
from collections import Counter
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plans.silver_city.src.services.growth import planner, resources, service, skills, skill_reader, skill_ui
from plans.silver_city.src.services.growth.supply_flow import AutoSupply, Limits
from plans.silver_city.src.services import synthesize_materials as synthesis, convert_materials as conversion

BASE, MID, HIGH, TOP, STORY = 11403001, 11403002, 11403003, 11403004, skills.STORY
CID = 1501


@pytest.fixture
def example():
    lines = []
    for node in range(1, 6):
        init, size = (0, 1) if node == 5 else (1, 9)
        lines.append(f"N,1501,{node},{15010+node},e794b2,{init},{size},1")
        for j in range(size):
            rank = j+1
            gate = 0 if not init else 2 + j//2
            book = BASE + min(3, j//2)
            amount = (3, 5, 3, 5, 3, 5, 3, 4, 6)[j]
            fee = (3750, 7500, 14000, 20000, 30000, 37500, 47500, 65000, 75000)[j]
            extra = ",11300001,1" if rank > 4 else ""
            lines.append(f"K,1501,{node},{rank},{gate},{fee},{book},{amount}"+extra)
    catalog = skill_reader.parse("|".join(lines), [CID])
    role = planner.Role(CID, "甲", 50, 0, 3, 50, 5, CID, (1, 1, 1, 1, 0), (0,)*5)
    cat = planner.Catalog(1, {11201001: 2000}, {}, {(5, lv): (2000, 10) for lv in range(1, 81)},
                          (20,30,40,50,60,70,80), (1,2,3,4,5,6), {(CID, n): {1: 20} for n in range(6)},
                          skills=catalog)
    stock = {1: 2676800, 11201001: 0, BASE: 4, MID: 0, HIGH: 0, TOP: 0, STORY: 107, 11300001: 17}
    state = planner.Snapshot("sample", 3, {CID: role}, stock)
    goals = [(CID, 50)]
    target = skills.resolve_targets({CID: "auto"}, goals, state, cat)
    return SimpleNamespace(cat=cat, state=state, role=role, goals=goals, target=target, lines=lines)


def test_actual_balanced_budget(example):
    e = example
    assert e.target == {CID: (5,5,5,5,1)}
    report, steps = planner.plan(e.goals, e.state, e.cat, e.target)
    assert report["required"]["items"] == {1: 184750, BASE: 35, MID: 32}
    assert [s.node for s in steps] == [5]
    assert report["next_missing"]["items"] == {BASE: 2}
    result = report["goals"][0]["skill_supply"]
    assert result["levels"] == (4,5,5,4,1)
    assert result["shortfall"] == 20 and result["convert"] == {BASE: 97} and result["craft"] == {MID: 22}
    assert result["order"] == [2,3,1,4]*3 + [2,3]


def test_extra_levels_are_not_purchased_ranks(example):
    e = example
    role = replace(e.role, skill_bonus=(1,2,0,0,0))
    skill = skills.describe(role, e.cat)[1]
    assert skill["level"] == 1 and skill["bonus"] == 2 and skill["next_cost"][BASE] == 3
    assert skills.next_skill(role, (1,2,1,1,0), e.cat)[0] == 2
    assert skills.next_skill(role, (1,2,1,1,0), e.cat)[2].skill_levels[1] == 2


def test_unlock_before_full_rounds_and_no_attribute_spend(example):
    e = example
    e.state.stock.update({BASE: 60, MID: 60})
    result, steps = planner.plan(e.goals, e.state, e.cat, e.target)
    assert result["reason"] == "complete" and len(steps) == 17
    assert [s.node for s in steps] == [5] + [2,3,1,4]*4
    assert all(s.kind == "skill" and s.skill_id == 15010+s.node for s in steps)
    assert steps[-1].after.skill_levels == (5,5,5,5,1)
    assert all(max(s.after.skill_levels[:4])-min(s.after.skill_levels[:4]) <= 1 for s in steps)


@pytest.mark.parametrize("text", ["1501=0", "1501=11", "1501=1/2/3/4/2", "1501=auto 1501=4", "a=5", "auto,", 1])
def test_bad_skill_target(text):
    with pytest.raises(ValueError):
        skills.parse_targets(text, [(CID, 50)])


def test_disabled_stage_and_insufficient_breakthrough_do_not_spend(example):
    e = example
    locked = replace(e.role, stage=1, cap=30, level=30, skill_levels=(1,1,1,1,1))
    s = replace(e.state, roles={CID:locked})
    target = {CID: (5,5,5,5,1)}
    result, steps = planner.plan([(CID,30)], s, e.cat, target)
    assert not steps and result["goals"][0]["reason"] == "skill_gate"
    assert result["next_missing"]["items"] == {}
    assert AutoSupply(Limits(240)).choose([(CID,30)], s, e.cat, skill_goals=target) is None


def test_parser_and_missing_or_duplicate_ranks(example):
    assert skills.parse_targets("1501=4/5/5/4/1", []) == {CID: (4,5,5,4,1)}
    assert skills.parse_targets("1501=5", []) == {CID: (5,5,5,5,1)}
    assert skills.parse_targets("auto", example.goals) == {CID: "auto"}
    for lines in (example.lines[:-1], example.lines + example.lines[-1:], example.lines[1:]):
        with pytest.raises(ValueError):
            skill_reader.parse("|".join(lines), [CID])


def test_all_six_book_families_and_reserving_lower_ranks():
    for n in range(6):
        base = 11401001+n*1000
        assert {resources.DUNGEONS[base+i] for i in range(4)} == {20301+n}
        assert conversion._costs({base: 3, 11740002: 1}) == {STORY: 3, 14300001: 1}
        assert [synthesis.recipe_id(base+i) for i in range(1,4)] == list(range(22+3*n, 25+3*n))
        recipes = {k:synthesis.Recipe(synthesis.recipe_id(k),k,3,0) for k in range(base+1,base+4)}
        stock = Counter({base:27})
        steps, costs = synthesis.plan({base+3:1},stock,recipes)
        assert costs == {base: 27, base+1: 9, base+2: 3}
        synthesis.forecast(stock, steps, costs, costs)
        options = resources.supply_options({"items": {base:2,base+1:2}, "xp":0}, {STORY:1})
        assert options["convert_materials"]["targets"] == {base: 1}
        assert options["synthesize_materials"]["targets"] == {base+1: 2}
        assert "hunt_materials" not in options and "shop_exchange" not in options

def test_service_balances_without_spending_when_disallowed(example, tmp_path, monkeypatch):
    e = example
    e.state.stock.update({BASE: 50, MID: 40})
    ui = Mock()
    ui.menu.origin = "expanded"
    ui.menu.location.return_value = "world"
    reader = SimpleNamespace(catalog=e.cat, snapshot=lambda: e.state, uid="98", request=Mock(return_value="world"))
    def commit(before, step, op):
        assert op == "confirm" and before == e.state
        stock = Counter(e.state.stock)
        stock.subtract(step.spend)
        e.state = replace(e.state, roles={CID: step.after}, stock=dict(stock))
    ui.action.side_effect = commit
    monkeypatch.setattr(skill_ui, "SkillUI", lambda r: ui)
    result = service.run(reader, "execute", [], skills="1501=auto", directory=tmp_path)
    assert result["reason"] == "complete"
    assert [s["node"] for s in result["completed"]] == [5]+[2,3,1,4]*4
    assert service.run(reader, "execute", [], directory=tmp_path)["completed"] == []
    assert reader.snapshot().roles[CID].skill_levels == (5,5,5,5,1)
    assert ui.action.call_count == 17
    ui.leave.assert_called_once_with(to_world=True)


def test_replay_fifty_with_two_training_rewards_then_conversion_and_craft(example, tmp_path, monkeypatch):
    """Simulate the observed inventory deltas through the complete service, including a second invocation."""
    e = example
    reader = SimpleNamespace(catalog=e.cat, snapshot=lambda: e.state)
    ui = Mock()
    ui.menu.origin = None
    ui.menu.location.return_value = "world"
    calls = []

    def change(gained, spent):
        stock = Counter(e.state.stock)
        stock.update(gained)
        stock.subtract(spent)
        assert min(stock.values()) >= 0
        e.state = replace(e.state, stock=dict(stock))

    def commit(before, step, op):
        assert op == "confirm" and before == e.state
        change({}, step.spend)
        e.state = replace(e.state, roles={CID: step.after})

    def dispatch(cfg, source, **params):
        assert params["reader"] is reader and not params["preview"]
        calls.append(source)
        spent = params["budget"]
        if source == "farm_dungeon_materials":
            assert params["targets"] == {BASE: [20, 7][len(calls)-1]}
            assert spent == {resources.ENERGY: 30}
            gained = {1: 3000, BASE: 4, MID: 3, HIGH: 2}
            change(gained, {})
            return dict(gained=gained, spent=spent, status="partial", reason="budget", returned_to_world=True)
        gained = params["targets"]
        if source == "convert_materials":
            assert gained == {BASE: 101} and spent == {STORY: 101}
        else:
            assert source == "synthesize_materials" and gained == {MID: 26} and spent == {BASE: 78}
        change(gained, spent)
        return dict(gained=gained, spent=spent, status="completed", reason="completed", returned_to_world=True)

    ui.action.side_effect = commit
    monkeypatch.setattr(skill_ui, "SkillUI", lambda r: ui)
    monkeypatch.setattr(service, "_world", Mock())
    monkeypatch.setattr(resources, "_world", Mock())
    monkeypatch.setattr(resources, "run_resource_task", dispatch)
    options = dict(directory=tmp_path, auto_supply=True, max_energy=240)
    result = service.run(reader, "execute", e.goals, skills="auto", **options)
    assert result["reason"] == "complete" and result["next_supply"] is None
    assert [s["node"] for s in result["completed"]] == [5] + [2, 3, 1, 4]*4
    assert result["energy_spent"] == 60 and result["coins_spent"] == result["stamina_spent"] == 0
    assert [e.state.stock[k] for k in (1, BASE, MID, HIGH, STORY)] == [2498050, 0, 0, 4, 6]
    again = service.run(reader, "execute", [], **options)
    assert again["completed"] == again["supplies"] == [] and not again["energy_spent"]
    assert calls == ["farm_dungeon_materials"]*2 + ["convert_materials", "synthesize_materials"]
    assert ui.action.call_count == 17


def test_no_skill_target_keeps_legacy_character_plan(example, tmp_path):
    e = example
    reader = SimpleNamespace(catalog=e.cat, snapshot=lambda: e.state, uid="98", request=Mock(return_value="world"))
    result = service.run(reader, "execute", e.goals, directory=tmp_path, auto_supply=True, max_energy=240)
    assert result["completed"] == result["supplies"] == []
    assert result["energy_spent"] == result["coins_spent"] == 0


def test_story_then_craft_with_minimal_conversion(example):
    e = example
    role = replace(e.role, skill_levels=(1,1,1,1,1))
    state = replace(e.state, roles={CID: role})
    state.stock[BASE] = 1
    flow = AutoSupply(Limits())
    req = flow.choose(e.goals, state, e.cat, skill_goals=e.target)
    assert req["params"] == {"targets": {BASE:97}, "budget": {STORY:97}}
    flow = AutoSupply(Limits(max_energy=240))
    req = flow.choose(e.goals, state, e.cat, skill_goals=e.target)
    assert req["source"] == "farm_dungeon_materials" and req["params"]["budget"] == {770003:30}
    assert req["params"]["targets"] == {BASE:20}
    state.stock[MID] = 7
    req = flow.choose(e.goals, state, e.cat, skill_goals=e.target)
    assert req["source"] == "convert_materials" and req["params"]["targets"] == {BASE:106}


@pytest.mark.parametrize("item,continue_farming", [(MID, True), (HIGH, False)])
def test_training_progress_uses_relevant_tiers_only(example, tmp_path, monkeypatch, item, continue_farming):
    e = example
    e.state = replace(e.state, roles={CID: replace(e.role, skill_levels=(3,3,3,3,1))})
    e.state.stock.update({STORY: 0, BASE: 0})
    reader = SimpleNamespace(snapshot=lambda: e.state, catalog=e.cat)
    flow = AutoSupply(Limits(max_energy=120))
    req = flow.choose(e.goals, e.state, e.cat, skill_goals=e.target)
    def train(*args, **opts):
        e.state = replace(e.state, stock={**e.state.stock, item: 1})
        return dict(gained={item: 1}, spent={resources.ENERGY: 30}, status="partial",
                    reason="no_progress", returned_to_world=True)
    monkeypatch.setattr(resources, "_world", Mock())
    monkeypatch.setattr(resources, "run_resource_task", train)
    flow.execute(None, reader, e.state, req, service.Store(tmp_path, "sample"))
    after = flow.choose(e.goals, e.state, e.cat, skill_goals=e.target)
    assert bool(after) is continue_farming
    if after:
        assert after["params"]["targets"] == {BASE: 93}


def test_rank_preview_never_dispatches_payment(example):
    e = example
    _, queue = planner.plan(e.goals, e.state, e.cat, e.target)
    step = queue[0]
    for op in ("preview", "choose", "finish"):
        script = skill_ui.node_script(e.state, step, op)
        assert "return click(button.Btn_ClickArea)" not in script
    confirm = skill_ui.node_script(e.state, step, "confirm")
    assert confirm.endswith("return click(button.Btn_ClickArea)")
    for guard in ("spec.SkillID~=sid", "skill.ExtraLevel~=bonus", "before[id]<n", "cost[m.id]~=m.cost_count",
                  "skill.Level~=level", "selected._current_node_id~=node", "Btn_LimitedText:IsVisible()"):
        assert guard in confirm


@pytest.mark.parametrize("preview,budget,energy,reserve,expect_visit", [
    (True, 240, 240, 0, False), (False, 0, 240, 0, False),
    (False, 240, 50, 30, False), (False, 30, 60, 30, True),
])
def test_discover_before_training_rechecks_access(monkeypatch, preview, budget, energy, reserve, expect_visit):
    from contextlib import nullcontext
    from plans.silver_city.src.services.growth import entrance
    from plans.silver_city.src.services import daily_preparation
    stock = {BASE: 0}
    reader = SimpleNamespace(snapshot=lambda: planner.Snapshot("a", 3, {}, stock.copy()),
                             catalog=SimpleNamespace(books={}))
    monkeypatch.setattr(resources, "_world", Mock())
    monkeypatch.setattr(resources, "_navigation_files", lambda gather: [])
    monkeypatch.setattr(resources, "_session", lambda *_: nullcontext(object()))
    unlocked = set()
    def availability(reader, groups):
        assert groups == [20303]
        return energy, {20303: "ready" if 20303 in unlocked else "locked"}
    def visit(run, group):
        unlocked.add(group)
    def train(session, **opts):
        assert 20303 in unlocked and opts["target"] == 1
        assert opts["stage"] == "凶手的执意"
        stock[BASE] += 4
        return dict(reason="completed",copies=1,energy_spent=30,
                    last=dict(group_id=20303,claimed=True,difficulty=3,rewards=[dict(item_id=BASE,count=4)]))
    monkeypatch.setattr(resources, "_availability", availability)
    monkeypatch.setattr(entrance, "visit", visit)
    monkeypatch.setattr(daily_preparation, "run_training", train)
    result = resources.Supply(None, reader, "farm_dungeon_materials", {BASE: 3}, 0, preview).train(
        budget, reserve, "highest_unlocked", discover=True)
    assert bool(unlocked) == expect_visit
    assert result["spent"] == ({770003: 30} if expect_visit else {})


def test_world_wait_has_no_side_effects(monkeypatch):
    reader = SimpleNamespace(uid="10",request=Mock(side_effect=["wait","wait","world"]))
    monkeypatch.setattr(resources, "sleep", lambda s: None)
    resources._world(reader)
    assert reader.request.call_count == 3 and all(not c.kwargs for c in reader.request.call_args_list)
    reader.request = Mock(return_value="combat")
    with pytest.raises(ValueError):
        resources._world(reader)
    assert reader.request.call_count == 1
