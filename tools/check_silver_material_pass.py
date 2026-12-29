"""Offline regression for the recorded V9 mistletoe approaches. No game or bridge."""
import argparse
import json
from math import dist, hypot
from pathlib import Path
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plans.silver_city.src.services.fixed_walker import FixedWalker
from plans.silver_city.src.services.local_path import LocalPlanner
from plans.silver_city.src.services.material_collection import catalog
from plans.silver_city.src.services.material_pass import CONTACT_CM, Pickup, _prepare
from plans.silver_city.src.services.material_pass_path import ProfiledPass, pass_validator
from plans.silver_city.src.services.material_sand_sites import HEIGHT_CM, read_table
from plans.silver_city.src.services.navigation_planner import FastestPlanner
from plans.silver_city.src.services.navigation_time import MotionScorer


# The first five groups failed on the original live run. Also exercise a new
# approach and an unobstructed pair. Each row is an independent static scene.
CASES = [
    ((96430.214955, 42291.61557, 33468.410325), (1110037, 1110036, 1110027, 1110026)),
    ((96565.05381, 43275.99147, 33512.192074), (1110036, 1110027, 1110026)),
    ((96283.537128, 43571.490559, 33522.133288), (1110027, 1110026)),
    ((102287.063537, 42288.581306, 33348.064767), (1110031, 1110030, 1110029)),
    ((100920.701972, 41347.87349, 33348.064767), (1110030, 1110029)),
    ((108643.371938, 40433.124521, 33614.542064), (1104002, 1104006)),
    ((108643.774414, 39938.412476, 33614.99939), (1104107, 1104010)),
]
SCENARIOS = [(94.182952, (.05,)), (-90., (.045,.065,.04)), (0., (.05,)), (175., (.065,.04,.045))]


def replay(nav, scorer, origin, group, region, yaw, intervals):
    heading = dict(camera_yaw=yaw, camera_pitch=-10., character_yaw=yaw, gait="Run")
    started = perf_counter()
    prepared = _prepare(nav, origin, group, region, lambda: None, heading=heading)
    result = dict(ids=[p.point.id for p in group], yaw=yaw, intervals=intervals,
                  planning_s=round(perf_counter()-started, 4), ok=False)
    if not prepared or prepared[2] != group:
        return dict(result, status="not_combined")
    _, path, _ = prepared
    local = LocalPlanner(path, actor=nav.actor, character=nav.character, surfaces=nav.surfaces)
    validate = pass_validator(nav, path, region)
    samples = []
    checked = 0
    last_check = -1000.
    clear = True

    def tick(controller, elapsed, feet, state):
        nonlocal checked, last_check, clear
        released = controller.release is not None
        samples.append((elapsed, feet, hypot(state.vx, state.vy), released))
        if released:
            return True
        if elapsed-last_check >= 99.999:
            last_check = elapsed
            checked += 1
            player = dict(feet_cm=feet, velocity_cm_s=(state.vx,state.vy,0.), yaw_deg=state.character_yaw)
            progress = (controller.line.station,controller.line.previous) if controller.line else None
            scene = dict(player=player, game_s=elapsed/1000)
            decision = local.plan(scene, validate, origin=progress, vehicles=[])
            decision = local.verified(decision, player, validate, [], elapsed=.01)
            clear = decision.mode == "direct" and decision.window is not None
            if clear:
                controller.local_window = decision.window
        return clear

    motion = scorer.replay(path, (yaw,-10.,yaw,0.,0.,"Run"), intervals=intervals, traffic=tick)
    # Check the simulated footsteps and the entire final coast, not just
    # the reference polyline. Share the boundary sample across windows.
    trace = motion.pop("trace")
    feet = [path.points_cm[0], *[trace[i:i+3] for i in range(0,len(trace),3)]]
    ground_ok = len(feet)>1
    for i in range(0,len(feet)-1,160):
        row = nav.ground_trace(path.revision, feet[i:i+161])
        if row.get("status") != "ok" or row.get("route_revision") != path.revision:
            ground_ok = False
            break
    near = []
    for pick in group:
        gap, t, speed, released = min(
            (dist((*p[:2],p[2]+HEIGHT_CM/2),pick.point.xyz),t,speed,released)
            for t,p,speed,released in samples)
        near.append(dict(id=pick.point.id, ms=round(t,1), center_cm=round(gap,2),
                         speed_cm_s=round(speed,2), released=released))
    moving = False
    stops = releases = 0
    last = False
    for _, _, speed, released in samples:
        if moving and speed<2 and not released:
            stops += 1
        if released and not last:
            releases += 1
        last = released
        moving = speed>=2
    ok = (motion["status"]=="reached" and ground_ok and stops==0 and releases==1
          and all(r["center_cm"]<=CONTACT_CM for r in near)
          and all(not a["released"] and a["speed_cm_s"]>2 and a["ms"]<b["ms"]
                  for a,b in zip(near,near[1:])))
    return dict(result, **motion, ground_ok=ground_ok, checks=checked, contacts=near,
                stops_before_release=stops, releases=releases, ok=ok,
                method="profiled" if isinstance(path,ProfiledPass) else "direct")


def main():
    parser = argparse.ArgumentParser(description="用 V9 地图和正式行走控制器离线复查连续采集，不操作游戏。")
    parser.add_argument("--angles", action="store_true", help="每组复查四种起始朝向和控制间隔组合")
    args = parser.parse_args()
    points = {p.id:p for p in catalog()}
    success = True
    with FastestPlanner(actor=FixedWalker(),rollout_workers=0) as nav:
        sites = read_table(nav.info,other=True)
        scorer = MotionScorer(nav.actor,character=nav.character)
        for origin, ids in CASES:
            group = tuple(Pickup(points[k],sites[k].stands[0].feet) for k in ids)
            region = sites[ids[0]].stands[0].region
            for yaw, intervals in (SCENARIOS if args.angles else SCENARIOS[:1]):
                result = replay(nav,scorer,origin,group,region,yaw,intervals)
                print(json.dumps(result,allow_nan=False),flush=True)
                success &= result["ok"]
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
