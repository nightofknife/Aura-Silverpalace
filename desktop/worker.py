"""One private JSON-lines worker per WPF window. Reads the existing local bridge only."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import threading
import traceback

import yaml

from packages.aura_core.scheduler.operation_scope import OperationScope
from packages.aura_core.runtime.privilege import is_running_as_admin
from plans.aura_base.src.platform.runtime_config import resolve_runtime_config
from plans.silver_city.src.services.background_window import SilverCityWindow
from plans.silver_city.src.services.coffee_modes import CoffeeTask
from plans.silver_city.src.services.coffee_workshop import Workshop
from plans.silver_city.src.services import daily_rewards, game_lifecycle
from plans.silver_city.src.services.info_controller import SilverInfoService
from plans.silver_city.src.services.info_hook_backend import HookInfoController
from plans.silver_city.src.services.red_vine.campaign import Campaign
from plans.silver_city.src.services.red_vine.campaign_data import ROOMS
from plans.silver_city.src.services.red_vine.env import RoundEnv
from plans.silver_city.src.services.red_vine.joint import JointPolicy
from plans.silver_city.src.services.red_vine.modes import RedVineTask
from tools.red_vine_native.runtime import runtime
from desktop import atlas, materials, training

BUNDLE = Path(sys._MEIPASS) if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
ROOT = Path(sys.executable).resolve().parents[1] if getattr(sys, "frozen", False) else Path.cwd()
PLAN = BUNDLE / "plans/silver_city"
REASONS = {
    "target_not_running": "未检测到游戏，请先启动白银之城 PC 客户端。",
    "target_ambiguous": "检测到多个客户端，请只保留一个游戏窗口。",
    "bridge_not_loaded": "已检测到游戏，尚未连接本机桥接。请检查桥接状态和运行权限。",
    "bridge_incompatible": "当前桥接版本不支持该功能。",
    "access_denied": "访问被拒绝，请检查游戏和桥接状态。",
    "bridge_access_denied": "已找到游戏，Windows 拒绝了桥接访问。请检查本机桥接状态。",
    "input_result_unknown": "操作结果未知，已停止。请先核对游戏画面，避免重复操作。",
    "window_not_found": "没有找到匹配的游戏窗口，请检查是否已进入游戏。",
    "umg_foreground": "请将游戏切到后台，保持窗口未最小化。",
}
FINISH = {
    "all_stars": "所有已检查目标均已满星", "locked": "关卡尚未解锁", "count_reached": "已达到领奖次数",
    "insufficient_stamina": "剩余空闲行程不足", "reward_unavailable": "未确认可领取的奖励",
    "goal_reached": "峰值营业目标已达成", "all_cleared": "全部关卡已通关", "lost": "本局未打满",
    "unfinished": "检测到未完成的存档，请选择「继续存档」", "completed": "本局已完成",
    "cost_changed": "费用发生变化，已停止", "progress_unconfirmed": "通关状态未确认，已停止",
}
GAME_TASKS = ("start_game", "close_game")
TASKS = {"coffee": "coffee_workshop", "vine": "red_vine", "rewards": "daily_rewards",
         **{name: name for name in GAME_TASKS},
         "materials": "collect_materials"}


def config():
    return resolve_runtime_config(yaml.safe_load((PLAN / "config.yaml").read_text("utf8")))


def check_input(command, args, confirmed=False):
    """Use the plan's real enums, limits and defaults, even for direct pipe clients."""
    if command in ("training", "combat"):
        return training.validate(command, args, confirmed)
    if command not in TASKS:
        if args or command not in {"status", "pose", "resume", "check", *atlas.NAMES}:
            raise ValueError("无法识别的请求。")
        return {}
    task = yaml.safe_load((PLAN / "tasks" / (TASKS[command]+".yaml")).read_text("utf8"))
    fields = {f["name"]: f for f in task["meta"]["inputs"]}
    if not isinstance(args, dict) or args.keys() - fields.keys():
        raise ValueError("任务包含未知参数。")
    result = {}
    for key, f in fields.items():
        value = args.get(key, f["default"])
        if f["type"] == "boolean":
            valid = type(value) is bool
        elif f["type"] == "number":
            valid = type(value) is int and f.get("min", 0) <= value <= f.get("max", 2147483647)
        else:
            valid = value in f["enum"]
        if not valid:
            raise ValueError(f"参数 {key} 不在允许范围内。")
        result[key] = value
    if command in GAME_TASKS:
        return result
    if command == "materials":
        if not any(result[k] for k in materials.collection.FIELDS):
            raise ValueError("请选择至少一种材料。")
        return result
    if command == "rewards":
        if not any(result[k] for k in daily_rewards.NAMES):
            raise ValueError("请至少选择一类奖励。")
        return result
    if command == "vine" and result["stage"] not in ROOMS:
        raise ValueError("该关卡编号不存在。")
    spend = result["mode"] in ("领奖模式", "自动刷任务") or (
        result["mode"] == "峰值营业刷分" and result["settlement"] == "领取")
    if spend and confirmed is not True:
        raise ValueError("本次操作将消耗空闲行程，请先确认。")
    return result


