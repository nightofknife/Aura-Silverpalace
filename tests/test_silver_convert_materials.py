"""Offline material conversion checks. No game client or bridge is opened."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plans.silver_city.src.services import convert_materials as service
from plans.silver_city.src.services.convert_materials_query import PRODUCTS, SOURCE, TRACKED, script


A, B = PRODUCTS[:2]


def test_finish_waits_for_delayed_result_without_resubmitting(monkeypatch):
    monkeypatch.setattr(service, "sleep", lambda _: None)
    reader = Mock(uid="12")
    reader.request.side_effect = ["tab2", "tab2", "items", "sent", "tab2"]
    ui = service.ConversionUI(reader)
    ui.finish(dict.fromkeys(TRACKED, 1))
    writes = [c.args[0] for c in reader.request.call_args_list if c.kwargs.get("write")]
    assert len(writes) == 1 and "local op='result'" in writes[0]


@pytest.mark.parametrize("value", [
    None, {}, [], {A: 0}, {A: -1}, {A: 1.0}, {A: True}, {A: "2"}, {A: 100000},
    {str(A): 1, A: 2}, {str(A) + " ": 2}, {SOURCE: 1}, {A + 7: 1}, {float(A): 1},
])
def test_reject_bad_targets(value):
    with pytest.raises(ValueError):
        service.run_convert_materials(None, value)


def test_validation():
    assert service._counts({str(A): 3, B: 1}) == {A: 3, B: 1}
    assert service._counts({str(SOURCE): 0}, budget=True) == {SOURCE: 0}
    with pytest.raises(ValueError):
        service.run_convert_materials(None, {A: 1}, preview=0)
    for budget in ({A: 1}, {SOURCE: False}, {SOURCE: -1}, {SOURCE: "1"}):
        with pytest.raises(ValueError):
            service.run_convert_materials(None, {A: 1}, budget=budget)
    result = service.run_convert_materials(SimpleNamespace(provider="windows"), {str(A): 1})
    assert result["status"] == "blocked" and not result["spent"]


def test_aura_json_mapping():
    from plans.silver_city.src.actions.convert_materials_actions import _mapping
    assert _mapping('{"11740002":2,"11740001":1}') == {str(B): 2, str(A): 1}
    with pytest.raises(ValueError, match="重复"):
        _mapping('{"14300001":1,"14300001":12}')
    with pytest.raises(ValueError):
        _mapping("null")


@pytest.fixture
def game(monkeypatch, tmp_path):
    data = SimpleNamespace(uid="42", stock=dict.fromkeys(TRACKED, 0))
    data.stock.update({SOURCE: 5, A: 12})
    reader = Mock(uid="")
    reader.request.side_effect = lambda _: ",".join([data.uid, *map(str, data.stock.values())])
    ui = data.ui = Mock()
    ui.menu._status.return_value = "collapsed"
    ui.menu.origin = "collapsed"
    monkeypatch.setattr(service, "ConversionUI", lambda r: ui)

    def commit(before, item, count):
        assert before == data.stock
        data.stock[item] += count
        data.stock[SOURCE] -= count

    def run(preview=False, budget=None):
        targets = {A: 2, B: 3}
        report = dict(status="blocked", reason="", gained={}, spent={}, remaining=targets.copy(),
                      returned_to_world=False, preview_cost={SOURCE: 5})
        return service._run(reader, targets, preview, budget, report, tmp_path)

    ui.confirm.side_effect = data.commit = commit
    data.run = run
    return data


def test_preview_checks_both_and_never_spends(game):
    result = game.run(preview=True, budget={SOURCE: 5})
    assert result["status"] == "preview" and result["returned_to_world"]
    assert result["remaining"] == {A: 2, B: 3} and not result["spent"]
    assert game.ui.prepare.call_count == 2
    game.ui.confirm.assert_not_called()
    game.ui.leave.assert_called_once()


def test_incremental_targets_and_receipts(game, tmp_path):
    result = game.run(budget={SOURCE: 5})
    assert result["status"] == "completed" and result["returned_to_world"]
    assert result["gained"] == {A: 2, B: 3} and not result["remaining"]
    assert result["spent"] == {SOURCE: 5} and game.stock[A] == 14
    assert game.ui.confirm.call_count == 2 and not list(tmp_path.iterdir())


def test_budget_inventory_and_capacity_are_checked_before_entry(game):
    for budget in ({}, {SOURCE: 4}):
        with pytest.raises(ValueError, match="预算"):
            game.run(budget=budget)
    game.stock[A] = 99998
    with pytest.raises(ValueError, match="持有上限"):
        game.run()
    game.stock[SOURCE] = 4
    with pytest.raises(ValueError, match="库存"):
        game.run()
    game.ui.enter.assert_not_called()


def test_changed_account_blocks_submission(game):
    game.ui.prepare.side_effect = lambda *_: setattr(game, "uid", "43")
    result = game.run()
    assert result["status"] == "blocked" and "账号" in result["reason"]
    game.ui.confirm.assert_not_called()


def test_changed_stock_blocks_submission(game):
    game.ui.prepare.side_effect = lambda *_: game.stock.update({SOURCE: 3})
    result = game.run()
    assert result["status"] == "blocked" and "库存" in result["reason"]
    game.ui.confirm.assert_not_called()


def test_failed_return_reports_verified_spend(game):
    game.ui.leave.side_effect = ValueError("未知弹窗")
    result = game.run()
    assert result["status"] == "partial" and not result["returned_to_world"]
    assert "未知弹窗" in result["reason"] and result["spent"] == {SOURCE: 5}
    assert not result["remaining"]


def test_partial_no_resend_on_timeout(game):
    def commit(before, item, n):
        if item == B:
            raise TimeoutError("timeout")
        game.commit(before, item, n)

    game.ui.confirm.side_effect = commit
    result = game.run()
    assert result["status"] == "partial" and result["remaining"] == {B: 3}
    assert not result["returned_to_world"] and result["spent"] == {SOURCE: 2}
    game.stock[SOURCE] += 2
    with pytest.raises(ValueError, match="核对"):
        game.run()
    assert game.ui.confirm.call_count == 2
    game.ui.leave.assert_not_called()


def test_receipt_requires_exact_stock_and_account():
    reader = Mock(uid="42")
    reader.request.return_value = "42," + ",".join("1" for _ in TRACKED)
    expected = dict.fromkeys(TRACKED, 1)
    service._receipt(reader, expected, timeout=0)
    for key in TRACKED:
        with pytest.raises(ValueError, match="回执"):
            service._receipt(reader, {**expected, key: 2}, timeout=0)
    reader.request.return_value = "42,1"
    with pytest.raises(ValueError, match="不完整"):
        service._snapshot(reader)


def test_script_guards_and_bounded_size():
    stock = dict.fromkeys(TRACKED, 4)
    command = script("42", "confirm", stock, B, 2, 2)
    assert len(command.encode()) < 32768
    assert "return click(b.Btn_ClickArea)" in command
    for op in ("select", "quantity", "adjust", "preview"):
        assert "return click(b.Btn_ClickArea)" not in script("42", op, stock, B, 2, 2)
    for guard in ("bag:GetItemCount(id)~=n", "a.SynthesisCount", "P_ItemComposeCostTable", "P_ExchangeTable",
                  "a.ConsumptionList", "tostring(uid)~=account", "text(b.Text_Info)"):
        assert guard in command
    with pytest.raises(ValueError):
        script("42';", "state")
    with pytest.raises(ValueError):
        script("42", "confirm", None, B, 2, 2)
