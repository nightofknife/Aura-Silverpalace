"""Material task adapter for the private desktop worker."""
from contextlib import closing
import json

from packages.aura_core.scheduler.operation_scope import current_operation_scope
from plans.silver_city.src.services import material_collection as collection
from plans.silver_city.src.services.bridge_adapter_service import SilverCityBridgeAdapter
from desktop import training, route_map


STAGES = {"preview": "仅检查，未执行采集", "start": "开始采集", "planning": "规划路线",
          "walking": "前往采集点", "grabbing": "抓取高处材料", "checked": "已核对背包", "credited": "背包数量已更新",
          "finished": "采集已结束", "interrupted": "采集已中断"}
REASONS = {"navigation_no_route": "暂无可行路线", "no_visible_stance": "找不到无遮挡站位",
           "prediction_deferred": "先尝试其他点，仍有缺口再复查",
           "no_contact_stance": "无法走近", "no_surface": "缺少落脚点",
           "navigation_traffic_blocked": "路线被挡", "blocked_stance": "采集站位被占用", "movement_stalled": "移动受阻",
           "arrival_occluded": "到站后视线被挡", "no_pickup": "未确认入包",
           "contact_pending": "等待入包", "picked": "已入包", "quota_reached": "已达标"}


def verify():
    """Check packaged anchors and mesh identity without querying the game."""
    from plans.silver_city.src.services.material_grab import MAX_RANGE_CM, aim_point
    from plans.silver_city.src.services.material_index import index
    from plans.silver_city.src.services.material_sand_sites import read_table
    from plans.silver_city.src.services.navigation_planner import DEFAULT_PC_NAVIGATION

    info = json.loads((DEFAULT_PC_NAVIGATION / "navigation-index.json").read_bytes())
    points = collection.catalog()
    expected = {(p.id, p.item, *p.xyz) for p in points}
    with index(info) as data:
        anchors = data["points"].tolist()
        reach = data["range_cm"].item()
    if reach != MAX_RANGE_CM or len(anchors) != len(expected) or set(map(tuple, anchors)) != expected:
        raise ValueError("采集点与步行地图的视线数据不匹配。")
    # Two live contact-only snails are absent from the visibility mesh.
    # They still need rows in the stance table, like every other pickup.
    sand = [p for p in points if p.item == collection.SAND]
    remaining = collection.selected_points({item: 0 for item in collection.NAMES if item != collection.SAND})
    for other, label, group in ((False, "白砂", sand), (True, "其他材料", remaining)):
        sites = read_table(info, other=other)
        catalog = {p.id: p for p in group}
        if sites.keys() != catalog.keys() or any(
                sites[key].item != p.item or sites[key].xyz != p.xyz or sites[key].aim != aim_point(p)
                for key, p in catalog.items()):
            raise ValueError(f"{label}站位表与材料、采集点或瞄准位置不匹配。")
        # An individual pickup can have no verified stance on this mesh.
        if not any(site.stands for site in sites.values()):
            raise ValueError(f"{label}站位表没有可用站位。")
    return len(points)


def _checkpoint():
    scope = current_operation_scope()
    if scope:
        scope.checkpoint()


def _row(data, preview):
    row = {key: data[key] for key in ("target", "initial", "current", "gained", "available", "shortage", "complete")}
    row.update({k: len(data[k]) for k in ("remaining", "unknown", "locked")})
    row["unrouted"] = len(data.get("unrouted", ()))
    if preview:
        parts = [f"背包 {row['current']} 个", f"可采 {row['available']} 处"]
    elif row["target"]:
        parts = [f"新增 {row['gained']}/{row['target']} 个"]
        if row["shortage"]:
            parts.append(f"还差 {row['shortage']} 个")
            row["complete"] = False
    else:
        parts = [f"新增 {row['gained']} 个"]
        if row["remaining"]:
            parts.append(f"剩余 {row['remaining']} 处")
        if row["unrouted"]:
            parts.append(f"其中 {row['unrouted']} 处暂无路线")
        if row["remaining"] or row["unknown"] or row["locked"]:
            row["complete"] = False
        parts.append("已清采" if row["complete"] else "尚未清采")
    if preview or not row["target"]:
        for key, title in (("unknown", "待确认"), ("locked", "未解锁")):
            if row[key]:
                parts.append(f"{title} {row[key]} 处")
    return dict(row, summary="，".join(parts))


class Run:
    """Keep a per-request copy of confirmed counts through cancellation and cleanup."""
    def __init__(self, send, *, map_enabled=False):
        self.send = send
        self.route = route_map.RouteStream(send) if map_enabled else None
        self.preview = False
        self.targets = {}
        self.last = {}

    def snapshot(self, report):
        rows = {field: _row(report["materials"][collection.NAMES[item]], self.preview)
                for field, item in collection.FIELDS.items() if item in self.targets}
        stage = report["stage"]
        complete = bool(rows) and report["complete"] is True and all(r["complete"] for r in rows.values())
        heading = STAGES.get(stage, "收集材料")
        if stage == "predicting":
            heading = f"正在验证第 {report['prediction']} 条候选路线"
        if stage == "finished":
            heading = "采集已达标" if complete else "采集未达标"
        item, reason = report.get("item"), report.get("reason")
        if reason in REASONS:
            heading += " · " + REASONS[reason]
        self.last = dict(complete=complete, preview=self.preview, stage=stage, materials=rows,
                         item=item, point_id=report.get("point_id"), reason=reason)
        if report.get("timing_file"):
            self.last["timing_file"] = report["timing_file"]
        if self.route is not None and not self.preview:
            self.last["map"] = self.route.observe(report)
            self.last["material_key"] = next((k for k,v in collection.FIELDS.items() if v==item), "")
        return self.display(heading, item)

    def display(self, heading, active=None):
        rows = self.last.get("materials", {})
        summaries = [f"{collection.NAMES[collection.FIELDS[key]]} {r['summary']}" for key, r in rows.items()
                     if active is None or collection.FIELDS[key] == active]
        return dict(self.last, message="  ·  ".join([heading, *summaries]))

    def progress(self, report):
        self.send("progress", **self.snapshot(report))
        _checkpoint()

    def interrupted(self, message, detail=None):
        if self.targets and isinstance(detail, dict) and isinstance(detail.get("progress"), dict):
            try:
                self.snapshot(detail["progress"])
            except (KeyError, TypeError, ValueError):
                # A partial error payload must not erase earlier confirmed counts.
                pass
        return dict(self.display(message), materials=self.last.get("materials", {}), preview=self.preview,
                    complete=False, stage="interrupted")

    def execute(self, cfg, pid, args):
        self.preview = args["preview"]
        self.targets = collection.select_targets(args)
        _checkpoint()
        with closing(SilverCityBridgeAdapter().open_session(cfg)) as session:
            target = session.target
            if type(pid) is not int or pid <= 0 or target.binding.pid != pid:
                raise RuntimeError("游戏进程已变化，请重新检查连接。")
            _checkpoint()
            if self.preview:
                report = collection.inspect_materials(session, self.targets)
            else:
                options = {"on_map": self.route} if self.route else {}
                report = collection.collect(session, self.targets, node=training.node_binary(),
                                            on_progress=self.progress, **options)
            result = self.snapshot(report)
            _checkpoint()
            return result