def probe():
    s = SilverInfoService(HookInfoController(timeout_ms=1600)).status()
    pid = s.get("target_pid")
    reason = s.get("reason")
    ok = bool(s.get("available") and s.get("lua_ready") and pid)
    if ok:
        message = f"游戏已连接  ·  PID {pid}"
    elif s.get("available"):
        message = "桥接已连接，等待游戏初始化。"
    else:
        message = REASONS.get(reason, f"桥接暂不可用（{reason}），请检查连接及运行权限。")
    return dict(connected=ok, pid=pid, version=s.get("version"), message=message, reason=reason)


def self_check():
    cfg = config()
    if getattr(sys, "frozen", False):
        from comtypes.gen import UIAutomationClient
        if not UIAutomationClient.IUIAutomation:
            raise ValueError("缺少启动器控件接口。")
    if cfg.provider != "bridge" or not all(cfg.input.windows.get(key) is True for key in
                                           ("background_keyboard", "background_movement", "background_camera")):
        raise ValueError("游戏运行配置不完整。")
    runtime()
    model = JointPolicy()
    hand = RoundEnv.from_campaign(Campaign(101)).reset(102)
    choices = model.hands(hand)
    if not choices or model.version != "joint-value-3":
        raise ValueError("红藤模型校验失败。")
    for k in TASKS:
        check_input(k, {"mistletoe": True, "preview": True} if k == "materials" else {})
    for key, name in atlas.NAMES.items():
        _, data, _ = atlas.load(ROOT/"地图"/(name+".html"))
        if "snapshot" in data or len(data["points"]) != (3997 if key == "collections" else 511):
            raise ValueError("地图数据不完整。")
    training.verify()
    anchors = materials.verify()
    return dict(message="本地资源检查通过。各玩法将在任务开始时核对连接。", model=model.version,
                choices=len(choices), stages=sorted(ROOMS), training=training.catalog(), material_anchors=anchors)


def send(kind, **payload):
    line = json.dumps(dict(type=kind, **payload), ensure_ascii=False, allow_nan=False)
    print(line, flush=True)


class Coffee(Workshop):
    """Report stage transitions without interrupting time-sensitive keyboard actions."""
    def start_round(self, menu, expected_mode=None):
        send("progress", message="正在开始营业")
        return super().start_round(menu, expected_mode)

    def run(self, *args, **kwargs):
        result = super().run(*args, **kwargs)
        send("progress", message=f"营业结束  ·  {result['matched']} 单  ·  {result['score']} 分"
             + ("  ·  已领奖" if result.get("claimed") else ""))
        return result


VINE_TRAVEL = {
    "vine_travel": "正在快速移动到红藤秘弈入口",
    "vine_landed": "已落地，正在靠近红藤秘弈互动点",
    "vine_entered": "已进入红藤秘弈，正在核对关卡",
    "vine_returning": "已关闭红藤秘弈，正在等待大世界加载",
    "vine_world_returned": "已恢复大世界控制",
}


def vine_event(row):
    event = row.get("event")
    rid = row.get("round_id", 0)
    if event in VINE_TRAVEL:
        send("progress", message=VINE_TRAVEL[event])
    elif event == "round":
        send("progress", message=f"第 {rid//100} 关  ·  第 {rid%100} 轮" + ("通过" if row["won"] else "未通过"))
    elif event == "claim_confirmed":
        send("progress", message=f"领取 {row['copies']} 份奖励  ·  消耗 {row['stamina_cost']} 点空闲行程")
    elif event == "retry":
        send("progress", message=f"重新挑战第 {row['level']} 关  ·  第 {row['retries']} 次续打")
    elif event == "opponent":
        send("progress", message=f"本轮目标 {row['target']} 分")


