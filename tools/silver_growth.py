"""Local bridge character planner. Only the execute mode spends resources."""
import argparse
import json
from pathlib import Path
import sys

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.aura_base.src.platform.runtime_config import resolve_runtime_config
from plans.silver_city.src.services.growth.service import MODES, run_growth


def display(report):
    if "message" in report:
        print(report["message"])
        return
    print(f"最高危情等级 {report['world']}")
    if "roles" in report:
        for role in report["roles"]:
            print("{id}  {name}  Lv.{level}/{cap}  经验 {xp}/{next_xp}  突破 {stage}  单独最高 {standalone_max}".format(**role))
        print("已存计划", report["saved"])
        if report["pending"]:
            print("待核实消耗", report["pending"])
        for k, n in report["inventory"].items():
            print(k, report["items"][k], n)
        return
    reasons = dict(complete="已可达", materials="突破材料或盎司不足", currency="盎司不足",
                   experience="阅历不足", book_size="现有书会超目标等级", world_level="危情等级不足")
    for row in report["goals"]:
        print("#{priority} {id} {name} Lv.{level} → {target}  单独最高 {standalone_max}  分配后 {reachable}"
              .format(**row), reasons[row["reason"]])
    print("总阅历需求", report["required"]["xp"], "持有", report["available_xp"], "缺口", report["missing"]["xp"])
    for key, n in report["required"]["items"].items():
        print(key, report["items"][key], "需求", n, "持有", report["inventory"][key],
              "缺口", report["missing"]["items"].get(key, 0))
    if "previewed" in report:
        print("已核对首步预览，无消耗")
    if report["mode"] in ("save", "execute"):
        print("计划已保存，已执行", len(report["completed"]), "步")
        if report.get("purchases"):
            print("古董币花费", report["coins_spent"], "空闲行程花费", report["stamina_spent"])
            for purchase in report["purchases"]:
                print(purchase["status"], purchase["reason"], purchase["gained"])


def main():
    parser = argparse.ArgumentParser(description="白银之城角色养成，目标按顺序分配现有资源")
    parser.add_argument("mode", choices=MODES, nargs="?", default="inspect",
                        help="inspect 查询，plan 规划，save 保存，preview 验证首步，execute 实际消耗，reconcile 人工核对后解锁")
    parser.add_argument("goals", nargs="*", help="角色ID=目标等级，可重复指定不同角色")
    parser.add_argument("--json", action="store_true", help="输出完整机器可读结果")
    parser.add_argument("--max-coins", type=int, default=0, help="购买材料的古董币预算，默认禁用")
    parser.add_argument("--max-stamina", type=int, default=0, help="补币空闲行程上限，默认不开局")
    parser.add_argument("--coin-source", choices=("auto", "coffee", "red_vine"), default="auto")
    args = parser.parse_args()
    cfg = resolve_runtime_config(yaml.safe_load((ROOT / "plans/silver_city/config.yaml").read_text("utf8")))

    def notify(step):
        print(step.before.name, step.kind, step.spend, file=sys.stderr, flush=True)

    try:
        result = run_growth(cfg, args.mode, " ".join(args.goals), notify=notify, max_coins=args.max_coins,
                            max_stamina=args.max_stamina, coin_source=args.coin_source)
    except (ValueError, KeyError, OSError, TargetRuntimeError) as exc:
        parser.exit(1, f"养成暂停，核对游戏状态后再继续。{exc}\n")
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        display(result)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    main()
