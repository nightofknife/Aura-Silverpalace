"""Offline planner, saved goals, and interrupted dispatch. Never opens a live bridge."""
from collections import Counter
from dataclasses import replace
from itertools import product
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plans.silver_city.src.services.growth import service
from plans.silver_city.src.services.growth.planner import Catalog, Role, Snapshot, pack, plan
from plans.silver_city.src.services.growth.reader import parse_catalog, parse_snapshot
from plans.silver_city.src.services.growth.ui import script


@pytest.fixture
def sample():
    # Small stages for exhaustive boundary checks, identical costs for two characters.
    cat = Catalog(1, {10: 2, 11: 5, 12: 10}, {}, {(4, lv): (3, 10) for lv in range(1, 7)},
                  (3, 5, 6), (1, 2), {(1, 0): {1: 20, 13: 2}, (1, 1): {1: 30, 14: 2}})
    first = Role(41, "甲", 1, 1, 0, 3, 4, 1)
    second = replace(first, id=42, name="乙")
    state = Snapshot("test", 1, {41: first, 42: second}, {1: 100, 10: 5, 11: 1, 12: 0, 13: 2, 14: 2})
    return state, cat


def test_packing_exhaustive():
    books = {1: 2, 2: 5, 3: 10}
    for counts in product(range(4), repeat=3):
        stock = dict(zip(books, counts))
        values = {sum(x * y for x, y in zip(combo, books.values()))
                  for combo in product(*(range(n + 1) for n in counts))}
        for target in range(1, 30):
            best = min((v for v in values if target <= v <= target + 5), default=None)
            result = pack(books, stock, target, target + 5)
            if best is None:
                assert result is None
            else:
                assert result[0] == best == sum(books[k]*n for k, n in result[1].items())
                assert all(stock[k] >= n > 0 for k, n in result[1].items())


def test_priority_full_costs_and_world_gate(sample):
    state, cat = sample
    result, steps = plan([(42, 6), (41, 3)], state, cat)
    assert result["required"] == dict(xp=19, items={1: 120, 13: 2, 14: 2})
    assert result["missing"] == dict(xp=4, items={1: 20})
    assert [s.kind for s in steps] == ["upgrade", "breakthrough", "upgrade", "upgrade"]
    assert steps[0].spend == {1: 20, 11: 1}
    assert steps[0].before.id == 42
    a, b = result["goals"]
    assert (a["reachable"], a["reason"], a["required_world"]) == (5, "world_level", 2)
    assert b["standalone_max"] == 5 and b["reachable"] == 2
    assert result["next_missing"] == dict(items={}, xp=1)
    assert state.stock[11] == 1 and state.roles[42].level == 1


def test_cap_no_extra_breakthrough_and_partial(sample):
    state, cat = sample
    result, steps = plan([(41, 3)], state, cat)
    assert len(steps) == 1 and result["reason"] == "complete"
    assert result["required"] == dict(xp=5, items={1: 20})
    low = replace(state, stock={**state.stock, 1: 10})
    result, steps = plan([(41, 5)], low, cat)
    assert steps[0].after.level == 2 and steps[0].after.xp == 0
    assert result["goals"][0]["reason"] == "currency"
    assert result["missing"]["items"] == {1: 50}
    assert result["next_missing"]["items"] == {1: 10}


def test_size_and_overflow(sample):
    state, cat = sample
    state = replace(state, stock={**state.stock, 10: 0, 11: 0, 12: 1})
    report, pending = plan([(41, 2)], state, cat)
    assert not pending and report["goals"][0]["reason"] == "book_size"
    report, pending = plan([(41, 4)], state, cat)
    assert pending[0].after.xp == 0 and report["missing"]["xp"] == 3


def test_shared_breakthrough_cost(sample):
    state, cat = sample
    state = replace(state, stock={**state.stock, 10: 100, 1: 1000})
    report, _ = plan([(42, 4), (41, 4)], state, cat)
    assert report["goals"][0]["reachable"] == 4
    assert report["goals"][1]["reachable"] == 3
    assert report["next_missing"]["items"] == {13: 2}


@pytest.mark.parametrize("goals", [[(41, 3), (41, 4)], [(42, 0)], [(99, 5)], [(41, True)], [(41, 7)]])
def test_reject_invalid(sample, goals):
    with pytest.raises(ValueError):
        plan(goals, *sample)