def _bound_process(req, key):
    """Match the WPF snapshot even if Windows has already recycled its PID."""
    import psutil
    pid, ticks = req.get(key+"_pid"), req.get(key+"_started")
    if type(pid) is not int or pid <= 0 or type(ticks) is not int:
        raise ValueError("缺少有效的进程信息，请重新检查连接。")
    try:
        process = psutil.Process(pid)
        # WPF sends UTC DateTime ticks. psutil reports floating-point Unix seconds.
        if abs(process.create_time() - (ticks-621355968000000000)/10_000_000) <= .00001:
            return process
    except psutil.Error:
        pass
    raise ValueError("游戏或宿主实例已变化，请重新检查连接。")


def _game_task(req):
    def report(phase, message):
        send("progress", phase=phase, message=message)

    if req["command"] == "start_game":
        host = _bound_process(req, "host")
        game = _bound_process(req, "game") if req.get("game_pid") is not None else None
        return game_lifecycle.start_game(config(), host=host, expected=game, progress=report)
    if req.get("confirmed") is not True:
        raise ValueError("请先确认关闭游戏和启动器。")
    game = _bound_process(req, "game") if req.get("game_pid") is not None else None
    return game_lifecycle.close_game(config(), expected=game, progress=report)


def execute(req, *, material_run=None):
    command = req["command"]
    args = check_input(command, req.get("args", {}), req.get("confirmed"))
    if command == "check":
        return self_check()
    if command in GAME_TASKS:
        return _game_task(req)
    if command in ("combat", "training"):
        # The bound public host verifies the target. No legacy status gate.
        return training.execute(command, config(), None, args, lambda msg: send("progress", message=msg))
    # Both minigames validate their own public host session.
    state = None if command in ("coffee", "vine", "resume") else probe()
    if command == "status":
        return state
    if state is not None and not state["connected"]:
        raise RuntimeError(state["message"])
    pid = state["pid"] if state is not None else None
    if command == "materials":
        return (material_run or materials.Run(send)).execute(config(), pid, args)
    if command == "rewards":
        return daily_rewards.run_rewards(config(), **args, pid=pid,
                                         progress=lambda msg: send("progress", message=msg))
    if command == "pose":
        r = SilverInfoService(HookInfoController(pid=pid, timeout_ms=2500)).pose("all")
        fields = {k: v["value"] for k, v in r["fields"].items() if v["available"]}
        if not fields:
            raise RuntimeError("无法读取角色信息，请进入大世界后再试。")
        return dict(fields=fields, pid=pid, message="角色信息已更新")
    if command in atlas.NAMES:
        info = atlas.refresh(ROOT, command, pid)
        return dict(**info, message="保留 {remaining} 个点位，已排除 {excluded} 个，未知 {unknown} 个。".format(**info))
    cfg = config()
    if command != "coffee":
        runtime()
    target = SilverCityWindow.create(cfg.target)
    if pid is not None and target.binding.pid != pid:
        raise RuntimeError("游戏进程已变化，请重新检查连接。")
    if target.is_minimized() or target.is_foreground():
        raise RuntimeError("请让游戏保持失焦且未最小化。")
    if command == "coffee":
        if cfg.input.windows.get("background_keyboard") is not True:
            raise RuntimeError("后台按键未启用。")
        summary = CoffeeTask(Coffee(target)).run(**args)
    else:
        game = RedVineTask(target, vine_event)
        if command == "resume":
            with target.operation(), game.session(paid=False):
                results = game.resume_saved()
                menu, _ = game.finish(results[-1], 0)
                game.return_to_world(menu)
            return dict(message="已结束存档对局，跳过奖励并返回大世界。", rounds=1, claims=0)
        summary = game.run(**args)
    detail = {k: summary[k] for k in ("reason", "rounds", "claims", "stamina_spent", "retries") if k in summary}
    message = FINISH.get(summary["reason"], summary["reason"])
    if command == "vine" and summary.get("state") == "world":
        message += "，已返回大世界"
    if summary["reason"] == "goal_reached" and not (summary.get("last") or {}).get("passed"):
        message += "，本局未通过"
    return dict(**detail, message=message+"  ·  {rounds} 局  ·  领奖 {claims} 次  ·  消耗 {stamina_spent} 点".format(**summary))


