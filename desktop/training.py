"""Portable desktop entry points for manual combat and paid world training."""
from contextlib import closing

from plans.silver_city.src.services.bridge_adapter_service import SilverCityBridgeAdapter
from plans.silver_city.src.services.background_window import SilverCityWindow
from plans.silver_city.src.services.runtime_paths import navigation_node as node_binary
from plans.silver_city.src.services import case_review_query as review
from plans.silver_city.src.services.combat import SoloOptions, run_combat
from plans.silver_city.src.services.daily_preparation import interaction_goal, run_training
from plans.silver_city.src.services.daily_preparation_query import PRICE, TIERS, TRAINING


SWITCHES = ("auto_parry", "auto_dodge", "auto_skill", "auto_ultimate")


def catalog():
    categories = {}
    for entry in TRAINING.values():
        categories.setdefault(entry.category, []).append(entry.name)
    categories[review.CATEGORY] = [review.PAID_STAGE]
    rules = {review.CATEGORY: dict(price=review.COST, multiplier=1, limit=review.WEEKLY_MAX,
                                    difficulty=review.DEFAULT_TIER, autoSkill=False)}
    return dict(categories=categories, tiers=TIERS, price=PRICE, rules=rules)


def validate(command, args, confirmed):
    if not isinstance(args, dict):
        raise ValueError("战斗参数无效。")
    paid = command == "training"
    fields = {"category", "stage", "difficulty", "target"} if paid else set()
    if args.keys() - fields - set(SWITCHES) or not fields <= args.keys():
        raise ValueError("请核对战斗任务参数。")
    switches = {k: args.get(k, True) for k in SWITCHES}
    if not all(type(v) is bool for v in switches.values()):
        raise ValueError("战斗开关只能为开启或关闭。")
    if paid:
        category, stage = args["category"], args["stage"]
        if not isinstance(category, str) or stage not in catalog()["categories"].get(category, ()):
            raise ValueError("请选择当前分类下的历练关卡。")
        if type(args["difficulty"]) is not int or not 1 <= args["difficulty"] <= len(TIERS):
            raise ValueError("历练难度无效。")
        if type(args["target"]) is not int or not 1 <= args["target"] <= 2**31-1:
            raise ValueError("目标奖励份数必须为正整数。")
        if category == review.CATEGORY:
            if args["target"] > review.WEEKLY_MAX:
                raise ValueError(f"重案回顾每周最多领取 {review.WEEKLY_MAX} 份奖励。")
            if args.get("auto_skill") is True:
                raise ValueError("重案回顾不使用技能 E。")
            switches["auto_skill"] = False
        if confirmed is not True:
            raise ValueError("本次历练需要消耗精力，请先确认份数和费用。")
    if paid and args["category"] == review.CATEGORY:
        switches["cast_interval_ms"] = 0
    return {**{k: args[k] for k in fields}, "options": SoloOptions(**switches)}


def verify():
    """Offline route check, including the model and the packaged Node worker."""
    from plans.aura_base.src.platform.windows.wgc_session import PersistentWgcSession
    from plans.silver_city.motion._native import library
    from plans.silver_city.src.services.navigation_planner import FastestPlanner
    from plans.silver_city.src.services.navigation_time import MotionScorer

    # Session creation resolves the capture plugin even for tasks that never
    # request a frame. No HWND is opened until start_if_needed().
    PersistentWgcSession(hwnd=0).close()
    library()
    with FastestPlanner(node=node_binary(), rollout_workers=0) as planner:
        start = [142642.62, 19044.02, 31866.21]
        goal = interaction_goal(planner, start, [142642.62, 19289.02, 31961.99])
        MotionScorer(planner.bind_actor(None))
        route = planner.plan(start, goal, capabilities=[], max_transfers=0)
        if route.get("status") != "ok":
            raise RuntimeError("历练入口寻路检查失败，请检查地图和运行库。")


def progress(event):
    copies, target = event["copies"], event["target"]
    number, multiplier = event["rounds"] + 1, event["multiplier"]
    phase = event["phase"]
    if phase == "settled":
        return f"已完成 {number-1} 场  ·  已领 {copies}/{target} 份  ·  已用 {event['energy_spent']} 精力"
    if phase == "paid":
        return f"第 {number} 场已扣 {multiplier * event.get('price', PRICE)} 精力，正在核对结算物品并退出"
    status = {"review": "打开重案回顾并核对周次数", "loading": "等待进入副本",
              "planning": "加载寻路地图", "travel": "传送至入口", "entrance": "确认关卡与难度",
              "battle": "自动战斗中", "reward": f"返回互动点领取 ×{multiplier} 奖励"}
    return f"第 {number} 场  ·  {status[phase]}  ·  已领 {copies}/{target} 份"


def snapshot(event):
    """Forward only the numeric batch state and the original phase."""
    fields = ("target", "rounds", "copies", "energy_spent", "multiplier")
    return dict(phase=event["phase"], message=progress(event),
                training=dict({key: event[key] for key in fields}, price=event.get("price", PRICE)))


def _current_fight(cfg, options):
    target = SilverCityWindow.create(cfg.target)

    def guard():
        if target.is_foreground() or target.is_minimized():
            raise RuntimeError("请让游戏保持失焦且未最小化。")

    report = run_combat(target, options, check=guard)
    reason = report["reason"]
    if reason == "assist_not_off":
        raise RuntimeError("请先关闭游戏的进攻辅助和辅助化解。")
    if reason == "outside_fight" and not report["frames"]:
        raise RuntimeError("请先进入战斗，或选择「关卡历练」自动进场。")
    end = {"outside_fight": "已脱战", "transition": "战斗状态变化", "duration": "已到时间上限",
           "menu": "已打开菜单", "no_control": "无法控制角色", "no_player": "角色不可用",
           "approach_stalled": "追击停滞", "character_changed": "角色已切换"}.get(reason, "战斗已停止")
    sent = report["sent"]
    return dict(reason=reason, combat=report, message=f"{end}  ·  格挡 {sent.get('parry',0)} 次"
                f"  ·  闪避 {sent.get('dodge',0)} 次  ·  未操作领奖")


def execute(command, cfg, pid, args, notify):
    required = ["background_keyboard", "background_movement"]
    if command == "training":
        required.append("background_camera")
    if cfg.provider != "bridge" or not all(cfg.input.windows.get(k) is True for k in required):
        raise RuntimeError("请核对游戏桥接、后台键盘、移动和镜头设置。")
    if command == "combat":
        return _current_fight(cfg, args["options"])
    with closing(SilverCityBridgeAdapter().open_session(cfg)) as session:
        target = session.target
        if pid is None:
            pid = target.binding.pid

        def check_window():
            if target.binding.pid != pid:
                raise RuntimeError("游戏进程已变化，请重新检查连接。")
            if target.is_foreground() or target.is_minimized():
                raise RuntimeError("请让游戏保持失焦且未最小化。")

        check_window()
        result = run_training(session, **args, node=node_binary(), progress=notify)
        text = {"insufficient_energy": "精力不足，已停止",
                "weekly_limit": "本周可领取次数已用完，已停止"}.get(result["reason"], "历练完成")
        return dict(**result, message=text+"  ·  {rounds} 场  ·  已领 {copies}/{target} 份  ·  消耗 {energy_spent} 精力".format(**result))