def test_parser_and_bridge_validation():
    assert service.parse_goals("1502=20，1501=40") == [(1502, 20), (1501, 40)]
    with pytest.raises(ValueError):
        service.parse_goals("1=2; print(1)")
    levels = ["C,1", *(f"E,{k},{k*1000}" for k in range(2, 6)),
              *(f"G,{i},{20+i*10},{i+1}" for i in range(7)),
              *(f"L,{r},{i},1000,240" for i in range(1, 81) for r in (4, 5))]
    recipes = [f"1502,{i},6000,6,3" for i in range(6)]
    cat = parse_catalog("|".join(levels), "|".join(recipes))
    data = ["A,101,3,1", "R,1502,e794b2,1,0,0,20,5,1502,1000", *(f"I,{k},0,41" for k in range(1, 7))]
    uid, state = parse_snapshot("|".join(data), cat)
    assert uid == "101" and state.roles[1502].name == "甲" and len(state.stock) == 6
    for raw in [data[:-1], data+data[1:2], data+[data[2]], ["A,101,3,2"] + data[1:]]:
        with pytest.raises(ValueError):
            parse_snapshot("|".join(raw), cat)


def test_store_scope_and_preview(sample, tmp_path, monkeypatch):
    state, cat = sample
    reader = SimpleNamespace(snapshot=lambda: state, catalog=cat, uid="98", request=Mock(return_value="world"))
    ui = Mock()
    monkeypatch.setattr(service, "CharacterUI", lambda r: ui)
    service.run(reader, "save", [(42, 3), (41, 2)], directory=tmp_path)
    result = service.run(reader, "preview", [], directory=tmp_path)
    assert result["previewed"]["before"]["id"] == 42
    ui.enter.assert_called_once()
    ui.leave.assert_called_once_with(to_world=True)
    assert result["returned_to_world"]
    ui.back.assert_called_once()
    ui.action.assert_not_called()
    reader.snapshot = lambda: replace(state, account="another")
    with pytest.raises(ValueError, match="请先设置"):
        service.run(reader, "plan", [], directory=tmp_path)


@pytest.mark.parametrize("goals,n", [([(41, 5)], 3), ([(41, 6), (42, 5)], 8)])
def test_resume_and_replan(sample, tmp_path, monkeypatch, goals, n):
    state, cat = sample
    state = replace(state, world=2, stock={**state.stock, 1: 1000, 10: 50, 13: 4})
    reader = SimpleNamespace(catalog=cat, uid="98", request=Mock(return_value="world"))
    def commit(before, step, op):
        nonlocal state
        assert op == "confirm" and state == before
        stock = Counter(state.stock)
        stock.subtract(step.spend)
        state = replace(state, roles={**state.roles, step.after.id: step.after}, stock=dict(stock))
    reader.snapshot = lambda: state
    ui = Mock(action=commit)
    monkeypatch.setattr(service, "CharacterUI", lambda r: ui)
    result = service.run(reader, "execute", goals, directory=tmp_path)
    assert len(result["completed"]) == n and ui.finish.call_count == n
    assert all(state.roles[k].level == target for k, target in goals)
    result = service.run(reader, "execute", [], directory=tmp_path)
    assert result["completed"] == [] and ui.finish.call_count == n and result["returned_to_world"]
    ui.enter.assert_called_once()
    ui.leave.assert_called_once()


def test_unknown_receipt_blocks_resend(sample, tmp_path, monkeypatch):
    state, cat = sample
    reader = SimpleNamespace(snapshot=lambda: state, catalog=cat)
    ui = Mock()
    ui.action.side_effect = TimeoutError
    monkeypatch.setattr(service, "CharacterUI", lambda r: ui)
    with pytest.raises(TimeoutError):
        service.run(reader, "execute", [(41, 3)], directory=tmp_path)
    with pytest.raises(ValueError, match="未确认"):
        service.run(reader, "execute", [], directory=tmp_path)
    assert ui.action.call_count == 1
    ui.leave.assert_not_called()
    assert not service.run(reader, "reconcile", [], directory=tmp_path)["verified"]


def test_preflight_changed_and_invalid_command(sample, tmp_path):
    state, cat = sample
    reader = SimpleNamespace(snapshot=lambda: replace(state, world=2), catalog=cat)
    ui = Mock()
    step = plan([(41, 3)], state, cat)[1][0]
    with pytest.raises(ValueError, match="变化"):
        service.execute_one(reader, ui, service.Store(tmp_path, state.account), state, step)
    ui.action.assert_not_called()
    with pytest.raises(ValueError):
        script(reader, state, step, "custom")


