"""Campaign metrics must keep ordinary losses separate from simulation gaps."""
import pytest

from tools import evaluate_red_vine_campaign as evaluation


def test_seeded_greedy_repeats_per_level():
    report = evaluation.evaluate([101, 104], 90217, 2, 1, model=None)
    one = evaluation.evaluate([101], 90218, 1, 1, model=None)
    assert report["samples"][2] == one["samples"][0]
    assert report["overall"]["attempts"] == 4
    assert report["overall"]["errors"] == 0, report["overall"]["reasons"]
    assert report["levels"][101]["rounds_in_level"] == 6
    assert report["levels"][104]["rounds_in_level"] == 20
    for row in report["samples"]:
        assert row["rounds"] >= 1
        if row["status"] == "lost":
            assert row["rounds"] == row["failure_round"] == row["cleared"] + 1
        elif row["status"] == "won":
            assert row["cleared"] == len(evaluation.ROOMS[row["level"]].targets)


def test_unsupported_is_neither_a_loss_nor_an_error():
    def unsupported(s):
        raise ValueError("No supported play")

    gap = evaluation.simulate(101, 32, unsupported)
    error = evaluation.simulate(101, 32, lambda s: ("play", (999,)))
    assert gap["status"] == "unsupported"
    assert error["status"] == "error"
    assert gap["stopped_at"] == error["stopped_at"] == 1
    assert evaluation.summarize([gap, error])["win_rate_finished"] is None
    won = {"status": "won", "rounds": 6, "cleared": 6}
    lost = {"status": "lost", "failure_round": 4, "rounds": 4, "cleared": 3}
    stats = evaluation.summarize([won, lost, error, gap])
    assert stats["failure_rounds"] == {4: 1}
    assert stats["won"] == stats["lost"] == stats["unsupported"] == stats["errors"] == 1
    assert stats["win_rate"] == .25 and stats["win_rate_finished"] == .5
    assert stats["rounds"] == 12 and stats["cleared"] == 9


def test_independent_campaign_seeds(monkeypatch):
    def stub(job):
        level, seed, *_ = job
        return dict(level=level, seed=seed, rounds=6, cleared=6, status="won")
    monkeypatch.setattr(evaluation, "_worker", stub)
    report = evaluation.evaluate([101, 202, 303], 123, 4, 1, model=None, independent=True)
    assert [s["seed"] for s in report["samples"]] == list(range(123, 135))
    assert report["overall"]["attempts"] == 12
    assert report["independent_seeds"]
    assert report['roles'][2]['attempts'] == 4
    lo, hi = report['overall']['wilson_95']
    assert 0.75 < lo < .76 and hi == pytest.approx(1)


@pytest.mark.parametrize("levels,runs,workers", [([101], 0, 1), ([101], 1, 0), ([], 1, 1), ([101, 101], 1, 1)])
def test_disallow_ambiguous_samples(levels, runs, workers):
    with pytest.raises(ValueError):
        evaluation.evaluate(levels, 0, runs, workers, model=None)
