from tools.silver_red_vine_replay import (
    AFTER_DISCARD, OPENING, REFILL, Card, Play, best_five, discard_for_flush,
)


def test_round_10415_matches_observed_steps_and_score():
    first = best_five(OPENING, 52)
    assert first == Play((3, 4, 5, 6, 7), "连环", 75, 93)
    assert first.score == 6975
    assert best_five(REFILL, 56) is None
    discard = discard_for_flush(REFILL)
    assert discard == (1, 5, 7, 8)
    assert all(c in AFTER_DISCARD for i, c in enumerate(REFILL, 1) if i not in discard)
    second = best_five(AFTER_DISCARD, 56)
    assert second == Play((1, 3, 4, 6, 7), "同族", 295, 104)
    assert second.score == 30680
    assert first.score + second.score == 37655


def test_does_not_guess_straight_flush_or_ambiguous_discard():
    same_suit = tuple(Card(n, 1) for n in range(2, 7))
    assert best_five(same_suit, 52) is None
    assert discard_for_flush(OPENING) is None
    assert discard_for_flush(tuple(Card(n, suit) for n in range(2, 6) for suit in (1, 2))) is None
