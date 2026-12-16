"""Offline runner. All outputs stay on this machine."""

import argparse
import json
from pathlib import Path

from ._native import ROOT
from .catalog import Catalog, Settings
from .dashboard import export_html
from .engine import MotionEnv
from .experiments import benchmark, examples
from .trajectory import SCENARIOS, compare, read_csv, save_csv, timeline

OUT = ROOT / "dist/silver_city/motion-v0.1"


def main():
    parser = argparse.ArgumentParser(description="平地移动与镜头仿真 v0.1")
    parser.add_argument("--data", type=Path, help="本地 PC 运动配置目录")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="列出可用角色和场景")
    simulate = commands.add_parser("run", help="按动作序列导出逐帧 CSV")
    simulate.add_argument("--character", default="Munin")
    group = simulate.add_mutually_exclusive_group()
    group.add_argument("--case", choices=list(SCENARIOS), default="straight")
    group.add_argument(
        "--sequence", type=Path, help="JSON 数组，每段为 [按键,秒,步态,水平转角,俯仰转角]"
    )
    simulate.add_argument("--hz", type=int, default=60)
    simulate.add_argument("--out", type=Path, default=OUT / "trajectory.csv")
    evaluate = commands.add_parser("compare", help="用实测轨迹首帧与输入进行开环对照")
    evaluate.add_argument("recording", type=Path)
    evaluate.add_argument("--out", type=Path, default=OUT / "comparison")
    for cmd in (simulate, evaluate):
        cmd.add_argument("--friction-factor", type=float, default=2.0)
        cmd.add_argument("--no-assist", action="store_true")
    demo = commands.add_parser("demo", help="全部角色跑六组场景并导出六位角色的回放")
    demo.add_argument("--out", type=Path, default=OUT)
    preview = commands.add_parser("web", help="生成单文件离线调试器")
    preview.add_argument("--out", type=Path, default=OUT / "index.html")
    speed = commands.add_parser("bench", help="单线程批量物理更新吞吐测试")
    speed.add_argument("--count", type=int, default=256)
    speed.add_argument("--frames", type=int, default=600)
    speed.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args()
    db = Catalog(args.data)
    if args.command == "list":
        for pid, name in db.names.items():
            speeds = [f"{m.speed / 100:.3f}" for m in db.config(pid).modes]
            print(pid, name, *speeds, "m/s")
        for key, s in SCENARIOS.items():
            print(key, s["title"])
    elif args.command == "demo":
        examples(args.out, db)
    elif args.command == "web":
        print(export_html(args.out, db))
    elif args.command == "bench":
        print(json.dumps(benchmark(args.count, args.frames, args.repeats, catalog=db), indent=2))
    else:
        settings = Settings(friction_factor=args.friction_factor, assist=not args.no_assist)
        if args.command == "run":
            env = MotionEnv(args.character, hz=args.hz, catalog=db, settings=settings)
            segments = (
                json.loads(args.sequence.read_text(encoding="utf-8-sig"))
                if args.sequence
                else SCENARIOS[args.case]["segments"]
            )
            save_csv(args.out, timeline(env, segments))
            print(env.character, env.state.position, "cm", args.out)
        if args.command == "compare":
            recording = read_csv(args.recording)
            env = MotionEnv(recording[0]["character"], catalog=db, settings=settings)
            target = args.out / "predicted.csv"
            if target.resolve() == args.recording.resolve():
                parser.error("对照结果不能覆盖输入轨迹")
            frames, statistics = compare(recording, env)
            save_csv(target, frames)
            result = json.dumps(statistics, indent=2)
            (args.out / "errors.json").write_text(result, encoding="utf8")
            print(result)


if __name__ == "__main__":
    main()
