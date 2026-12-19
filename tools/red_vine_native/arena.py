"""V3 ABI. Only NumPy and the compiled simulator are needed for deployment."""

import ctypes as ct
from functools import lru_cache

import numpy as np

from .runtime import runtime, STATS
from plans.silver_city.src.services.red_vine.campaign_data import ROOMS

WIDTH, LIMIT, MAX_ACTIONS = 48, 64, 24
DIM = 32
ATTENTION_SIZE = (32 + 128 + 128 + WIDTH - 4) * DIM + 8 * DIM * DIM + 3 * DIM + 3
RESIDUAL_SIZE = 4096
VERSION = "joint-value-3"


@lru_cache(maxsize=1)
def library():
    lib = runtime()
    p, i, f = ct.c_void_p, ct.c_int, ct.c_float
    lib.arena_batch.argtypes = [p, i, p, i, i, i, f, f, i, p, p, p, p, i, p, p, i, i, i]
    lib.arena_decide.argtypes = [p, i, p, i, i, f, p, i, p, p, p]
    lib.arena_draw_features.argtypes = [p, i, i, p, i]
    return lib


def pack(net, strategy, attention):
    if (
        strategy.shape != (RESIDUAL_SIZE,)
        or attention.shape != (ATTENTION_SIZE,)
        or not all(w.dtype == np.float32 and np.isfinite(w).all() for w in (net, strategy, attention))
    ):
        raise ValueError("Invalid v3 model")
    weights = np.concatenate((net, strategy, attention))
    weights.flags.writeable = False
    return weights


def search_config(config):
    if config is None:
        return None
    values = np.ascontiguousarray(config, np.float32)
    # Import earlier checkpoint budgets without their obsolete heuristics.
    if values.shape in ((8,), (10,), (11,)):
        values = np.array([*values[:5], values[8] if len(values) > 8 else 1], np.float32)
    if (
        values.shape != (6,)
        or not np.isfinite(values).all()
        or np.any(values[:3] != values[:3].astype(int))
        or not 2 <= values[2] <= 12
        or np.any((values[:2] < 0) | (values[:2] > 512))
        or np.any((values[3:5] < 0) | (values[3:5] > 1))
        or not 1 <= values[5] <= 24
        or values[5] != int(values[5])
    ):
        raise ValueError("Invalid planner config")
    return values


def run(
    weights,
    jobs,
    workers,
    *,
    key=0,
    temperature=0.0,
    gain=1.0,
    quota=0,
    reorder=True,
    search=None,
    root=None,
    phase=0,
    choice=-1,
):
    """A root resumes from a public shop (0) or hand (3) with independent deals.

    For counterfactual evaluation, choice can force the first row index from
    decide() before sorting. Further actions use the same policy as deployment.
    """
    config = search_config(search)
    jobs = np.ascontiguousarray(jobs, dtype=np.int32)
    if root is not None:
        root = np.ascontiguousarray(root, dtype=np.float64)
        if root.ndim != 1 or not np.isfinite(root).all() or phase not in (0, 3) or quota or temperature:
            raise ValueError("Invalid public root")
    if choice != -1 and (root is None or not 0 <= choice < 2**31):
        raise ValueError("Invalid forced choice")
    if (
        jobs.ndim != 2
        or not len(jobs)
        or jobs.shape[1] != 2
        or not set(jobs[:, 0]) <= ROOMS.keys()
        or not 1 <= workers <= 64
        or not 0 <= quota <= 256
        or temperature < 0
        or weights.dtype != np.float32
        or not weights.flags.c_contiguous
        or weights.ndim != 1
    ):
        raise ValueError("Invalid arena arguments")
    stats = np.zeros((len(jobs), STATS), np.int32)
    scores = np.zeros((len(jobs), 3), np.float64)
    data = np.zeros((len(jobs), quota, LIMIT + 1, WIDTH), np.float32) if quota else None
    error = ct.create_string_buffer(512)
    if library().arena_batch(
        weights.ctypes.data,
        weights.size,
        jobs.ctypes.data,
        len(jobs),
        workers,
        key,
        temperature,
        gain,
        quota,
        data.ctypes.data if quota else None,
        stats.ctypes.data,
        scores.ctypes.data,
        error,
        int(reorder),
        config.ctypes.data if config is not None else None,
        root.ctypes.data if root is not None else None,
        0 if root is None else root.size,
        phase,
        choice,
    ):
        raise RuntimeError(error.value.decode(errors="replace") or "Native arena error")
    return stats, scores, data


def draw_features(view, samples):
    """Return public sample statistics by discard mask, without selecting one."""
    view = np.ascontiguousarray(view, dtype=np.float64)
    if view.ndim != 1 or not np.isfinite(view).all() or not 1 <= samples <= 512:
        raise ValueError("Invalid draw observation")
    out = np.empty((1 << 11, 10), np.float32)
    n = library().arena_draw_features(view.ctypes.data, view.size, samples, out.ctypes.data, len(out))
    if n < 0 or n > len(out) or not np.isfinite(out[:n]).all():
        raise RuntimeError("Invalid native draw features")
    return out[:n]


def decide(weights, view, phase, *, gain=1.0, trace=None, capacity=None, search=None, projection=None):
    config = search_config(search)
    if (
        weights.dtype != np.float32
        or not weights.flags.c_contiguous
        or weights.ndim != 1
        or view.dtype != np.float64
        or not view.flags.c_contiguous
        or view.ndim != 1
        or phase not in range(4)
    ):
        raise ValueError("Invalid ranking arguments")
    if trace is not None and not (
        trace.dtype == np.float32
        and trace.shape == (LIMIT + 1, WIDTH)
        and trace.flags.c_contiguous
        and trace.flags.writeable
    ):
        raise ValueError("Invalid decision trace")
    if capacity is None:
        # A 13-card hand permits 4,758 distinct play/discard decisions.
        capacity = 8192 if phase >= 2 else 128
    if projection is not None:
        if (
            projection.dtype != np.float32
            or projection.shape != (MAX_ACTIONS, 8)
            or not projection.flags.c_contiguous
            or not projection.flags.writeable
        ):
            raise ValueError("Invalid rollout feature buffer")
        projection.fill(0)
    out = np.empty((max(capacity, MAX_ACTIONS), 10), np.float64)
    n = library().arena_decide(
        weights.ctypes.data,
        weights.size,
        view.ctypes.data,
        len(view),
        phase,
        gain,
        out.ctypes.data,
        len(out),
        trace.ctypes.data if trace is not None else None,
        config.ctypes.data if config is not None else None,
        projection.ctypes.data if projection is not None else None,
    )
    if not 1 <= n <= len(out) or not np.isfinite(out[:n]).all():
        raise RuntimeError("Invalid v3 decision")
    return out[:n]
