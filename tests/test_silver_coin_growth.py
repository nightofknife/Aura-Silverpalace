"""World -> funded purchase -> growth. All game operations are simulated."""
from collections import Counter
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plans.silver_city.src.services import shop_exchange as shop
from plans.silver_city.src.services.growth import coins, service
from plans.silver_city.src.services.growth.planner import Catalog, Role, Snapshot

COIN = shop.COIN


class Arcade:
    def __init__(self, balance=0):
        self.money = balance
        self.games = []

    def balance(self):
        return self.money, 80

    def play(self, game):
        self.games.append(game)
        if game == "coffee":
            return dict(claims=0, stamina_spent=0, reason="locked")
        self.money += 5000
        return dict(claims=1, stamina_spent=5, reason="count_reached")


def test_topup_switches_only_if_needed():
    arcade = Arcade()
    report = coins.top_up(arcade, 6000, 12)
    assert report["gained"] == 10000 and report["stamina_spent"] == 10
    assert arcade.games == ["coffee", "red_vine", "red_vine"]
    assert coins.top_up(arcade, 7000, 100)["rounds"] == []


def test_no_repeated_failed_game_or_overdraw():
    arcade = Arcade()
    assert coins.top_up(arcade, 6000, 30, "coffee")["reason"] == "no_progress"
    assert arcade.games == ["coffee"]
    report = coins.top_up(arcade, 6000, 9, "red_vine")
    assert report["reason"] == "stamina_limit" and report["stamina_spent"] == 5
    assert arcade.games == ["coffee", "red_vine"]


@pytest.mark.parametrize("option", [-1, True, 4.5, "4"])
def test_reject_invalid_limits(option):
    with pytest.raises(ValueError):
        coins.top_up(Arcade(), 100, option)


def test_topup_requires_coin_receipt(monkeypatch):
    arcade = Arcade()
    arcade.play = Mock(return_value=dict(claims=1, stamina_spent=5, reason="count_reached"))
    monkeypatch.setattr(coins, "monotonic", iter([0, 10]).__next__)
    report = coins.top_up(arcade, 1, 30, "red_vine")
    assert report["reason"] == "no_progress" and report["gained"] == 0
    assert arcade.play.call_count == 1


@pytest.mark.parametrize("mode", ["ok", "changed", "preview", "zero"])
def test_shop_requotes_and_checks_stock(monkeypatch, tmp_path, mode):
    arcade = Arcade()
    monkeypatch.setattr(coins, "Arcade", lambda _: arcade)
    ui = Mock()
    initial = shop.Snapshot({COIN: 0, 41030001: 12}, {24: shop.Offer(24, 41030001, 1, 40, 50)})
    funded = replace(initial, inventory={COIN: 5000, 41030001: 12})
    current = initial
    order = shop.plan(funded, {41030001: 1})[0]

    def enter():
        nonlocal current
        if arcade.money:
            current = funded
            if mode == "changed":
                current = replace(funded, offers={24: replace(order.offer, price=60)})

    def confirm(before, product):
        nonlocal current
        assert before == funded and product == order
        current = funded.after(product)

    ui.enter.side_effect = enter
    ui.confirm.side_effect = confirm
    ui.snapshot.side_effect = lambda: current
    result = dict(status="blocked", spent={}, gained={}, remaining={41030001: 1})

    def run():
        shop._exchange(ui, {41030001: 1}, mode=="preview", {COIN: 40}, result, tmp_path/"pending.json",
                       max_stamina=0 if mode=="zero" else 5, coin_source="red_vine")

    if mode == "changed":
        with pytest.raises(ValueError, match="报价"):
            run()
    else:
        run()
    if mode == "ok":
        assert result["gained"] == {41030001: 1} and result["spent"] == {COIN: 40}
        assert result["funding"]["stamina_spent"] == 5
        assert ui.enter.call_count == ui.leave.call_count == 2
    else:
        ui.confirm.assert_not_called()
        if mode in ("preview", "zero"):
            assert arcade.games == []
    assert result["returned_to_world"]


def test_shop_enables_growth_and_replans(monkeypatch, tmp_path):
    role = Role(41, "甲", 3, 0, 0, 3, 4, 1)
    cat = Catalog(1, {11201002: 5000, 11201003: 10000}, {},
                  {(4, i): (5000, 10) for i in range(1, 6)}, (3, 5), (1,),
                  {(1, 0): {1: 20, 41030001: 3}})
    state = Snapshot("test", 1, {41: role}, {1: 50, COIN: 640, 41030001: 2, 11201002: 0, 11201003: 0})
    reader = SimpleNamespace(catalog=cat, snapshot=lambda: state, uid="98", request=Mock(return_value="world"))
    ui = Mock()

    def commit(before, step, op):
        nonlocal state
        assert op == "confirm"
        stock = Counter(before.stock)
        stock.subtract(step.spend)
        state = replace(state, roles={41: step.after}, stock=dict(stock))

    def buy(config, targets, **opts):
        nonlocal state
        item, = targets
        price = {41030001: 40, 11201002: 600}[item]
        assert opts["budget"][COIN] == state.stock[COIN]
        stock = Counter(state.stock)
        stock.update(targets)
        stock[COIN] -= price
        state = replace(state, stock=dict(stock))
        return dict(status="completed", returned_to_world=True, reason="", spent={COIN: price}, gained=targets)

    ui.action.side_effect = commit
    monkeypatch.setattr(service, "CharacterUI", lambda _: ui)
    monkeypatch.setattr(shop, "run_shop_exchange", buy)
    monkeypatch.setattr(service, "_world", lambda _: None)
    report = service.run(reader, "execute", [(41,4)], directory=tmp_path)
    assert report["purchases"] == [] and not ui.action.called
    report = service.run(reader, "execute", [], max_coins=640, directory=tmp_path)
    assert report["reason"] == "complete" and report["coins_spent"] == 640
    assert len(report["purchases"]) == 2 and state.roles[41].level == 4
    assert state.stock[COIN] == 0 and ui.leave.call_count == 2


def test_red_vine_coin_top_up_owns_its_menu_and_never_travels(monkeypatch):
    from plans.silver_city.src.services.red_vine import modes
    from tools.red_vine_native import runtime

    engine = Mock()
    monkeypatch.setattr(runtime, "runtime", engine)
    task = Mock()
    monkeypatch.setattr(modes, "RedVineTask", task)
    game = coins.Arcade(SimpleNamespace(uid="123", target=Mock()))
    game.enter = Mock(return_value="ready")
    game.leave = Mock()
    report = game.play("red_vine")
    engine.assert_called_once()
    game.enter.assert_called_once_with("red_vine")
    task.return_value.run.assert_called_once_with(modes.FARM, 101, 1, 1, auto_retry=False, activity_only=True)
    assert report is task.return_value.run.return_value
    game.leave.assert_called_once_with()
