"""Run each selected open training stage once. Always decline the new reward."""
import argparse
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from desktop.worker import config
from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services.bridge_adapter_service import SilverCityBridgeAdapter
from plans.silver_city.src.services.combat import SoloOptions
from plans.silver_city.src.services.daily_preparation import run_practice
from plans.silver_city.src.services.daily_preparation_query import TRAINING
from plans.silver_city.src.services.navigation_planner import FastestPlanner
from plans.silver_city.src.services.training_public import cmd, open_training


def available(text):
    """Require a complete snapshot. Never consume or abandon a pre-existing offer."""
    tag, energy, *rows = text.split("|")
    if tag != "energy" or not energy.isdecimal():
        raise ValueError("无法确认精力或游戏辅助设置。")
    stages = {}
    for row in rows:
        key, unlocked, pending = map(int, row.split(","))
        if key not in TRAINING or key in stages or unlocked not in (0,1) or pending < 0:
            raise ValueError("历练目录不一致。")
        stages[key] = "pending" if pending else "open" if unlocked else "locked"
    if stages.keys() != TRAINING.keys():
        raise ValueError("历练目录不完整。")
    return int(energy), stages


def run(groups, directory, host_pid=None, *, basic_ultimate_only=False):
    options = SoloOptions.basic_ultimate_only() if basic_ultimate_only else SoloOptions()
    with closing(SilverCityBridgeAdapter().open_session(config())) as session:
        with open_training(session, "practice", host_pid) as ui:
            energy, stages = available(ui.request(cmd("overview")))
            host_pid = ui.host.pid
        requested = list(dict.fromkeys(groups or TRAINING))
        todo = [g for g in requested if stages[g] == "open"]
        report = dict(energy_before=energy, stages=stages, basic_ultimate_only=basic_ultimate_only, results=[])
        directory.mkdir(parents=True, exist_ok=False)

        def save():
            (directory/"summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf8")

        save()
        print(f"可进入 {len(todo)} 关，开始时精力 {energy}，记录保存在 {directory}", flush=True)
        if not todo:
            return report
        with FastestPlanner(rollout_workers=0) as planner:
            for gid in todo:
                print(f"正在挑战 {TRAINING[gid].name}", flush=True)
                try:
                    result = run_practice(session, gid, planner=planner, host_pid=host_pid,
                                          trace=directory/f"{gid}.jsonl", options=options)
                except TargetRuntimeError as exc:
                    report["stopped"] = dict(group=gid, code=exc.code, detail=exc.detail)
                    save()
                    raise
                report["results"].append(result)
                save()
                if (result.get("declined") is not True or result.get("claimed") is not False
                        or result.get("energy_spent") != 0 or result["energy_after"] < result["energy_before"]):
                    raise RuntimeError("未确认本场放弃奖励且没有扣除精力，已停止。")
                print(f"{result['name']} 第 {result['difficulty']} 阶已放弃奖励，剩余 {result['energy_after']} 精力",
                      flush=True)
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="只实测本账号已开放的最高阶历练，每关一次。会主动放弃本次奖励。")
    select = parser.add_mutually_exclusive_group(required=True)
    select.add_argument("--group", action="append", type=int, choices=TRAINING, help="可重复指定关卡组编号")
    select.add_argument("--all-open", action="store_true", help="按目录顺序实测所有已开放且无待领奖励的关卡")
    parser.add_argument("--host-pid", type=int)
    parser.add_argument("--basic-ultimate-only", action="store_true",
                        help="只用普攻和 Q 进攻，禁用 E 和长按打断，保留防御，取消额外施法间隔")
    args = parser.parse_args()
    run(args.group, ROOT/"logs/silver_city/training"/datetime.now().strftime("trial-%Y%m%d-%H%M%S"),
        args.host_pid, basic_ultimate_only=args.basic_ultimate_only)
