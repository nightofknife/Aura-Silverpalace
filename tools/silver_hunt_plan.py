"""Read a stationary overworld snapshot and plan a patrol approach without sending input."""
from __future__ import annotations

import argparse
import json
from math import dist
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from plans.silver_city.src.services import hunt_alert, hunt_status, hunt_tracking
from plans.silver_city.src.services.fixed_walker import FixedWalker
from plans.silver_city.src.services.navigation_planner import FastestPlanner


def current(pid, host_pid):
    from plans.silver_city.src.services.public_host import PublicHost

    with PublicHost(pid, host_pid) as host:
        _, (scene, player) = host.read("scene.get", "player.get")
        if (scene["map"] != "SP_OW_Main" or scene["in_combat"] or scene["paused"]
                or not player["grounded"]):
            raise ValueError("请先回到大世界并停稳")
        frame = hunt_status.snapshot(pid, hunt_status.catalog())
        if dist(player["center_cm"], frame["player_cm"]) > 5:
            raise ValueError("角色在采样期间移动")
        frame["feet_cm"] = player["feet_cm"]
        return frame


def clearance(corners, actors):
    """Horizontal distance to observed centres on the same floor, along the route polyline."""
    result = {}
    for actor in actors:
        x, y, z = actor["xyz_cm"]
        gaps = []
        for a, b in zip(corners, corners[1:]):
            dx, dy = b[0]-a[0], b[1]-a[1]
            t = max(0., min(1., ((x-a[0])*dx + (y-a[1])*dy) / max(dx*dx + dy*dy, 1e-9)))
            if abs(a[2] + t*(b[2]-a[2]) + 96 - z) <= 150:
                gaps.append(dist((x, y), (a[0]+dx*t, a[1]+dy*t)))
        if gaps:
            result[actor["id"]] = round(min(gaps), 2)
    return result


def preview(nav, frame, cluster, monster=None):
    target = hunt_tracking.acquire(frame, cluster, monster)
    if not target:
        raise ValueError("无法确认怪组在场")
    actor = hunt_alert.facing(frame, target)
    if actor is None:
        raise ValueError("缺少实时朝向或有效警戒配置")
    origin = frame["feet_cm"]
    goal = hunt_alert.plan(nav, origin, actor, lambda: None, others=frame["actors"])
    if goal is None:
        raise ValueError("没有通过同层及步行路径检查的落脚点")
    route = nav.plan(origin, goal, capabilities=[], max_transfers=0, rolling_walk=True, grounded=True)
    if route["status"] != "ok" or len(route["segments"]) != 1:
        raise ValueError("落脚点没有通过完整路线预测")
    path = route["segments"][0]
    if path["motion"]["status"] != "reached":
        raise ValueError("未确认停车")
    return dict(sample_time=frame["at"], cluster=cluster, actor=actor, feet_cm=origin,
                goal_cm=goal, geometry=hunt_alert.geometry(actor, (*goal[:2], goal[2]+96)),
                clearance_cm=clearance(path["corners_cm"], frame["actors"]),
                length_cm=path["length_cm"], seconds=route["estimated_seconds"],
                corners_cm=path["corners_cm"], mesh=route["mesh_revision"])


def main():
    p = argparse.ArgumentParser(description="只读规划警戒区内的目标站位，不移动角色")
    p.add_argument("--cluster", type=int, required=True)
    p.add_argument("--monster", type=int)
    p.add_argument("--snapshot", type=Path, help="离线读取含 feet_cm 的快照")
    p.add_argument("--pid", type=int)
    p.add_argument("--host-pid", type=int)
    p.add_argument("--out", type=Path)
    args = p.parse_args()
    if args.cluster not in hunt_status.catalog():
        p.error("未知怪组")
    with FastestPlanner(actor=FixedWalker(), rollout_workers=0) as nav:
        if args.snapshot:
            frame = json.loads(args.snapshot.read_text("utf8"))
            frame = frame.get("snapshot", frame)
            if "feet_cm" not in frame:
                p.error("离线规划需要含 feet_cm 的定位快照")
        else:
            from plans.silver_city.src.services.combat.live import _host_pid
            from plans.silver_city.src.services.tab_hook_backend import find_game_pids

            ids = [i for i in find_game_pids() if args.pid is None or i == args.pid]
            if len(ids) != 1:
                p.error("需要唯一游戏进程")
            frame = current(ids[0], args.host_pid or _host_pid())
        result = preview(nav, frame, args.cluster, args.monster)
    if args.out:
        args.out.parent.mkdir(exist_ok=True, parents=True)
        args.out.write_text(json.dumps(dict(snapshot=frame, plan=result), ensure_ascii=False, indent=2),
                            encoding="utf8")
    print(json.dumps({k: v for k, v in result.items() if k != "corners_cm"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
