"""Select and settle nearby material hunts, including accidental encounters on the route."""
from collections import Counter


def _groups(frame):
    return {r["cluster"]: r for r in frame["clusters"]}


def _cooldown(frame):
    return {r["cluster"] for r in frame["clusters"] if r["cd"]}


def run_series(atlas, candidates, count, *, scan, engage, on_result=None):
    """Run a bounded same-reward series. No second combat watcher.

    scan() supplies an overworld snapshot with bag counts, including after
    settlement. engage(key) runs track_cluster(fight=True) and returns its
    report and the monster type IDs (one per unique combat UID).
    """
    keys = set(candidates)
    if type(count) is not int or not 1 <= count <= len(keys):
        raise ValueError("无效的目标组数")
    if (any(k not in atlas or atlas[k]["world"] != 100 or atlas[k]["refresh"] != 3002
            or atlas[k]["reward"] not in range(34, 39) for k in keys)
            or len({atlas[k]["reward"] for k in keys}) != 1):
        raise ValueError("需指定同一材料系的普通巡逻组")
    done, skipped = set(), set()
    receipts = []
    while len(done) < count:
        before = scan()
        rows = _groups(before)
        available = [k for k in keys - done - skipped if rows[k]["state"] == "现场有怪"
                     and not rows[k]["cd"] and rows[k]["distance_m"] is not None]
        if not available:
            return dict(reason="no_visible_target", receipts=receipts)
        planned = min(available, key=lambda k: (rows[k]["distance_m"], k))
        report, enemies = engage(planned)
        fight = report.get("combat")
        if fight is None and report["reason"] in ("unreachable", "unconfirmed", "cooldown", "lost", "no_encounter"):
            skipped.add(planned)
            continue
        if (not fight or report["reason"] != "combat" or fight.get("reason") != "outside_fight"
                or fight.get("seen") is not True or fight.get("released") is not True):
            return dict(reason="unconfirmed_exit", receipts=receipts)
        after = scan()
        changed = _cooldown(after) - _cooldown(before)
        if len(changed) != 1 or not changed <= keys - done:
            return dict(reason="ambiguous_encounter", receipts=receipts)
        actual = next(iter(changed))
        final = _groups(after)[actual]
        if (rows[actual]["state"] != "现场有怪" or final["state"] != "冷却中"
                or final["counts"][0] != 0 or not enemies
                or Counter(enemies) != Counter(atlas[actual]["roster"])):
            return dict(reason="unconfirmed_group", receipts=receipts)
        gain = [b - a for a, b in zip(before["bag"], after["bag"], strict=True)]
        receipt = dict(planned=planned, actual=actual, gain=gain, enemies=list(enemies))
        receipts.append(receipt)
        done.add(actual)
        if on_result:
            on_result(dict(receipt))
    return dict(reason="complete", receipts=receipts)
