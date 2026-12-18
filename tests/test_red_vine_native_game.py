"""Cross-check C++ room transitions and item effects against Python."""
import subprocess

import pytest

from plans.silver_city.src.services.red_vine.campaign import Campaign
from plans.silver_city.src.services.red_vine.campaign_data import Offer, ROOMS
from plans.silver_city.src.services.red_vine.score import Joker
from tools.red_vine_native.build import SOURCE, compile_source


@pytest.fixture(scope="module")
def game_trace(tmp_path_factory):
    exe = tmp_path_factory.mktemp("rv_game") / "game_check.exe"
    try:
        compile_source(SOURCE / "game_check.cpp", exe)
    except FileNotFoundError as exc:
        pytest.skip(f"C++17 build tools unavailable: {exc}")
    output = subprocess.check_output([exe], text=True, timeout=30)
    return [line.split() for line in output.splitlines()]


def test_native_all_rounds(game_trace):
    rows = [row[1:] for row in game_trace if row[0] == "level"]
    assert len(rows) == 484
    runs = {level: Campaign(level) for level in ROOMS}
    for row in rows:
        c = runs[int(row[0])]
        assert c.phase == "round"
        expected = [c.level_id, c.round_index, len(c.room.targets), c.target,
                    c.room.targets[c.round_index] if c.round_index < len(c.room.targets) else 0,
                    c.role, c.money, c.hands, c.discards, c.hand_limit, c.max_jokers,
                    len(c.deck), len(c.deck) - c.hand_limit]
        expected.extend(sum(card.suit == suit for card in c.deck) for suit in range(1, 5))
        c.finish_round(c.target, c.hands - 1, discards_left=c.discards - 1)
        assert list(map(int, row)) == expected + [c.money, 1 if c.phase == "shop" else 2]
        if c.phase == "shop":
            c.next_round()
    assert all(c.phase == "won" for c in runs.values())


def test_native_all_skus(game_trace):
    prices = [list(map(int, row[1:])) for row in game_trace if row[0] == "price"]
    assert len(prices) == 72 * 5 + 9 + 18
    for kind, sku, edition, price, sale in prices:
        offer = Offer(kind, sku, edition)
        assert (offer.price, offer.sale) == (price, sale)


def test_native_all_seals(game_trace):
    rows = iter(row for row in game_trace if row[0] in ("seal", "card"))
    for sku in range(1, 19):
        row = next(rows)
        assert row[:2] == ["seal", str(sku)]
        c = Campaign(104, consumables=(Offer(3, sku),), jokers=tuple(Joker(i) for i in (16, 38, 65, 66)))
        first = (int(row[2]) - 1) * 4 + int(row[3]) - 1
        c.use(0, () if sku == 4 else (first,), hand_indices=(first,))
        assert list(map(float, row[4:])) == pytest.approx(
            [len(c.deck), c.money, c.jokers[0].factor, c.jokers[1].factor,
             c.jokers[2].chips, c.jokers[3].factor])
        for card in c.deck:
            assert list(map(float, next(rows)[1:])) == [
                card.number, card.suit, card.buff, card.edition, card.buff_value]
    assert next(rows, None) is None
