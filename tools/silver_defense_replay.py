"""Compare decisions on a recorded battle. Never opens the game or sends input."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plans.silver_city.src.services.combat.controller import CombatController
from plans.silver_city.src.services.combat.crossfire import Secondary
from plans.silver_city.src.services.combat.defense import DefenseOptions, Enemy, Frame
from plans.silver_city.src.services.combat.projectiles import Body, FlightSample
from plans.silver_city.src.services.combat.query import parse_frame
from plans.silver_city.src.services.combat.solo import SoloOptions
from plans.silver_city.src.services.combat.timeline import Pose


def _frame(data, *, timeline=True):
    def decode(enemy):
        pose = enemy.get("pose") if timeline else None
        return Enemy(**{**enemy, "pose": Pose(**pose) if pose else None})

    flight = data.get("flight") if timeline else None
    if flight:
        flight = FlightSample(**{**flight, "bodies": tuple(Body(**b) for b in flight["bodies"])})
    secondary = tuple(Secondary(**a) for a in data.get("secondary", ())) if timeline else ()
    distant = data.get("distant_target") if timeline else None
    return Frame(**{**data, "enemies": tuple(decode(enemy) for enemy in data["enemies"]), "secondary": secondary,
                    "distant_target": tuple(distant) if distant else None,
                    "flight": flight, "defense_cue": data.get("defense_cue") if timeline else None})


def replay(rows, options=None, *, disabled=()):
    """Accept both historical C1/C2 packets and current public-session events."""
    controller = None
    actual = Counter()
    changes = []
    first = last = decision = None
    total = 0
    config = {}
    for row in rows:
        kind = row.get("kind")
        if kind == "open":
            config = row
            continue
        if kind == "reset":
            if controller is not None:
                if row.get("reason") == "slow_read" and row.get("preserve_warning", True):
                    controller.discard_slow_read()
                else:
                    controller.reset()
            decision = None
            continue
        if kind in ("action_receipt", "tap_receipt"):
            action = row["action"]
            actual[action] += 1
            if (decision and decision.action == action and row.get("cast_confirmed_ms") is not None):
                controller.policy.mark_cast(row["cast_confirmed_ms"])
            continue
        if kind == "decision":
            frame = _frame(row["frame"], timeline="timeline" not in disabled)
            solo = config["mode"] == "solo"
        elif "raw" in row:
            frame = parse_frame(row["raw"])
            solo = row["raw"].startswith("C2|")
            config = row
        else:
            continue
        cfg = SoloOptions if solo else DefenseOptions
        if controller is None:
            if options is None:
                values = dict(config.get("options", {}))
                values.update({name: False for name in disabled if name in cfg.__dataclass_fields__})
                options = cfg(**values)
            controller = CombatController(options)
        if not isinstance(options, cfg):
            raise ValueError("回放参数与记录的战斗模式不匹配。")
        total += 1
        first = first or frame
        last = frame
        if row.get("skipped") == "slow_read":
            controller.reset()
            continue
        old = row.get("intent")
        receipt = row.get("receipt", {})
        if receipt.get("released") is True or receipt.get("command") == "approach":
            actual[old["action"]] += 1
        decision = controller.decide(frame, row["at_ms"])
        if (solo and decision and decision.action in ("skill", "ultimate")
                and old and old["action"] == decision.action and "cast_confirmed_ms" in row):
            controller.policy.mark_cast(row["cast_confirmed_ms"])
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
                recorded_inputs=dict(actual), replay_decisions=dict(controller.decisions), changes=changes)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="回放战斗记录，比较旧决策和当前策略。回放无法验证改变输入后的战果。")
    parser.add_argument("trace", type=Path, help="启用 record 时保存的 JSONL")
    parser.add_argument("--no-timeline", action="append_const", dest="disabled", const="timeline",
                        help="屏蔽同帧动作、反击反馈和弹道数据，保留预警及距离判断")
    parser.add_argument("--no-adaptive-defense", action="append_const", dest="disabled",
                        const="adaptive_defense", help="对照原有近身、后撤和连击判断，关闭新增的动作预判与慢读衔接")
    parser.add_argument("--no-parry-feedback", action="append_const", dest="disabled",
                        const="parry_feedback", help="只关闭首段格挡反馈触发的连续攻击预判")
    for key in ("parry", "dodge", "interrupt", "skill", "ultimate"):
        parser.add_argument("--no-" + key, action="append_const", dest="disabled", const="auto_" + key)
    args = parser.parse_args()
    try:
        with args.trace.open(encoding="utf-8-sig") as stream:
            result = replay((json.loads(line) for line in stream), disabled=args.disabled or ())
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))