@pytest.mark.parametrize("corrupt,expected", [
    ("", "sent"),
    ("money='消耗 <img id=\"T_Item_0004\"/> 241'", "X/preview_cost"),
    ("item.count=2", "X/book"),
    ("level=3", "X/preview_level"),
    ("row.exp=1", "X/role_changed"),
    ("stock[10]=8", "X/inventory_changed"),
    ("btn.disabled=true", "X/button"),
    ("popup()", "X/blocked/Dialog_C"),
    ("uid=99", "X/account"),
])
def test_lua_confirms_only_verified_preview(sample, corrupt, expected):
    from test_silver_umg import _LUA
    from plans.silver_city.src.services.growth.ui import CharacterUI
    from plans.silver_city.src.services.dungeon_query import _line

    lua = pytest.importorskip("lupa.lua54").LuaRuntime()
    lua.execute(_LUA + """
panel.kind='UMG_CharacterShow_Main_C'
panel.Slot_Identity=group
dialog=node('upgrade',layer,'UMG_CharacterIdentity_UpgradeUI_C')
uid=98
row={character_id=41,level=1,exp=0,break_level=0,inst_id=55}
stock={[1]=1000,[10]=7,[11]=0,[12]=0,[13]=0}
local bag={IsTempTeam=function()return false end,IsClientCharacterTeam=function()return false end,
 GetCharacterDataMap=function()return {[55]=row} end,GetCharacterCurrentMaxLevel=function()return 3 end,
 GetItemCount=function(_,k)return stock[k] end,GetCharacterMaxExp=function()return 1000 end}
local function ctrl(w)
 w.obj={WidgetBP=w,bIsShow=true,bOnControllerFadeInAnimationEndCalled=true}
 return w.obj
end
ctrl(panel) ctrl(dialog)
local widget=node('enhance',dialog,'UMG_CharacterIdentity_Enhance_C')
local o=ctrl(widget)
local vm={GetWidgetLuaObjectByUserWidget=function(_,w)return w.obj end,ControllerMap={o}}
_SP.ModuleManager={CurrentModule={SubModules={PlayerDetailDataModule=bag,
 CharacterTraining={ViewModel=vm,GetCurrentCharacterData=function()return row end},
 CharacterIdentity={ViewModel=vm,GetIsPreviewMaxLevel=function()return false end}}}}
_SP.NetWork={GetPlayerUID=function()return uid end}
_SP.DataManager={ConstDataTableMap={P_CharacterConstConfig={CurrencyID=1}}}
o.curInstID=55
o.GetCurrentCharacterInstID=function()return 55 end
o.CostList={GetListItems=function()return 4 end}
item={item_id=10,exp=2000,count=1}
o.materialItemList={item,{item_id=11,exp=5000,count=0},{item_id=12,exp=10000,count=0},
 {item_id=13,exp=20000,count=0}}
level=2
money='消耗 <img id="T_Item_0004"/> 240'
widget.CharShow_ConsumeProp=node('prop',widget)
widget.CharShow_ConsumeProp.CharShow_MaterialCost={Text_MaterialConsumption={GetText=function()return money end}}
widget.Btn_LevelUp=wrap
wrap.Btn_ClickArea=btn
wrap.Text_Info={GetText=function()return '提升阅历' end}
widget.CharShow_RadialBar={Text_CurrentLevel={GetText=function()return '1' end},
 Text_Exp={GetText=function()return '0/1000' end},Text_NextLevel=node('next'),
 Text_ExpGained={GetText=function()return '+2,000' end}}
widget.CharShow_RadialBar.Text_NextLevel.GetText=function()return tostring(level) end
""")
    state, cat = sample
    state = replace(state, roles={41: replace(state.roles[41], xp=0)},
                    stock={1: 1000, 10: 7, 11: 0, 12: 0, 13: 0})
    cat = replace(cat, books={10: 2000, 11: 5000, 12: 10000, 13: 20000},
                  levels={(4, lv): (1000 if lv == 1 else 1400, 240) for lv in range(1, 7)})
    reader = SimpleNamespace(catalog=cat, uid="98")
    step = plan([(41, 2)], state, cat)[1][0]
    page = CharacterUI(reader).page
    def query(op):
        return lua.execute(_line(page + script(reader, state, step, op)).decode().split(" ", 2)[2])
    assert query("preview") == "ready" and lua.globals().clicks == 0
    lua.execute(corrupt)
    assert query("confirm") == expected
    assert lua.globals().clicks == int(expected == "sent")