def run_one(req, stop):
    gathering = materials.Run(send) if req.get("command") == "materials" else None
    try:
        with OperationScope(cancel_check=stop.is_set).activate():
            if gathering:
                result = execute(req, material_run=gathering)
                if not result["preview"] and not result["complete"]:
                    short = any(row["shortage"] for row in result["materials"].values() if row["target"])
                    return "error", dict(result, code="material_shortage" if short else "material_incomplete")
                return "result", result
            return "result", execute(req)
    except asyncio.CancelledError:
        if req["command"] in GAME_TASKS:
            return "stopped", dict(message="已停止等待，已发出的启动或退出请求不会撤销。")
        if gathering:
            return "stopped", gathering.interrupted("已停止，请核对最近一次入包情况。")
        return "stopped", dict(message="已停止。请核对游戏当前页面及结算状态。")
    except Exception as e:
        code = getattr(e, "code", type(e).__name__)
        message = REASONS.get(code, str(e) or code)
        detail = getattr(e, "detail", {})
        extra = {}
        if gathering:
            stops = {"movement_interrupted": "采集已停止，请核对最近一次入包情况。",
                     "bridge_foreground_conflict": "游戏未保持后台，采集已停止。请核对缺口后手动继续。",
                     "window_not_visible": "游戏窗口已最小化，采集已停止。请还原窗口后核对进度。"}
            message = stops.get(code, message)
            payload = gathering.interrupted(message, detail)
            return ("stopped" if code in stops else "error"), dict(code=code, **payload)
        if req.get("command") == "vine" and isinstance(detail, dict):
            progress = detail.get("red_vine") or {}
            if progress.get("state") == "return_unconfirmed":
                message = (f"返回大世界未确认。已完成 {progress['rounds']} 局，领奖 {progress['claims']} 次，"
                           f"消耗 {progress['stamina_spent']} 点空闲行程。请核对游戏画面。")
        if req.get("command") == "rewards" and isinstance(detail, dict):
            groups = detail.get("daily_rewards", {}).get("groups", {})
            extra["groups"] = groups
            count = sum(len(group["receipts"]) for group in groups.values())
            if group := daily_rewards.NAMES.get(detail.get("group")):
                message = f"{group}检查中断，已确认领取 {count} 次。{message}"
        if req.get("command") == "training" and isinstance(detail, dict):
            current = detail.get("daily_preparation", {})
            if current.get("claimed"):
                message = f"本场已领取 {current['multiplier']} 份，请先核对结算页。{message}"
            elif "claim_submitted" in current:
                message = "本场领取结果未确认，请先检查精力和待领奖励，勿重复领取。"
            if prior := detail.get("training_progress"):
                message += f"  此前已结算 {prior['copies']}/{prior['target']} 份。"
        return "error", dict(code=code, message=message, detail=traceback.format_exc(limit=8), **extra)


def serve():
    lock = threading.Lock()
    active = None
    stop = threading.Event()

    def work(req):
        nonlocal active
        kind, payload = run_one(req, stop)
        with lock:
            active = None
            send(kind, **payload)

    send("ready", stages=sorted(ROOMS), training=training.catalog(), capabilities=["game_lifecycle"])
    try:
        for line in sys.stdin:
            req = json.loads(line)
            with lock:
                if req["command"] == "stop":
                    stop.set()
                elif active is None:
                    stop.clear()
                    active = threading.Thread(target=work, args=(req,), daemon=False)
                    active.start()
                else:
                    send("busy", message="已有操作正在进行。")
    finally:
        # Parent exit/pipe EOF requests the same cooperative stop as the stop button.
        stop.set()


if __name__ == "__main__":
    if not is_running_as_admin():
        sys.exit(740)  # ERROR_ELEVATION_REQUIRED
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8-sig")
    if sys.argv[1:] == ["--serve"]:
        serve()
    elif sys.argv[1:] == ["--self-check"]:
        send("result", **self_check())
    else:
        sys.exit("Start the WPF desktop app.")
