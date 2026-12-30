"""Return the highest-ranked statically verified ground route, without driving a character."""
from time import perf_counter


def resolve(planner, request):
    """The native solver checks geometry and height before counting a winner.

    Ask for one result. Call planner.plan directly to inspect other candidates.
    Trajectory replay belongs to offline tests and never changes the selection.
    """
    start = perf_counter()
    query = planner.plan(**request, limit=1)
    candidates = query.pop("candidates")
    query["core_s"] = query["wall_s"]
    if query["status"] == "ok":
        if not candidates:
            raise RuntimeError("An empty successful plan is invalid")
        chosen = candidates[0]
        walk = chosen["walk"]
        metrics = chosen["metrics"]
        query.update(
            selected=chosen,
            estimated_seconds=metrics["estimate_s"],
            cost_model="native_estimate",
            segments=[dict(kind="walk", corners_cm=walk["points"], corridor=chosen["corridor"],
                           length_cm=metrics["length_cm"], heights_cm=walk["heights"])],
        )
    query["wall_s"] = perf_counter() - start
    return query
