"""Offline simulation of the material synthesis task. Never opens a game bridge."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plans.silver_city.src.actions.synthesize_materials_actions import _mapping
from plans.silver_city.src.services import synthesize_materials as service
from plans.silver_city.src.services.synthesize_materials_query import ComposeUI, IDS


BASE, LOW, MID, HIGH = 14020001, 14030001, 14040001, 14050001
RECIPES = {item: service.Recipe(40 + i, item, 3, 0) for i, item in enumerate((LOW, MID, HIGH))}


@pytest.mark.parametrize("targets", [
    None, {}, [], {BASE: 2}, {True: 1}, {LOW: False}, {LOW: "1"}, {LOW: 1.0}, {LOW: 0},
    {LOW: -1}, {LOW: 100000}, {str(LOW): 1, LOW: 3}, {float(MID): 1}, {"014030001": 1},
    {"14030001;": 1}, {14030006: 3},
])
def test_invalid_targets(targets):
    with pytest.raises(ValueError):
        service.run_synthesize_materials(None, targets)


def test_validation_and_json():
    assert service._validate(_mapping('{"14030001":1}')) == {LOW: 1}
    assert service._validate({str(BASE): 0}, budget=True) == {BASE: 0}
    with pytest.raises(ValueError):
        _mapping('{"14030001":1,"14030001":2}')
    for budget in ([], {BASE: False}, {BASE: -1}, {BASE: 1.2}, {" ": 2}, {55: 2}):
        with pytest.raises(ValueError):
            service.run_synthesize_materials(None, {LOW: 1}, budget=budget)
    with pytest.raises(ValueError):
        service.run_synthesize_materials(None, {LOW: 1}, preview=1)
    assert service.run_synthesize_materials(SimpleNamespace(provider="windows"), {LOW: 1})["status"] == "blocked"


@pytest.fixture
def game(tmp_path):
    ui = Mock()
    ui.reader.uid = "42"
    stock = dict.fromkeys(IDS, 0)
    stock.update({BASE: 60, LOW: 5, MID: 1, HIGH: 9})
    ui.inventory.side_effect = stock.copy
    ui.recipes.return_value = RECIPES

    def confirm(recipe, count, before):
        assert before == stock
        assert len(list(tmp_path.glob("*.json"))) == 1
        stock[recipe.source] -= count * 3
        stock[recipe.product] += count

    def run(targets, *, budget=None, preview=False):
        return service._run(ui, targets, preview, budget, directory=tmp_path)

    ui.confirm.side_effect = confirm
    return SimpleNamespace(run=run, ui=ui, stock=stock)


def test_multiple_tiers_and_net_target(game):
    result = game.run({LOW: 2, HIGH: 1}, budget={BASE: 24, LOW: 6, MID: 3})
    assert result["status"] == "completed" and result["returned_to_world"]
    assert result["remaining"] == {}
    assert result["gained"] == {LOW: 2, HIGH: 1}
    assert result["spent"] == result["preview_cost"] == {BASE: 24, LOW: 6, MID: 3}
    assert [(x["product"], x["count"]) for x in result["steps"]] == [(LOW, 8), (MID, 2), (HIGH, 1)]
    assert game.ui.confirm.call_count == 3


def test_use_existing_stock_and_preview_only(game):
    result = game.run({HIGH: 1}, preview=True)
    assert result["status"] == "preview" and result["returned_to_world"]
    assert not result["spent"] and not result["gained"] and result["remaining"] == {HIGH: 1}
    assert result["preview_cost"] == {BASE: 3, LOW: 6, MID: 3}
    game.ui.confirm.assert_not_called()
    game.ui.prepare.assert_called_once()


@pytest.mark.parametrize("budget", [{}, {BASE: 3}, {BASE: 2, LOW: 6, MID: 3}, {BASE: 3, LOW: 5, MID: 3}])
def test_budget_includes_intermediates(game, budget):
    result = game.run({HIGH: 1}, budget=budget)
    assert result["status"] == "blocked" and "预算" in result["reason"]
    assert result["returned_to_world"] and result["preview_cost"][BASE] == 3
    game.ui.confirm.assert_not_called()


def test_low_inventory_and_overflow(game):
    game.stock[BASE] = 2
    assert "库存不足" in game.run({HIGH: 1})["reason"]
    game.stock[BASE] = 100
    game.stock[LOW] = 99999
    assert "持有上限" in game.run({LOW: 1})["reason"]
    game.ui.confirm.assert_not_called()


def test_snapshot_must_match_before_confirm(game):
    game.ui.prepare.side_effect = lambda *_: game.stock.update({BASE: 0})
    assert game.run({LOW: 1})["status"] == "blocked"
    game.ui.confirm.assert_not_called()


def test_receipt_mismatch_blocks_reentry(game, monkeypatch):
    game.ui.confirm.side_effect = lambda *_: game.stock.update({LOW: 6})
    monkeypatch.setattr(service, "monotonic", iter([0, 20]).__next__)
    failed = game.run({LOW: 1})
    assert "待核对" in failed["reason"] and not failed["returned_to_world"]
    assert not failed["gained"] and not failed["spent"]
    assert "重复" in game.run({LOW: 1})["reason"]
    game.ui.confirm.assert_called_once()


def test_partial_after_one_verified_step(game):
    game.ui.prepare.side_effect = [None, RuntimeError("unexpected dialog")]
    result = game.run({HIGH: 1})
    assert result["status"] == "partial" and result["remaining"] == {HIGH: 1}
    assert result["gained"] == {LOW: 1} and result["spent"] == {BASE: 3}
    game.ui.confirm.assert_called_once()


def test_inventory_account_and_catalog_validation():
    reader = Mock(uid="")
    ui = ComposeUI(reader)
    rows = "".join(f"|{k},1" for k in IDS)
    reader.request.side_effect = ["42" + rows, "43" + rows, "42" + rows + "|1,1", "40,14030001,2,0"]
    assert ui.inventory() == dict.fromkeys(IDS, 1)
    with pytest.raises(ValueError):
        ui.inventory()
    with pytest.raises(ValueError):
        ui.inventory()
    with pytest.raises(ValueError):
        ui.recipes()


def test_never_retry_confirm_even_on_wait():
    reader = Mock(uid="42")
    reader.request.return_value = "wait"
    ui = ComposeUI(reader)
    with pytest.raises(ValueError):
        ui.confirm(RECIPES[LOW], 1, dict.fromkeys(IDS, 9))
    reader.request.assert_called_once()
    assert reader.request.call_args.kwargs["write"] is True


def test_receipt_verified_but_unknown_popup_stops_execution(game):
    game.ui.finish.side_effect = ValueError("弹窗无法确认")
    result = game.run({HIGH: 1})
    assert result["status"] == "partial" and not result["returned_to_world"]
    assert result["gained"] == {LOW: 1}
    assert "重复" in game.run({HIGH: 1})["reason"]
    game.ui.confirm.assert_called_once()


def test_distinct_material_families():
    stock = dict.fromkeys(IDS, 0)
    stock[BASE], stock[BASE+1] = 3, 9
    recipes = {**RECIPES, LOW+1: service.Recipe(43, LOW+1, 3, 0)}
    steps, cost = service.plan({LOW: 1, LOW+1: 3}, stock, recipes)
    assert cost == {BASE: 3, BASE+1: 9}
    service.forecast(stock, steps, cost, cost)
