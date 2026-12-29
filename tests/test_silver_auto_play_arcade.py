"""Integer allocation, post-round replanning, and exhaustion of blocked games."""
from collections import Counter
from pathlib import Path

import pytest
import yaml

from plans.silver_city.src.services.auto_play.arcade import Arcade, PRICE, allocation
from plans.silver_city.src.services.auto_play.journal import empty_totals
from plans.silver_city.src.services.auto_play.options import Options


CASES = yaml.safe_load((Path(__file__).resolve().parents[1] / "docs/pre-design/auto-play-cases.yaml")
                       .read_text(encoding="utf8"))["arcade_cases"]


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
def test_design_case_replanned_after_each_receipt(case):
    plan = Arcade()
    plan.coffee = {i: p for i, p in enumerate(case["coffee_prices"], 1)}
    if case["red_copies"]:
        plan.limits[101] = case["red_copies"]
    else:
        plan.vine.clear()
    options = Options(vine_min=case.get("minimum", {}).get("red", 0))
    totals = empty_totals()
    remaining = case["stamina"]
    for _ in range(remaining + 1):
        choice = plan.choose(remaining, options, totals)
        if choice is None:
            break
        if remaining == case["stamina"]:
            assert dict(coffee_rounds=choice.coffee_rounds, red_rounds=choice.vine_rounds,
                        red_claimed=choice.vine_copies, left=choice.left) == case["expected"]
        assert 0 < choice.cost <= remaining
        if choice.game == "coffee":
            assert choice.cost in case["coffee_prices"] and choice.copies == 1
            totals["coffee_claims"] += 1
        else:
            assert 1 <= choice.copies <= case["red_copies"] and choice.cost == PRICE * choice.copies
            totals["vine_claims"] += 1
            totals["vine_copies"] += choice.copies
        remaining -= choice.cost
        plan.observe(choice, dict(reason="count_reached", claims=1))
    else:
        pytest.fail("positive payments did not exhaust the balance")
    assert dict(coffee_rounds=totals["coffee_claims"], red_rounds=totals["vine_claims"],
                red_claimed=totals["vine_copies"], left=remaining) == case["expected"]


@pytest.mark.parametrize("prices,limit", [((4, 6, 15, 20), 3), ((4,), 0), ((), 5), ((6, 15), 1)])
def test_allocation_matches_reachable_schedules(prices, limit):
    # Independent enumeration of all possible counts for small balances. A
    # declined offer cannot add copies and increasing copies never adds rounds.
    reachable = [set() for _ in range(32)]
    reachable[0].add((0, 0, 0))
    for used, rows in enumerate(reachable):
        for coffee, red, copies in rows:
            for cost in prices:
                if used + cost < len(reachable):
                    reachable[used+cost].add((coffee+1, red, copies))
            for n in range(1, limit+1):
                if used + PRICE*n < len(reachable):
                    reachable[used+PRICE*n].add((coffee, red+1, copies+n))
    for balance in range(len(reachable)):
        for coffee_min, red_min in ((0, 0), (2, 1), (1, 5), (5, 2)):
            price, c, r, n, left = allocation(balance, prices, limit, coffee_min, red_min, "")
            assert (c, r, n) in reachable[balance-left]
            if c:
                assert price in prices and (c-1, r, n) in reachable[balance-left-price]

            def score(coffee, red, remaining):
                return (max(0, coffee_min-coffee) + max(0, red_min-red), remaining, coffee+red)
            assert score(c, r, left) == min(score(x, y, balance-used)
                                            for used in range(balance+1) for x, y, _ in reachable[used])


def test_rediscover_coffee_after_unlock():
    plan, options, totals = Arcade(), Options(games="coffee"), empty_totals()
    expensive = plan.choose(20, options, totals)
    assert expensive.stage == 7
    plan.observe(expensive, dict(claims=0, reason="locked", unlocked=[1]))
    first = plan.choose(20, options, totals)
    assert first.stage == 1
    plan.observe(first, dict(claims=1, reason="count_reached", unlocked=[1, 7]))
    assert plan.choose(20, options, totals).stage == 7


