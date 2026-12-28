"""Single read-only overworld snapshot. No movement, battle queries or server requests."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from plans.silver_city.src.services.hunt_status import catalog, decode, query, snapshot

__all__ = ("catalog", "decode", "query", "snapshot", "display", "main")


def display(result, atlas, clusters=None, monster=None):
    from plans.silver_city.src.services import hunt_alert

    print(result["at"], dict(Counter(x["state"] for x in result["clusters"])))
    for row in result["clusters"]:
        key = row["cluster"]
        if clusters and key not in clusters:
            continue
        if monster is not None and monster not in atlas[key]["roster"]:
            continue
        if not clusters and monster is None and row["state"] not in ("现场有怪", "冷却中", "信号冲突"):
            continue
        observed = row["observed"]
        status = row["state"]
        if monster is not None and status == "现场有怪" and monster not in observed:
            status = "同组有怪，指定类型未确认"
        print(key, row["zone"], row["material"], status,
              "现场编号", ",".join(map(str, observed)) or "未确认", "配置名单", row["names"])
        for actor in result.get("actors", []):
            if actor["id"] not in row["matched"] or monster is not None and actor["monster"] != monster:
                continue
            if "yaw_deg" not in actor and "alert_value" not in actor:
                continue
            profile = hunt_alert.profile(key, actor["monster"])
            limits = (f'{profile["AlertRange"]:g} cm / {profile["AlertAngle"]:g}°'
                      if profile else "未知")
            print("  实体", actor["id"], "朝向", actor.get("yaw_deg", "未知"),
                  "警戒值", actor.get("alert_value", "未知"), "警戒配置", limits)


def main():
    from plans.silver_city.src.services.tab_hook_backend import find_game_pids

    parser = argparse.ArgumentParser(description="只读检查大世界怪组。默认列出现场有怪和冷却中的点。")
    parser.add_argument("--pid", type=int)
    parser.add_argument("--cluster", type=int, action="append", help="指定怪组编号，可重复")
    parser.add_argument("--monster", type=int, help="按怪物类型编号筛选，可与怪组编号同时使用")
    parser.add_argument("--out", type=Path, help="保存全量带时间的 JSON")
    args = parser.parse_args()
    atlas = catalog()
    if args.cluster and set(args.cluster) - atlas.keys():
        parser.error("未知怪组编号")
    if args.monster is not None and not any(
            args.monster in atlas[k]["roster"] for k in (args.cluster or atlas)):
        parser.error("指定范围的配置名单未收录该怪物类型")
    ids = [i for i in find_game_pids() if args.pid is None or i == args.pid]
    if len(ids) != 1:
        parser.error("请在与游戏权限相同的终端运行，多个客户端请指定 --pid")
    result = snapshot(ids[0], atlas)
    if args.out:
        args.out.parent.mkdir(exist_ok=True, parents=True)
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
    display(result, atlas, args.cluster, args.monster)


if __name__ == "__main__":
    main()
