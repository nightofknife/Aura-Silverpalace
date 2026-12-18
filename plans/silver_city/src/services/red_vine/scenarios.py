"""Reproducible scenarios with the same public deck composition, never draw order."""
from random import Random

from .campaign import Campaign
from .campaign_data import Offer, ROOMS
from .env import RoundEnv
from .score import Card, Joker, new_joker


def resume(round_index=16):
    # Unordered 51-card collection observed at the shop before 10416.
    changes = {(1, 1): (0, 3), (10, 1): (2, 0), (11, 2): (3, 0), (11, 4): (2, 0),
               (12, 1): (0, 2), (12, 3): (6, 0), (13, 4): (6, 0), (5, 1): (1, 0),
               (7, 4): (0, 2), (8, 1): (2, 0), (8, 4): (5, 0), (9, 1): (1, 0)}
    deck = tuple(Card(n, s, *changes.get((n, s), (0, 0))) for n in range(1, 14)
                 for s in range(1, 5) if (n, s) != (7, 1))
    return Campaign(104, round_index=round_index, deck=deck, money=7, levels={7: 5},
                    jokers=(Joker(62, mult=60), Joker(51), Joker(34), Joker(3), Joker(66)),
                    played={10: 1, 11: 2, 4: 1, 7: 14, 8: 1}, consumables=(Offer(3, 12),))


def training_campaign(seed):
    """Mix exact openings, the observed loadout, and synthetic mid-game variations."""
    rng = Random(seed)
    # Oversample the three-play role in training, not in the benchmark.
    level = rng.choice(tuple(ROOMS) + (201, 202, 203) * 3)
    mix = rng.random()
    if mix < .23:
        campaign = resume(rng.randint(15, 20))
    elif mix < .38:
        campaign = Campaign(level, seed, round_index=rng.randint(1, 3))
    elif mix < .80:
        number = rng.randint(4, len(ROOMS[level].targets))
        count = rng.randint(2, min(6 if level // 100 == 2 else 4, number))
        ids = rng.sample([5, 10, 22, 23, 24, 32, 33, 36, 40, 42, 46, 51, 54, 55, 56, 58, 62, 71, 72], count)
        js = tuple(Joker(j, chips=rng.randint(0, number)*12 if j in (22, 58) else 0,
                         mult=rng.randint(0, number)*8 if j in (54, 56, 62, 71) else 0,
                         factor=1+.1*rng.randint(0, number) if j in (23, 55, 58) else 1)
                   for j in ids)
        campaign = Campaign(level, seed, round_index=number, jokers=js, money=rng.randint(0, 24),
                            levels={rng.randint(6, 12): rng.randint(1, 4)})
    else:
        number = rng.randint(1, min(10, len(ROOMS[level].targets)))
        n = min(number - 1, 4)
        pool = [1, 2, 3, 4, 5, 6, 8, 9, 10, 12, 13, 14, 19, 24, 26, 27, 30, 32, 33, 34,
                35, 36, 40, 45, 46, 51, 54, 56, 59, 60, 62, 63, 64, 72]
        js = tuple(new_joker(j) for j in rng.sample(pool, n))
        campaign = Campaign(level, seed, round_index=number, jokers=js,
                            levels={rng.randint(6, 11): rng.randint(1, 1 + n)})
    return campaign


def training_round(seed):
    return RoundEnv.from_campaign(training_campaign(seed))
