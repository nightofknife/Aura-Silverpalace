"""Offline shop fixtures only. No bridge and no game input."""
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plans.silver_city.src.services import shop_exchange as shop
from plans.silver_city.src.services.dungeon_query import _line


COIN = 21100008
TARGETS = {1: 10001, 770002: 3}
DATA = ("I,21100008,3000|I,1,80000|I,770002,80|G,10,1,10000,21100008,200,50,50"
        "|G,12,770002,1,21100008,600,10,150|G,11,770002,1,21100008,400,2,150")


def test_stock_pack_price_tiers_and_inventory():
    state = shop.parse_snapshot(DATA, TARGETS)
    orders = shop.plan(state, TARGETS)
    assert [(x.offer.goods, x.gain, x.cost) for x in orders] == [(10, 20000, 400), (11, 2, 800), (12, 1, 600)]
    after = state.after(orders[0])
    assert after.inventory == {COIN: 2600, 1: 100000, 770002: 80}
    assert after.offers[10].stock == 48 and state.offers[10].stock == 50
    with pytest.raises(ValueError):
        shop.plan(state, {770002: 13})
    unlimited = shop.parse_snapshot(DATA.replace(",50,50", ",-1,-1"), TARGETS)
    assert unlimited.after(shop.plan(unlimited, TARGETS)[0]).offers[10].stock == -1


@pytest.mark.parametrize("bad", [
    DATA.replace("I,1,80000|", ""), DATA.replace(",50,50", ",51,50"),
    DATA.replace(",50,50", ",-1,50"), DATA.replace(",21100008,200", ",2,200"),
    DATA + "|I,1,43", DATA + "|G,10,1,10000,21100008,1,1,1", DATA.replace(",200,", ",0,"),
])
def test_malformed_snapshot(bad):
    with pytest.raises(ValueError):
        shop.parse_snapshot(bad, TARGETS)


@pytest.mark.parametrize("targets", [
    {}, {True: 1}, {1: True}, {1: 1.0}, {1: 0}, {1: -1}, {"1": 2, 1: 3}, {"01": 2},
    {"1x": 3}, {"1": "2"}, {COIN: 1}, {2**31: 1},
])
def test_bad_targets_before_open(targets):
    assert shop.run_shop_exchange(None, targets)["status"] == "blocked"


@pytest.mark.parametrize("options", [
    {"preview": False}, {"preview": "false"}, {"preview": 0}, {"budget": {1: 1}},
    {"budget": {COIN: 1, 2: 2}}, {"budget": {COIN: False}}, {"budget": {COIN: -1}},
])
def test_bad_permissions_before_open(options):
    assert shop.run_shop_exchange(None, TARGETS, **options)["status"] == "blocked"


@pytest.fixture
def run(monkeypatch, tmp_path):
    target = SimpleNamespace(operation=nullcontext)
    monkeypatch.setattr("plans.silver_city.src.services.background_window.SilverCityWindow.create", lambda _: target)
    monkeypatch.setattr(shop, "Reader", lambda _: SimpleNamespace(request=lambda _: "345"))
    monkeypatch.setattr(shop, "CACHE", tmp_path)
    ui = Mock()
    state = shop.parse_snapshot(DATA, TARGETS)
    ui.snapshot.side_effect = lambda: state

    def confirm(before, order):
        nonlocal state
        assert before == state and list(tmp_path.glob("*.json"))
        state = before.after(order)

    ui.confirm.side_effect = confirm
    monkeypatch.setattr(shop, "ShopUI", lambda *_: ui)
    config = SimpleNamespace(provider="bridge", target=None)
    return ui, lambda **kw: shop.run_shop_exchange(config, {"1": 10001, "770002": 3}, **kw)


def test_preview_then_execute(run, tmp_path):
    ui, call = run
    result = call()
    assert result["status"] == "preview" and result["preview_cost"] == {COIN: 1800}
    assert not result["spent"] and result["remaining"] == TARGETS and result["returned_to_world"]
    assert ui.cancel.call_count == 3 and not ui.confirm.called
    result = call(preview=False, budget={str(COIN): 1800})
    assert result["status"] == "completed" and result["returned_to_world"]
    assert result["gained"] == {1: 20000, 770002: 3} and result["spent"] == {COIN: 1800}
    assert not result["remaining"] and not list(tmp_path.glob("*.json"))
    assert ui.confirm.call_count == 3 and ui.finish.call_count == 3


