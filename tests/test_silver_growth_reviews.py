"""Exercise the real weekly runner and the growth callbacks offline."""
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plans.silver_city.src.services.growth import planner, resources, reviews, service
from plans.silver_city.src.services.growth.supply_flow import AutoSupply, Limits
from plans.silver_city.src.services import dungeon_query, menu_cursor
from test_silver_daily_preparation import _SCENE
from test_silver_dungeon_navigation import lua_fixture
from test_silver_growth_skills import CID, BASE, HIGH, STORY, example
from test_silver_weekly_review import game

ITEM = reviews.ITEM


@pytest.mark.parametrize("budget,limit,energy,reserve,expect,reason", [
    (0, 1, 180, 0, 0, "budget"), (59, 1, 180, 0, 0, "budget"),
    (60, 1, 180, 120, 1, "review_limit"), (180, 0, 180, 0, 0, "review_limit"),
    (180, 2, 179, 120, 0, "energy"), (180, 2, 180, 120, 1, "energy"),
    (180, 2, 180, 0, 2, "review_limit"), (180, 3, 180, 0, 3, "completed"),
])
def test_weekly_runner_with_actual_host_contract(game, monkeypatch, budget, limit, energy, reserve, expect, reason):
    game.balance = energy
    reader = SimpleNamespace(target=game.session.target, catalog=SimpleNamespace(books={}),
                             snapshot=lambda: planner.Snapshot("a", 4, {}, {ITEM: 3-game.remaining}))
    monkeypatch.setattr(resources, "_world", Mock())
    monkeypatch.setattr(resources, "_session", lambda *_: nullcontext(game.session))
    monkeypatch.setattr(reviews, "availability", lambda r: (game.balance, "ready"))
    def leave(r, owner):
        assert r is reader and owner == 44665 and game.phase == "levels"
    monkeypatch.setattr(reviews, "return_to_world", leave)
    report = resources.run_growth_resources(SimpleNamespace(provider="bridge"), "farm_case_review", {ITEM: 3},
                                            preview=False, reader=reader, budget={resources.ENERGY: budget},
                                            reserve_energy=reserve, max_reviews=limit)
    assert report["reason"] == reason
    assert report["spent"].get(resources.ENERGY, 0) == 60*expect
    assert report["gained"].get(ITEM, 0) == game.actions.count("offer") == expect
    assert len(report["details"]["rounds"]) == expect
    assert game.balance == energy - 60*expect


def test_reserve_rechecked_after_combat(game):
    from plans.aura_base.src.platform.contracts import TargetRuntimeError
    def before_reward(event):
        if event["phase"] == "reward":
            game.balance = 179
    with pytest.raises(TargetRuntimeError, match="精力不足"):
        game.run(target=1, reserve_energy=120, progress=before_reward)
    assert "offer" not in game.actions


@pytest.mark.parametrize("limit", [-1, 4, True, 1.5])
def test_reject_bad_weekly_limit(limit):
    with pytest.raises(ValueError):
        Limits(max_reviews=limit)


def test_only_the_supported_guide_row_can_dispatch():
    options = resources.supply_options(dict(items={ITEM: 1, 11300000: 1, 11300002: 8}, xp=0), {})
    assert options == {"farm_case_review": {"targets": {ITEM: 1}, "preview": True}}
    with pytest.raises(ValueError):
        resources.run_growth_resources(SimpleNamespace(provider="bridge"), "farm_case_review", {11300002: 1})


def test_combined_accounting_and_rare_material_limit(example, tmp_path, monkeypatch):
    e = example
    role = replace(e.role, stage=4, cap=60, level=60, skill_levels=(5,5,5,5,1))
    e.state = replace(e.state, world=4, roles={CID: role})
    e.state.stock.update({ITEM: 0, BASE: 0, HIGH: 0, STORY: 0})
    goals = [(CID,60)]
    targets = {CID: (5,6,5,5,1)}
    reader = SimpleNamespace(snapshot=lambda: e.state, catalog=e.cat)
    store = service.Store(tmp_path, e.state.account)
    def decide(flow):
        return flow.choose(goals, e.state, e.cat, skill_goals=targets)
    assert decide(AutoSupply(Limits(max_energy=240))) is None
    assert decide(AutoSupply(Limits(max_energy=59, max_reviews=1))) is None
    flow = AutoSupply(Limits(max_energy=90, max_reviews=1))
    request = decide(flow)
    assert request["source"] == "farm_case_review" and request["params"]["max_reviews"] == 1
    def dispatch(config, source, **params):
        review = source == "farm_case_review"
        assert params["budget"] == {resources.ENERGY: 60 if review else 30}
        gained = {ITEM: 1} if review else {BASE: 1}
        stock = dict(e.state.stock)
        for k, n in gained.items():
            stock[k] += n
        e.state = replace(e.state, stock=stock)
        rounds = [dict(group_id=20201, weekly_before=3, weekly_after=2, gained=1)] if review else []
        return dict(returned_to_world=True, status="completed" if review else "partial",
                    reason="completed" if review else "budget", gained=gained, spent=params["budget"],
                    details=dict(rounds=rounds))
    monkeypatch.setattr(resources, "run_resource_task", dispatch)
    monkeypatch.setattr(resources, "_world", Mock())
    flow.execute(None, reader, e.state, request, store)
    assert flow.energy == 60 and flow.reviews == 1
    request = decide(flow)
    assert request["source"] == "farm_dungeon_materials"
    flow.execute(None, reader, e.state, request, store)
    assert flow.energy == 90 and flow.reviews == 1 and decide(flow) is None
    assert store.data["pending"] is None


def test_weekly_ui_verifies_owner_and_uses_only_known_close(monkeypatch):
    scene = (_SCENE.replace("20101", "20201").replace("实战锻炼", "告别与焚毁")
             .replace("GetDungeonTabIDByGroupID=function()return 3", "GetDungeonTabIDByGroupID=function()return 7"))
    lua, run = lua_fixture(scene + """
_SP.NetWork={GetPlayerUID=function()return 10 end}
_SP.DataManager={DataTableMap={C_CharacterMaterialGuideTable={[34]={IsDungeonGroupID=true,
 EntryID=20201, ItemList={11300001}}}}}
levels()
local g=node('close',panel)
g.Btn_ClickArea=btn
panel.UMG_Common_Top.WBP_Common_Btn_CloseGroup=g
btn.OnClicked={Broadcast=function() clicks=clicks+1 world() end}
""")
    def request(script, *, write=False, **opts):
        value = run(dungeon_query._line(menu_cursor.protected(script) if write else script))
        assert write or "Broadcast" not in script
        if value.startswith("X/"):
            raise ValueError(value)
        return value
    reader = SimpleNamespace(uid="10", request=request)
    monkeypatch.setattr(reviews, "sleep", lambda _: None)
    monkeypatch.setattr(resources, "_world", Mock())
    assert reviews.availability(reader) == (240, "ready")
    with pytest.raises(ValueError, match="changed"):
        reviews.return_to_world(reader, 16)
    assert lua.eval("clicks") == 0
    reviews.return_to_world(reader, 17)
    assert lua.eval("clicks") == 1
