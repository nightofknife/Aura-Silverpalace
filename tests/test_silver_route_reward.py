"""The offline route objective uses outcomes only and never assigns target actions."""
from dataclasses import replace
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from plans.silver_city.src.services.route_actor import RouteActor, WEIGHTS
from tools.train_silver_route_reward import (
    LegacyReward, Outcome, Reward, TimeReward, export_checkpoint, missed_training_cases, prepare_replay,
    read_head, replay_sample, scenario_batch, set_head, update,
)


class RouteRewardTests(unittest.TestCase):
    def setUp(self):
        self.objective = LegacyReward()
        self.finish = Outcome(True, 10.0, 5.0, 30.0, 7.5, 120.0, 35.0)

    def test_time_only_is_independent_of_path_and_endpoint_diagnostics(self):
        objective = TimeReward()
        self.assertEqual(Reward(), objective)
        alternative = replace(self.finish, mean_cm=48, peak_cm=119, end_cm=34.9, corridor_cm=170, radius_cm=38)
        self.assertEqual(objective(self.finish), objective(alternative))
        self.assertAlmostEqual(objective(self.finish), 20 / 30)
        self.assertGreater(objective(replace(alternative, elapsed_s=9.95)), objective(self.finish))
        self.assertEqual(objective(replace(self.finish, completed=False, elapsed_s=0)), 0)

    def test_invalid_timing_cannot_produce_an_improvement(self):
        for value in (-1, np.inf, np.nan):
            with self.subTest(seconds=value), self.assertRaises(ValueError):
                TimeReward()(replace(self.finish, elapsed_s=value))
        for value in (0, -1, np.inf, np.nan):
            with self.subTest(scale=value), self.assertRaises(ValueError):
                TimeReward(value)

    def test_failed_routes_are_replayed_as_cases_not_control_labels(self):
        batch = scenario_batch(8202340, 3)
        ok = self.finish
        fast = replace(ok, elapsed_s=0.1)
        failed = replace(fast, completed=False)
        selected = missed_training_cases(batch, [ok, ok, failed, failed, fast, failed])
        self.assertEqual(selected, [batch[0], batch[2]])
        self.assertEqual(missed_training_cases(batch, [ok, fast, ok]), [])
        with self.assertRaises(ValueError):
            missed_training_cases(batch, [ok, ok])

    def test_same_completion_times_leave_head_unchanged_even_with_different_errors(self):
        head = read_head(RouteActor())
        reward = TimeReward()
        scores = np.array([reward(self.finish), reward(replace(self.finish, mean_cm=0.0, peak_cm=0.0))])
        noise = np.ones_like(head)[None, :, :]
        np.testing.assert_array_equal(update(head, noise, scores, 0.2), head)

    def test_mining_only_uses_separate_training_seeds_and_failed_episodes(self):
        failed = replace(self.finish, completed=False)
        expected = scenario_batch(601, 2) + scenario_batch(602, 3)
        outcomes = [self.finish, failed, self.finish, failed, self.finish]
        with patch("tools.train_silver_route_reward.compare", return_value=(None, outcomes)) as compare:
            replay, summary = prepare_replay(None, None, 603, 5, TimeReward())
        self.assertEqual(compare.call_args.args[2], expected)
        self.assertEqual(replay, [expected[1], expected[3]])
        self.assertEqual(summary["episodes"], 5)
        self.assertEqual(summary["completed"], 3)
        self.assertEqual(prepare_replay(None, None, 603, 0, TimeReward()), ([], None))

    def test_replayed_geometry_never_changes_or_contains_action_labels(self):
        originals = scenario_batch(9036, 8)
        batch = replay_sample(originals, 4, Random(22))
        self.assertEqual(batch, replay_sample(originals, 4, Random(22)))
        self.assertEqual(originals, scenario_batch(9036, 8))
        for i, saved in enumerate(batch):
            prior = originals[saved["id"]]
            self.assertEqual(dict(saved, seed=prior["seed"]), prior)
            self.assertEqual(saved["seed"] == prior["seed"], i % 2 == 0)

    def test_faster_completion_wins_with_same_tracking(self):
        normal = self.objective(self.finish)
        self.assertGreater(self.objective(replace(self.finish, elapsed_s=9.0)), normal)
        self.assertLess(self.objective(replace(self.finish, elapsed_s=11.0)), normal)

    def test_no_early_exit_or_skipped_finish_shortcut(self):
        incomplete = replace(self.finish, elapsed_s=0.0, completed=False)
        self.assertEqual(self.objective(incomplete), 0.0)
        self.assertGreater(self.objective(replace(self.finish, elapsed_s=100.0)), 0.0)

    def test_legacy_equal_time_prefers_tracking_and_accurate_finish(self):
        baseline = self.objective(self.finish)
        for field, value in (("mean_cm", 10.0), ("peak_cm", 50.0), ("end_cm", 25.0)):
            with self.subTest(field=field):
                self.assertLess(self.objective(replace(self.finish, **{field: value})), baseline)
        self.assertLess(self.objective(replace(self.finish, elapsed_s=9.0, peak_cm=110.0)), baseline)

    def test_bad_episode_cannot_receive_credit(self):
        for field, value in (("mean_cm", -1.0), ("peak_cm", np.nan), ("elapsed_s", np.inf),
                             ("radius_cm", 0.0), ("corridor_cm", -1.0)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.objective(replace(self.finish, **{field: value}))

    def test_legacy_reward_coefficients_only_change_the_outcome_costs(self):
        strict = replace(self.objective, peak_cost_s=12, end_cost_s=2.5)
        exact = replace(self.finish, peak_cm=0, end_cm=0, mean_cm=0)
        self.assertEqual(strict(exact), self.objective(exact))
        self.assertLess(strict(self.finish), self.objective(self.finish))
        for field, value in (("end_cost_s", -1), ("peak_cost_s", np.inf),
                             ("time_scale_s", 0), ("mean_cost_s", np.nan)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                replace(self.objective, **{field: value})

    def test_search_follows_only_the_signed_difference_in_reward(self):
        head = read_head(RouteActor())
        noise = np.ones_like(head)[None] * 0.01
        np.testing.assert_array_equal(update(head, noise, np.array([0.4, 0.4]), 0.5), head)
        a = update(head, noise, np.array([0.6, 0.4]), 0.5)
        b = update(head, noise, np.array([0.4, 0.6]), 0.5)
        self.assertTrue((a > head).all() and (b < head).all())
        np.testing.assert_array_equal(a, update(head, -noise, np.array([0.4, 0.6]), 0.5))

    def test_geometry_generation_does_not_call_a_teacher(self):
        with patch("tools.collect_silver_route.Teacher", side_effect=AssertionError("No labels")):
            self.assertEqual(scenario_batch(211, 8), scenario_batch(211, 8))
            self.assertNotEqual(scenario_batch(211, 8), scenario_batch(212, 8))

    def test_export_preserves_contract_and_never_replaces_a_file(self):
        model = RouteActor()
        original = WEIGHTS.read_bytes()
        head = read_head(model)
        head *= np.float32(1.01)
        set_head(model, head)
        with TemporaryDirectory() as directory:
            target = Path(directory) / "out.npz"
            export_checkpoint(WEIGHTS, target, head)
            restored = RouteActor(target)
            np.testing.assert_array_equal(read_head(restored), head)
            with np.load(WEIGHTS, allow_pickle=False) as a, np.load(target, allow_pickle=False) as b:
                self.assertEqual(set(a.files), set(b.files))
                for field in a.files:
                    if field not in {"out.weight", "out.bias"}:
                        np.testing.assert_array_equal(a[field], b[field])
            with self.assertRaises(FileExistsError):
                export_checkpoint(WEIGHTS, target, head)
        self.assertEqual(original, WEIGHTS.read_bytes())

    def test_nonfinite_policy_head_rejected(self):
        model = RouteActor()
        head = read_head(model)
        head[0, 0] = np.nan
        with self.assertRaises(ValueError):
            set_head(model, head)
