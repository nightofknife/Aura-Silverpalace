"""Compare decisions on a recorded battle. Never opens the game or sends input."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plans.silver_city.src.services.combat.defense import DefenseOptions, DefensePolicy
from plans.silver_city.src.services.combat.query import parse_frame
from plans.silver_city.src.services.combat.solo import SoloOptions, SoloPolicy


def replay(rows, options=None, *, disabled=()):
    policy = None
    actual, predicted = Counter(), Counter()
    changes = []
    first = last = None
    total = 0
    for row in rows:
        frame = parse_frame(row["raw"])
        solo = row["raw"].startswith("C2|")
        if policy is None:
            cfg = SoloOptions if solo else DefenseOptions
            if options is None:
                values = dict(row.get("options", {}))
                values.update({name: False for name in disabled if name in cfg.__dataclass_fields__})
                options = cfg(**values)
            if not isinstance(options, cfg):
                raise ValueError("回放参数与记录的战斗模式不匹配。")
            policy = SoloPolicy(options) if solo else DefensePolicy(options)
        if solo != isinstance(policy, SoloPolicy):
            raise ValueError("同一记录中混用了两种战斗模式。")
        total += 1
        first = first or frame
        last = frame
        if row.get("skipped") == "slow_read":
            policy.reset()
            continue
        old = row.get("intent")
        receipt = row.get("receipt", {})
        if receipt.get("released") is True or receipt.get("command") == "approach":
            actual[old["action"]] += 1
        decision = policy.step(frame, at_ms=row["at_ms"]) if solo else policy.step(frame)
        if decision:
            predicted[decision.action] += 1
            if (solo and decision.action in ("skill", "ultimate") and old and old["action"] == decision.action
                    and "cast_confirmed_ms" in row):
                policy.mark_cast(row["cast_confirmed_ms"])
        before = (old["action"], old["enemy"]["uid"]) if old else None
        after = (decision.action, decision.enemy.uid) if decision else None
        if before and before[0] == "approach":
            before += (old["direction"],)
        if after and after[0] == "approach":
            after += (decision.direction,)
        if before != after:
            changes.append(dict(at_ms=row["at_ms"], recorded=before, replay=after))
    if not total:
        raise ValueError("没有可回放的战斗帧。")
    return dict(frames=total, hits_before=first.hits, hits_after=last.hits,
                recorded_inputs=dict(actual), replay_decisions=dict(predicted), changes=changes)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="回放战斗记录，比较旧决策和当前策略。回放无法验证改变输入后的战果。")
    parser.add_argument("trace", type=Path, help="启用 record 时保存的 JSONL")
    for key in ("parry", "dodge", "interrupt", "skill", "ultimate"):
        parser.add_argument("--no-" + key, action="append_const", dest="disabled", const="auto_" + key)
    args = parser.parse_args()
    try:
        with args.trace.open(encoding="utf-8-sig") as stream:
            result = replay((json.loads(line) for line in stream), disabled=args.disabled or ())
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))