def test_whole_budget_guard(run):
    ui, call = run
    result = call(preview=False, budget={COIN: 1799})
    assert result["status"] == "blocked" and result["returned_to_world"]
    assert not ui.prepare.called and not ui.confirm.called


def test_lost_second_ack_never_retries(run):
    ui, call = run
    ui.finish.side_effect = lambda: setattr(ui.confirm, "side_effect", RuntimeError("失联"))
    result = call(preview=False, budget={COIN: 2000})
    assert result["status"] == "partial" and result["pending"]["goods_id"] == 11
    assert result["spent"] == {COIN: 400} and result["remaining"] == {770002: 3}
    assert call(preview=False, budget={COIN: 2000})["status"] == "blocked"
    assert ui.confirm.call_count == 2 and not ui.leave.called and ui.enter.call_count == 1


def test_missing_receipt_halts(run, monkeypatch):
    ui, call = run
    ui.confirm.side_effect = None
    monkeypatch.setattr(shop, "monotonic", iter([0, 20]).__next__)
    result = call(preview=False, budget={COIN: 1800})
    assert result["status"] == "blocked" and result["pending"] and not result["gained"]
    assert ui.confirm.call_count == 1 and not ui.finish.called


def test_inventory_change_prevents_confirmation(run):
    ui, call = run
    ui.prepare.side_effect = lambda *_: setattr(ui.snapshot, "side_effect", lambda: shop.parse_snapshot(
        DATA.replace("I,1,80000", "I,1,80001"), TARGETS))
    result = call(preview=False, budget={COIN: 1800})
    assert result["status"] == "blocked" and "库存" in result["reason"]
    ui.confirm.assert_not_called()


def test_unverified_exit_preserves_receipt(run):
    ui, call = run
    ui.leave.side_effect = ValueError("账号已切换")
    result = call(preview=False, budget={COIN: 1800})
    assert result["status"] == "partial" and not result["returned_to_world"]
    assert result["spent"] == {COIN: 1800} and not result["remaining"]


def test_account_and_single_frame_confirmation_guards():
    with pytest.raises(ValueError):
        shop.ShopUI(Mock(uid="42';"), TARGETS)
    reader = Mock(uid="345")
    reader.request.return_value = "sent"
    ui = shop.ShopUI(reader, TARGETS)
    ui.owner = "1582"
    state = shop.parse_snapshot(DATA, TARGETS)
    order = shop.plan(state, TARGETS)[0]
    for op in ("preview", "open", "add", "cancel", "confirm"):
        ui._page(op, state, order, 2, write=op != "preview")
        body = reader.request.call_args.args[0]
        assert len(_line(body)) < 32768
        assert ("click(buttons.Btn_1.Btn_ClickArea)" in body) == (op == "confirm")
        for guard in ("tostring(uid)~=account", "owner~=a.ControllerID", "shop.ShopID~=302",
                      "info.CurrencyItemID~=21100008", "info.GoodsID~=goods", "u.CurTotalCost~=n*price",
                      "number(ex.Text_Price)~=n*price", "bag:GetItemCount(id)~=n", "v.StoreNum~=stock"):
            assert guard in body


def test_action_preserves_json_keys_and_rejects_duplicates(monkeypatch):
    from plans.silver_city.src.actions import shop_exchange_actions as actions
    delegate = Mock()
    monkeypatch.setattr(actions, "run_shop_exchange", delegate)
    monkeypatch.setattr(actions, "resolve_runtime_config", lambda c: c)
    actions.shop_exchange(None, '{"1":2}', budget='{"21100008":200}')
    delegate.assert_called_once_with(None, {"1": 2}, preview=True, budget={"21100008": 200},
                                     max_stamina=0, coin_source="auto")
    with pytest.raises(ValueError):
        actions.shop_exchange(None, '{"1":2,"1":3}')
