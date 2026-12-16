"""A small optional Gymnasium task for training a local controller on a flat plane."""

from __future__ import annotations

import math

import gymnasium as gym
import numpy as np

from .engine import MotionEnv


class FlatReachEnv(gym.Env):
    """Continuous [forward, right, look, gait] controls. Units are cm, degrees, seconds."""

    metadata = {"render_modes": []}

    def __init__(self, character="Munin", hz=60, skip=6, horizon=150, radius=45.0, **options):
        super().__init__()
        if (
            not isinstance(skip, int)
            or not 1 <= skip <= hz
            or not isinstance(horizon, int)
            or horizon <= 0
            or not math.isfinite(radius)
            or radius <= 0
        ):
            raise ValueError("invalid skip, horizon or goal radius")
        self.sim = MotionEnv(character, hz=hz, **options)
        self.seconds = skip / hz
        self.horizon, self.radius = horizon, radius
        self.action_space = gym.spaces.Box(-1.0, 1.0, shape=(4,), dtype=np.float32)
        # Relative goal, velocity, body heading and camera assistance state.
        limits = np.array([100, 100, 10, 10, 1, 1, 1, 32, 4, 36, 1], dtype=np.float32)
        self.observation_space = gym.spaces.Box(-limits, limits, dtype=np.float32)

    def reset(self, *, seed=None, options=None):
        super().reset(seed=seed)
        options = dict(options or {})
        angle = self.np_random.uniform(-math.pi, math.pi)
        radius = self.np_random.uniform(500, 2400)
        goal = options.pop("goal", None)
        options.setdefault("camera_yaw", self.np_random.uniform(-180.0, 180.0))
        options.setdefault("character_yaw", options["camera_yaw"])
        s = self.sim.reset(**options)
        if goal is None:
            goal = s.x + radius * math.cos(angle), s.y + radius * math.sin(angle)
        if len(goal) != 2 or not all(map(math.isfinite, goal)):
            raise ValueError("goal 应为二维坐标")
        self.goal = tuple(goal)
        self.steps = 0
        self.distance = math.dist(self.goal, (s.x, s.y))
        return self._obs(s), self._info()

    def _info(self):
        return {
            "goal": self.goal,
            "distance_cm": self.distance,
            "is_success": self.distance <= self.radius,
            "character": self.sim.character,
        }

    def _obs(self, s):
        dx, dy = self.goal[0] - s.x, self.goal[1] - s.y
        a, da = math.radians(s.camera_yaw), math.radians(s.character_yaw - s.camera_yaw)
        c, k = math.cos(a), math.sin(a)
        obs = np.array(
            [
                (c * dx + k * dy) / 1000,
                (c * dy - k * dx) / 1000,
                (s.vx * c + s.vy * k) / 1000,
                (s.vy * c - s.vx * k) / 1000,
                math.cos(da),
                math.sin(da),
                s.yaw_active,
                s.yaw_timer / 8,
                s.yaw_speed / 180,
                s.yaw_step / 10,
                s.gait / 2,
            ],
            dtype=np.float32,
        )
        return np.clip(obs, self.observation_space.low, self.observation_space.high)

    def step(self, action):
        a = np.asarray(action, dtype=np.float32)
        if not self.action_space.contains(a):
            raise ValueError("Expected four finite controls between -1 and 1")
        f, r, yaw, gait = map(float, a)
        mode = "Walk" if gait < -1 / 3 else ("Sprint" if gait > 1 / 3 else "Run")
        s = self.sim.step(f, r, yaw * 180 * self.seconds, duration=self.seconds, gait=mode)
        self.steps += 1
        d = math.dist(self.goal, (s.x, s.y))
        done = bool(d <= self.radius)
        reward = (self.distance - d) / 100 - 0.01 + (5.0 if done else 0.0)
        self.distance = d
        return (
            self._obs(s),
            float(reward),
            done,
            self.steps >= self.horizon and not done,
            self._info(),
        )