def test_new_price_replaces_estimate_before_payment():
    plan, options, totals = Arcade(), Options(games="coffee"), empty_totals()
    plan.coffee = {1: 4}
    choice = plan.choose(8, options, totals)
    plan.observe(choice, dict(claims=0, reason="cost_changed", prices={1: 6}))
    updated = plan.choose(8, options, totals)
    assert updated.cost == 6 and updated.left == 2 and updated.coffee_rounds == 1


def test_vine_smaller_offer_replans_without_counting_a_claim():
    plan, options, totals = Arcade(), Options(games="red_vine", vine_min=2), empty_totals()
    plan.limits[101] = 4
    choice = plan.choose(20, options, totals)
    assert choice.copies == 3
    plan.observe(choice, dict(claims=0, reason="reward_unavailable", red_copies=1, unlocked=[101]))
    updated = plan.choose(20, options, totals)
    assert updated.copies == 1 and updated.vine_rounds == 4 and updated.vine_copies == 4
    assert totals == empty_totals()


def test_unfinished_save_blocks_the_whole_game():
    plan, options, totals = Arcade(), Options(games="red_vine"), empty_totals()
    plan.observe(plan.choose(15, options, totals),
                 dict(claims=0, reason="unfinished", unlocked=[101, 102, 103]))
    assert plan.choose(15, options, totals) is None
    assert plan.choose(15, Options(), totals).game == "coffee"


def test_lost_round_offers_an_alternative_without_spending_again_on_same_stage():
    plan, options, totals = Arcade(), Options(), empty_totals()
    first = plan.choose(20, options, totals)
    assert first.game == "coffee" and first.stage == 7
    plan.observe(first, dict(claims=0, reason="lost"))
    second = plan.choose(20, options, totals)
    assert second.game == "red_vine"


def test_dont_switch_away_the_only_affordable_minimum():
    plan, options, totals = Arcade(), Options(coffee_min=1), empty_totals()
    plan.coffee = {7: 20}
    first = plan.choose(20, options, totals)
    plan.observe(first, dict(claims=0, reason="lost"))
    assert plan.choose(20, options, totals).game == "coffee"


def test_unverified_reprice_never_reuses_old_price():
    plan, options, totals = Arcade(), Options(), empty_totals()
    plan.observe(plan.choose(20, options, totals), dict(claims=0, reason="cost_changed"))
    red = plan.choose(20, options, totals)
    assert red.game == "red_vine"
    plan.observe(red, dict(claims=0, reason="cost_changed"))
    assert plan.choose(20, options, totals) is None


def test_alternating_locked_observations_cannot_cycle():
    plan, options, totals = Arcade(), Options(games="red_vine"), empty_totals()
    for unlocked in ([102], [101]):
        choice = plan.choose(20, options, totals)
        plan.observe(choice, dict(claims=0, reason="locked", unlocked=unlocked))
    assert plan.choose(20, options, totals) is None


@pytest.mark.parametrize("mode", ["auto", "coffee", "red_vine"])
def test_fixed_balance_with_all_failures_terminates(mode):
    plan, options, totals = Arcade(), Options(games=mode), empty_totals()
    plan.vine = {101, 102}
    attempts = Counter()
    for _ in range(20):
        choice = plan.choose(100, options, totals)
        if choice is None:
            break
        assert mode in ("auto", choice.game)
        attempts[choice.game] += 1
        if choice.game == "red_vine":
            assert choice.stage == 101
        plan.observe(choice, dict(reason="lost", claims=0))
    else:
        pytest.fail("an unchanging balance kept a failed stage eligible")
    assert attempts and max(attempts.values()) <= 2
    assert totals == empty_totals()


def test_paid_game_resets_failure_streak():
    plan, options, totals = Arcade(), Options(games="red_vine"), empty_totals()
    choice = plan.choose(20, options, totals)
    for success in (0, 1, 0):
        plan.observe(choice, dict(reason="count_reached" if success else "lost", claims=success))
    assert plan.choose(15, options, totals) is not None
    plan.observe(choice, dict(reason="lost", claims=0))
    assert plan.choose(15, options, totals) is None


def test_both_games_switched_off():
    assert Arcade().choose(250, Options(games="off"), empty_totals()) is None
