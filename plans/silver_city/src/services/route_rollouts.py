"""Optional CPU parallelism for long PC route predictions.

Workers have independent controller state. Only the parent has a connection
to the navigation worker and validates every trajectory on the current map.
"""
from __future__ import annotations

import os
import sys

_scorer = None


def _initialize(actor, character):
    from .navigation_time import MotionScorer

    global _scorer
    _scorer = MotionScorer(actor, character=character)


def _predict(path, pose, device, rolling=False):
    cuts = []
    result = _scorer._roll(path, pose, device, probes=cuts, rolling=rolling)
    return result, cuts


def checked_result(prediction, index, check):
    """Replay the original collision checkpoints, including failed predictions."""
    result, cuts = prediction
    if check:
        offset = 0
        for tick, end in cuts:
            if not check(index, result["trace"][offset:end]):
                return dict(status="blocked", ticks=tick)
            offset = end
    return result


def open_workers(actor, character, count):
    # Do not run the embedding application's main entry point in a child.
    # A packaging without loky or an already parallel caller can stay serial.
    if not count or getattr(sys, "frozen", False) or os.environ.get("SILVER_ROLLOUT_WORKER"):
        return None
    try:
        from joblib.externals.loky import ProcessPoolExecutor
    except ImportError:
        return None
    pool = None
    try:
        pool = ProcessPoolExecutor(
            max_workers=count,
            initializer=_initialize,
            initargs=(actor, character),
            env={"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "SILVER_ROLLOUT_WORKER": "1"},
            timeout=180,
        )
        # Load model tables while the navigation mesh is being opened.
        for _ in range(count):
            pool.submit(os.getpid)
        return pool
    except (OSError, RuntimeError, ValueError):
        if pool is not None:
            pool.shutdown(wait=True, kill_workers=True)
        return None


def submit_walks(pool, jobs):
    """Longest first. Skip process overhead for a single pending walk or a tiny turn."""
    if pool is None or len(jobs) < 2:
        return {}
    from math import dist

    def length(item):
        pts = item[1][0].points_cm
        return sum(dist(a, b) for a, b in zip(pts, pts[1:]))

    order = sorted(jobs.items(), key=length, reverse=True)
    if length(order[0]) < 1000:
        return {}
    return {key: pool.submit(_predict, *args) for key, args in order}
