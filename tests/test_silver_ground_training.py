"""Offline checks of episode splits and training labels. No PyTorch or client required."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from plans.silver_city.src.services.drive_command import Drive
from tools.train_silver_movement import arrays, load_groups, samples, train


def frame(seq, x, speed, held):
    return {
        "phase": "active",
        "usable": True,
        "overlaps_input": False,
        "state": {
            "sample": {"ms": seq * 50, "seq": seq, "reset": None},
            "control": {"can_move": True},
            "world": {"map_id": "SP_OW_Main"},
            "quality": "ready",
            "stationary": speed == 0,
            "support": {"grounded": True, "mode": "walking", "gait": "walk"},
            "command": {"forward": held, "right": 0.0, "jump_requested": False},
            "velocity": {"source": "game", "xyz_cm_s": [speed, 0.0, 0.0]},
            "pose": {"yaw": 0.0, "character_yaw": 0.0, "feet_xyz_cm": [x, 2.0, 50.0]},
        },
    }


class TrainingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)

    def test_mixed_actions_do_not_get_one_forecast_or_cross_a_brake_label(self):
        path = self.dir / "sample.jsonl"
        frames = [
            frame(0, 0, 0, 0),
            frame(1, 4, 85, 1),
            frame(2, 10, 120, 1),
            frame(3, 17, 132, 0),
            frame(4, 22, 90, 1),
            frame(5, 25, 66, 0),
            frame(6, 27, 0, 0),
        ]
        # The first release, at frame 2, was interrupted by another step.
        commands = [Drive(1), Drive(1), Drive(), Drive(1), Drive(), Drive(), Drive()]
        path.write_text(
            "\n".join(
                json.dumps(dict(kind="decision", based_on=i, command=cmd.__dict__, status="accepted"))
                for i, cmd in enumerate(commands)
            ),
            "utf8",
        )
        with patch("tools.train_silver_movement.read_episode", return_value=({"episode": "e"}, frames, [])):
            data = samples(path)
        self.assertEqual(
            [(q.category, q.y) for q in data["stop"]], [("release", (5.0, 0.0)), ("coast", (2.0, 0.0))]
        )
        starts = [q for q in data["motion"] if q.category == "start"]
        self.assertEqual(len(starts), 1)
        self.assertEqual(starts[0].y, (10.0, 0.0, 120.0, 0.0))
        self.assertAlmostEqual(starts[0].horizon, 0.10)
        x, y, w = arrays("motion", starts)
        self.assertEqual(x.shape, (2, 23))
        np.testing.assert_allclose(y[0] * [1, -1, 1, -1], y[1])
        self.assertEqual(w.shape, (2, 1))

    def test_digest_and_episode_identity_protect_holdout(self):
        manifest = self.dir / "cases.json"
        ep = self.dir / "motion.jsonl"
        ep.write_text(json.dumps({"episode": "A"}), encoding="utf8")
        row = dict(
            episode="A", path=ep.name, sha256=hashlib.sha256(ep.read_bytes()).hexdigest(), split="train"
        )
        with patch("tools.train_silver_movement.samples", return_value={"stop": [], "motion": []}):
            for latest, reason in [
                (row | {"sha256": "bad"}, "changed"),
                (row | {"episode": "B"}, "mismatched"),
                (row | {"split": "test"}, "Duplicate"),
                (row | {"split": "other"}, "Unknown"),
            ]:
                with self.subTest(reason=reason):
                    manifest.write_text(json.dumps({"episodes": [row, latest]}), "utf8")
                    with self.assertRaisesRegex(ValueError, reason):
                        load_groups(manifest)
        with self.assertRaises(FileExistsError):
            train(manifest, self.dir / "result.npz", ep)
        self.assertFalse((self.dir / "result.npz").exists())
