"""Offline C ABI for batched policy-gradient rollouts and public observation inference."""
import ctypes as ct
from functools import lru_cache

import numpy as np

from .build import library
from plans.silver_city.src.services.red_vine.policy import Policy
from plans.silver_city.src.services.red_vine.campaign_data import ROOMS

ACTOR = 2048
SIZE = ACTOR + 256
STATS = 16
VERSION = 1


@lru_cache(maxsize=1)
def runtime():
    lib = ct.CDLL(str(library()))
    p, i = ct.c_void_p, ct.c_int
    lib.batch.argtypes = [p, p, p, i, i, i, p, p, p]
    lib.decide.argtypes = [p, p, i, i, p, p]
    try:
        lib.market_rank_v1.argtypes = [p, p, i, i, p, p, i]
        lib.joint_rank_v1.argtypes = [p, i, p, i, i, p, p, i]
        lib.campaign_scores_v1.argtypes = [p, i, p, p, i, i, i, p, p, p]
    except AttributeError as exc:
        raise RuntimeError(f"Incompatible red-vine simulator: {exc}") from exc
    return lib


def play_net():
    w = np.concatenate([y.reshape(-1) for pair in Policy().layers for y in pair])
    if w.shape != (5569,) or w.dtype != np.float32:
        raise ValueError("Expected the v3 play/discard RL network")
    return w


def rollout(net, weights, jobs, workers, train):
    jobs = np.ascontiguousarray(jobs, dtype=np.int32)
    w = np.ascontiguousarray(weights, dtype=np.float32)
    if (net.dtype != np.float32 or not net.flags.c_contiguous or net.size != 5569 or
            jobs.ndim != 2 or jobs.shape[1] != 2 or not 1 <= workers <= 64 or
            not set(jobs[:, 0]).issubset(ROOMS) or not np.isfinite(w).all()):
        raise ValueError("Invalid rollout arguments")
    out = np.zeros((len(jobs), STATS), np.int32)
    grad = np.zeros(SIZE, np.float64)
    if w.shape == (6, SIZE) and not train:
        for role, actor in enumerate(w, 1):
            indices = np.flatnonzero(jobs[:, 0] // 100 == role)
            if len(indices):
                out[indices], _ = rollout(net, actor, jobs[indices], workers, False)
        return out, grad
    if w.shape != (SIZE,):
        raise ValueError("Expected a single checkpoint for training or a validated bundle for inference")
    error = ct.create_string_buffer(512)
    if runtime().batch(net.ctypes.data, w.ctypes.data, jobs.ctypes.data, len(jobs),
                       workers, train, grad.ctypes.data, out.ctypes.data, error):
        raise RuntimeError(error.value.decode(errors="replace"))
    return out, grad
