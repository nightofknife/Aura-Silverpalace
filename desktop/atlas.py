"""Local maps. Keep account snapshots separate from the two immutable atlases."""
from collections import Counter, defaultdict
from datetime import datetime
import json
from pathlib import Path

from packages.aura_core.scheduler.operation_scope import current_operation_scope
from tools import silver_chests, silver_collections

NAMES = {"collections": "收集地图", "chests": "宝箱地图"}
PREFIX = '<script type="application/json" id="data">'


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c")


def static_data(data, key):
    result = {k: data[k] for k in ("bounds", "zoneXY")}
    rows = data["points"]
    if key == "collections":
        assert sum(p["layer"] in ("rumors", "pickups") for p in rows) == 3052
        assert sum(bool(p["focus"]) for p in rows) == 371
        result.update(collection=data["collection"], points=rows)
    else:
        points = [p for p in rows if p["layer"] == "treasures" or
                  (p["layer"] == "tasks" and p["kind"] == "觅闻锁箱")]
        assert Counter(p["source"] for p in points) == {"箱体": 416, "邮筒": 64, "任务标记": 31}
        result.update(points=points)
    if any("account_state" in r or "opened" in r or "collected" in r for r in result["points"]):
        raise ValueError("拒绝将个人进度加入静态地图。")
    return result


def load(path):
    head, tail = path.read_text("utf8").split(PREFIX, 1)
    raw, end = tail.split("</script>", 1)
    return head + PREFIX, json.loads(raw), "</script>" + end


def collections(pid, data):
    items = data["points"]
    pickups = sorted((p for p in items if p["layer"] == "pickups"), key=lambda p: p["id"])
    rumors = [p for p in items if p["layer"] == "rumors"]
    pts = pickups + rumors
    states, progress = silver_collections.capture(pid, pickups, rumors)
    silver_collections.annotate(pts, states, progress)
    return dict(total=len(pts), excluded=sum(p["collected"] is True for p in pts),
                remaining=sum(p["collected"] is not True for p in pts),
                unknown=sum(p["collected"] is None for p in pts))


def annotate_boxes(points, states, progress):
    """Without extracted sequence tables, require a one-to-one local denominator.

    The five static categories include mailboxes. A repeated size, an incomplete
    zone, a conflicting status or even one missing counter keeps candidates visible.
    """
    boxes = [p for p in points if p["source"] == "箱体"]
    def key(p):
        return p["block_id"], "邮筒" if p["source"] == "邮筒" else p["kind"]
    totals = Counter(key(p) for p in points if p["source"] in ("箱体", "邮筒"))
    sizes, live = defaultdict(Counter), defaultdict(list)
    for (zone, _), n in totals.items():
        sizes[zone][n] += 1
    for (zone, _), (done, total) in progress.items():
        if total > 0:
            live[zone].append((done, total))
    valid = {z for z in sizes if sizes[z] == Counter(n for _, n in live[z])}
    candidates = Counter(key(p) for p, s in zip(boxes, states, strict=True) if s == "3")
    uncertain = {key(p) for p, s in zip(boxes, states) if s not in "013"}
    for p, state in zip(boxes, states):
        k = key(p)
        z, n = k[0], totals[k]
        confirmed = (state == "3" and z in valid and sizes[z][n] == 1
                     and k not in uncertain and (candidates[k], n) in live[z])
        label = "已开" if confirmed else {"0": "未开·锁定", "1": "未开·已解锁"}.get(state, "未知")
        p.update(account_state=label, opened=None if label == "未知" else confirmed)
    opened = [p["id"] for p in boxes if p["opened"] is True]
    unknown = [p["id"] for p in boxes if p["opened"] is None]
    return dict(total=len(boxes), remaining=len(boxes)-len(opened), excluded=len(opened),
                counts=Counter(p["account_state"] for p in boxes), opened_ids=opened,
                unknown=len(unknown), unknown_ids=unknown)


def refresh(directory: Path, key, pid):
    title = NAMES[key]
    before, data, after = load(directory/"地图"/(title + ".html"))
    if key == "collections":
        snapshot = collections(pid, data)
    else:
        boxes = [p for p in data["points"] if p["source"] == "箱体"]
        snapshot = annotate_boxes(data["points"], *silver_chests.read_snapshot(pid, boxes))
    if snapshot["unknown"] == snapshot["total"]:
        raise ValueError("所有点位均无法核实，请确认当前角色已进入大世界。未更新地图。")
    snapshot["captured_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    data["snapshot"] = snapshot
    out = directory / "本地数据" / (title + "·当前进度.html")
    out.parent.mkdir(exist_ok=True)
    tmp = out.with_suffix(".tmp")
    try:
        tmp.write_text(before + encode(data) + after, encoding="utf8")
        scope = current_operation_scope()
        if scope:
            scope.checkpoint()
        tmp.replace(out)
    finally:
        tmp.unlink(missing_ok=True)
    return {k: snapshot[k] for k in ("total", "remaining", "excluded", "unknown", "captured_at")}
