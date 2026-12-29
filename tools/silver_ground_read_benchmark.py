"""Time live PC read-only sessions or summarize prior runs. Never acquires control."""
import argparse
from collections import defaultdict
import json
from math import dist
from pathlib import Path
import sys
from threading import Event, Thread
from time import monotonic, sleep

ROOT = Path(__file__).resolve().parents[1]


def quantiles(values):
    ordered = sorted(values)
    if not ordered:
        return []
    return [round(ordered[int((len(ordered)-1)*p)], 2) for p in (.5, .95, .99, 1.)]


def summarize(records):
    groups = defaultdict(list)
    for record in records:
        groups[record["mode"]].append(record)
    for mode, trials in groups.items():
        reads = [r[1] for trial in trials for r in trial["rows"]]
        traffic = [v for trial in trials for v in trial["other"]]
        # Never count teardown and session startup between trials as frame gaps.
        gaps = [b[0]+b[1]-a[0]-a[1] for trial in trials
                for a,b in zip(trial["rows"], trial["rows"][1:])]
        yield dict(mode=mode, trials=len(trials), motion=len(reads), traffic=len(traffic),
                   requests=len(reads)+(len(traffic) if mode == "separate" else 0),
                   read_ms=quantiles(reads), interval_ms=quantiles(gaps), traffic_ms=quantiles(traffic),
                   over_95_ms=sum(v > 95 for v in gaps), replaced=sum(t["skipped"] for t in trials),
                   invalid=sum(sum(t["invalid"].values()) for t in trials),
                   sequence_gaps=sum(t["seq_gap"] for t in trials))


def measure(game, host, mode, seconds):
    from plans.silver_city.src.services.public_host import PublicHost
    from plans.silver_city.src.services.public_traffic import PublicTrafficReader
    from plans.silver_city.src.services.public_ground_frames import GroundFrames
    from plans.silver_city.src.services.public_walk import HostMotionReader
    from plans.silver_city.src.services.drive_schedule import ObservationSlots

    motion, observer, sequences, errors = [], [], [], []
    stop = Event()

    def require_idle():
        status = owner.request("session.status", {})
        if (status.get("control_active") is not False or status.get("control_owned") is not False
                or status.get("held_actions") != [] or status.get("control_faulted") is not False):
            raise RuntimeError("请在没有移动控制任务时测量。")

    def observe():
        try:
            while not stop.is_set():
                started = monotonic()
                if frames is None:
                    scene = traffic.read()
                else:
                    packet = frames.take()
                    if packet is None:
                        return
                    started = packet[0]
                    scene = traffic.received(*packet)
                observer.append(round(1000*(monotonic()-started), 2))
                if scene.get("quality") in ("ready", "partial"):
                    sequences.append(scene["sample"]["public_seq"])
                if frames is None and not slots.wait(started):
                    return
        except Exception as exc:
            errors.append(exc)
            stop.set()

    with PublicHost(game, host) as owner, PublicTrafficReader(game,host,owner.epoch) as traffic:
        require_idle()
        if owner.info["schema_version"] != "2026-12-29.33":
            raise RuntimeError("合并读取对照仅验证了 .33 宿主。")
        frames = None if mode == "separate" else GroundFrames(traffic.host)
        slots = ObservationSlots(frames=frames)
        reader = HostMotionReader(owner)
        reader.ground_frames = frames
        _, (world, player) = owner.read("scene.get","player.get")
        feet = player["feet_cm"]
        if world["map"] != "SP_OW_Main" or world["in_combat"] or world["world_state"] not in (1,9):
            raise RuntimeError("需要静止的主世界。")
        worker = Thread(target=observe, name="GroundReadBenchmark")
        worker.start()
        try:
            begin = monotonic()
            while monotonic() < begin+seconds and not stop.is_set():
                start = monotonic()
                reader.prepare()
                pose, raw = reader.read()
                if raw["in_combat"] or dist(pose.feet,feet) >= 5 or raw["level"] != "SP_OW_Main":
                    raise RuntimeError("位置或场景已改变，停止测量。")
                end = monotonic()
                motion.append([round((start-begin)*1000,2), round((end-start)*1000,2),
                               bool(frames and frames.last_combined)])
                period = frames.read_period(50.) if mode=="early" else 50.
                wait = max(0.,period/1000-(end-start))
                if frames is None:
                    slots.offer(wait*1000)
                if wait:
                    sleep(wait)
        finally:
            stop.set()
            slots.close()
            worker.join()
        if errors:
            raise errors[0]
        require_idle()
        if owner.read("scene.get")[1][0]["world_state"] != world["world_state"]:
            raise RuntimeError("场景状态改变，停止测量。")
        return dict(mode=mode, world=world["world_state"], rows=motion, other=observer,
                    skipped=frames.skipped if frames else 0, invalid=dict(traffic.bad),
                    seq_gap=sum(b-a!=1 for a,b in zip(sequences,sequences[1:])))


def main():
    parser = argparse.ArgumentParser(description="对照公共宿主读取间隔，无任何游戏输入")
    parser.add_argument("log",type=Path,help="缺省读取已保存的对照记录")
    parser.add_argument("--measure",nargs=2,type=int,metavar=("GAME_PID","HOST_PID"))
    parser.add_argument("--seconds",type=int,choices=range(2,21),default=6)
    parser.add_argument("--fixed",action="store_true",help="合并读取维持每轮 50 毫秒")
    args = parser.parse_args()
    if args.measure:
        sys.path.insert(0,str(ROOT))
        alt = "shared" if args.fixed else "early"
        order = ["separate",alt,alt,"separate",alt,"separate","separate",alt]
        with args.log.open("x",encoding="utf8") as stream:
            for mode in order:
                result = measure(*args.measure,mode,args.seconds)
                print(json.dumps(result),file=stream,flush=True)
    records = [json.loads(line) for line in args.log.read_text("utf8").splitlines() if line.strip()]
    print("耗时数组按中位数、P95、P99、最大值排列，单位为毫秒。")
    for row in summarize(records):
        print(json.dumps(row,ensure_ascii=False))


if __name__=="__main__":
    main()
