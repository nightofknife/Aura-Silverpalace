"""One private JSON-lines worker per WPF window. Reads the existing local bridge only."""
from __future__ import annotations

import asyncio
from contextvars import ContextVar
import json
import logging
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
from plans.silver_city.src.services.combat.assist import AssistControl, options_for, run_assist
from plans.silver_city.src.services.info_controller import SilverInfoService
from plans.silver_city.src.services.info_hook_backend import HookInfoController
from plans.silver_city.src.services.red_vine.campaign import Campaign
from plans.silver_city.src.services.red_vine.campaign_data import ROOMS
from plans.silver_city.src.services.red_vine.env import RoundEnv
from plans.silver_city.src.services.red_vine.joint import JointPolicy
from plans.silver_city.src.services.red_vine.modes import RedVineTask
from tools.red_vine_native.runtime import runtime
from desktop import atlas, auto_play, growth, markers, materials, route_map, training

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
    "window_not_visible": "当前步骤无法获取有效的游戏窗口，请还原窗口后再操作。",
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


growth_session = growth.Session()
auto_play_session = auto_play.Session()


def config():
    return resolve_runtime_config(yaml.safe_load((PLAN / "config.yaml").read_text("utf8")))


def check_input(command, args, confirmed=False):
    """Use the plan's real enums, limits and defaults, even for direct pipe clients."""
    if command == "auto_play":
        return auto_play.validate(args, confirmed)
    if command == "assist":
        return options_for(args)
    if command == "markers":
        return markers.validate(args)
    if command in ("training", "combat"):
        return training.validate(command, args, confirmed)
    if command == "growth":
        plan = yaml.safe_load((PLAN / "tasks/growth_plan.yaml").read_text("utf8"))
        return growth.validate(args, {f["name"]: f for f in plan["meta"]["inputs"]}, confirmed)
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
        elif command == "rewards" and f["type"] == "string":
            valid = isinstance(value, str)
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
        plan = daily_rewards.reward_plan(**result)
        if "buy_property" in plan.get("property_income", ()) and not result["preview"] and confirmed is not True:
            raise ValueError("请先确认使用证券和古董币购买地产。")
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
    previews = {"materials": {"mistletoe": True, "preview": True}, "rewards": {"preview": True}}
    for k in TASKS:
        check_input(k, previews.get(k, {}))
    for key, name in atlas.NAMES.items():
        _, data, _ = atlas.load(ROOT/"地图"/(name+".html"))
        if "snapshot" in data or len(data["points"]) != (3997 if key == "collections" else 511):
            raise ValueError("地图数据不完整。")
    training.verify()
    anchors = materials.verify()
    from plans.silver_city.src.services import hunt_alert, hunt_status
    from plans.silver_city.src.services.growth import skill_ui, hunting, entrance
    check_input("growth", dict(mode="plan", inspection="0"*32, goals="1501=20", skills="1501=auto"))
    check_input("auto_play", dict(mode="plan", inspection="0"*32))
    if not (PLAN/"tasks/auto_play.yaml").is_file():
        raise ValueError("缺少自动玩游戏任务。")
    if not hunt_status.catalog() or not hunt_alert._index() or not (PLAN / "tasks/growth_resources.yaml").is_file():
        raise ValueError("养成补料数据不完整。")
    layer = json.loads((ROOT / "地图/主城路网.json").read_bytes())
    if (layer.get("map_id") != route_map.MAP or layer.get("revision") != route_map.revision()
            or not layer.get("roads") or layer.get("points") != route_map.map_points()):
        raise ValueError("采集路网与地图版本不匹配。")
    if json.loads((ROOT / "地图/地图标注.json").read_bytes()) != markers.layer():
        raise ValueError("地图标注与当前图集不匹配。")
    return dict(message="本地资源检查通过。各玩法将在任务开始时核对连接。", model=model.version,
                choices=len(choices), stages=sorted(ROOMS), training=training.catalog(), material_anchors=anchors,
                growth=True, roads=len(layer["roads"]))


class Responses:
    """Correlate progress and exactly one terminal reply on the request thread."""
    def __init__(self, req):
        self.id = req.get("run_id")
        self.task = req["command"]
        self.assist = AssistControl() if self.task == "assist" else None
        self.markers = markers.Control() if self.task == "markers" else None
        self.seq = 0
        self.claims = self.rounds = self.stamina = 0
        self.may_have_submitted = False

    def stamp(self, payload):
        if self.id is not None:
            phase = payload.get("phase")
            if self.task == "training" and phase in ("reward", "paid", "settled"):
                self.may_have_submitted = phase != "settled"
            elif self.task == "auto_play":
                self.may_have_submitted = bool(payload.get("pending"))
            elif self.task == "growth" and phase in ("supply", "upgrade", "verified"):
                self.may_have_submitted = phase != "verified"
            if self.task == "coffee" and phase == "round":
                self.rounds += 1
                self.claims += int(payload.get("claimed") is True)
                self.stamina += payload["stamina_cost"]
                payload.update(rounds=self.rounds, claims=self.claims, stamina_spent=self.stamina)
            if self.task == "vine" and phase == "claim_confirmed":
                self.claims += 1
                self.stamina += payload["stamina_cost"]
                payload.update(claims=self.claims, stamina_spent=self.stamina)
            self.seq += 1
            payload.update(run_id=self.id, seq=self.seq, task=self.task)


_responses = ContextVar("desktop_responses", default=None)
_protocol = None


def _reserve_protocol():
    """Only send() may write JSON lines to the desktop pipe, including during key cleanup."""
    global _protocol
    _protocol = sys.stdout
    sys.stdout = sys.stderr
    # Imports may have installed the bootstrap console before --serve was parsed.
    for handler in logging.getLogger("AuraFramework").handlers:
        if isinstance(handler, logging.StreamHandler) and handler.stream is _protocol:
            handler.setStream(sys.stderr)


def send(kind, **payload):
    stream = _responses.get()
    if stream is not None:
        stream.stamp(payload)
    line = json.dumps(dict(type=kind, **payload), ensure_ascii=False, allow_nan=False)
    print(line, file=_protocol, flush=True)


class Coffee(Workshop):
    """Report stage transitions without interrupting time-sensitive keyboard actions."""
    def start_round(self, menu, expected_mode=None):
        send("progress", phase="start_round", message="正在开始营业")
        return super().start_round(menu, expected_mode)

    def run(self, *args, **kwargs):
        result = super().run(*args, **kwargs)
        send("progress", phase="round", matched=result["matched"], score=result["score"],
             claimed=result.get("claimed") is True, stamina_cost=result["stamina_cost"],
             message=f"营业结束  ·  {result['matched']} 单  ·  {result['score']} 分"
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
        send("progress", phase=event, message=VINE_TRAVEL[event])
    elif event == "round":
        send("progress", phase=event, round_id=rid, won=row["won"],
             message=f"第 {rid//100} 关  ·  第 {rid%100} 轮" + ("通过" if row["won"] else "未通过"))
    elif event == "claim_confirmed":
        send("progress", phase=event, copies=row["copies"], stamina_cost=row["stamina_cost"],
             message=f"领取 {row['copies']} 份奖励  ·  消耗 {row['stamina_cost']} 点空闲行程")
    elif event == "retry":
        send("progress", phase="retry", retries=row["retries"], message=f"重新挑战第 {row['level']} 关  ·  第 {row['retries']} 次续打")
    elif event == "opponent":
        send("progress", phase="opponent", score_target=row["target"], message=f"本轮目标 {row['target']} 分")


def check_order(req):
    """Recheck the launcher snapshot after the worker's potentially slow startup."""
    game, host = req.get("game_pid"), req.get("host_pid")
    resume = req.get("resume_generation") if req.get("command") == "assist" else None
    if resume is not None and (type(resume) is not int or resume <= 0):
        raise ValueError("实时防御的桥接代次无效，请重新检查连接。")
    if resume is None and game is None and host is None and not req.get("run_id") and req.get("command") not in ("growth", "auto_play"):
        return  # older desktop versions and local adapters
    import psutil
    notice = "请先启动常驻宿主，再启动游戏。若游戏先开，请退出游戏后按顺序重启。"
    if not all(type(pid) is int and pid > 0 for pid in (game, host)):
        raise ValueError(notice)
    try:
        client, service = psutil.Process(game), psutil.Process(host)
        if (client.name().lower() != "silverpalaceclient-win64-shipping.exe"
                or service.name().lower() != "aurahost.exe"
                or resume is None and service.create_time() >= client.create_time()):
            raise ValueError(notice)
    except psutil.Error as exc:
        raise ValueError("游戏或宿主已变化。"+notice) from exc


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


def requires_review(req):
    if not req.get("run_id"):
        return False
    stream = _responses.get()
    return (stream is not None and stream.may_have_submitted
            and (req.get("confirmed") is True or req["command"] == "rewards"))


def execute(req, *, material_run=None):
    command = req["command"]
    args = check_input(command, req.get("args", {}), req.get("confirmed"))
    if command == "check":
        return self_check()
    if command in GAME_TASKS:
        return _game_task(req)
    if command != "status":
        check_order(req)
    if command == "markers":
        stream = _responses.get()
        if not stream or not stream.id or not stream.markers:
            raise ValueError("地图标注需要独立的任务编号。")
        game = _bound_process(req, "game")
        _bound_process(req, "host")
        return markers.run(game.pid, args, stream.markers, lambda **event: send("progress", **event))
    if command == "assist":
        stream = _responses.get()
        if not stream or not stream.id or not stream.assist:
            raise ValueError("实时辅助需要独立的任务编号。")
        game, host = _bound_process(req, "game"), _bound_process(req, "host")
        cfg = config()
        if cfg.provider != "bridge" or cfg.input.windows.get("background_keyboard") is not True:
            raise ValueError("请核对游戏桥接和后台按键设置。")
        target = SilverCityWindow.create(cfg.target)
        if target.binding.pid != game.pid:
            raise ValueError("游戏窗口已变化，请重新检查连接。")
        resume = req.get("resume_generation")
        kwargs = {"resume_generation": resume} if resume is not None else {}
        return run_assist(target, host.pid, args, stream.assist, lambda **event: send("progress", **event), **kwargs)
    if command in ("combat", "training"):
        # The bound public host verifies the target. No legacy status gate.
        return training.execute(command, config(), req.get("game_pid"), args,
                                lambda event: send("progress", **training.snapshot(event)))
    # Both minigames validate their own public host session.
    state = None if command in ("coffee", "vine", "resume") else probe()
    if command == "status":
        return state
    if state is not None and not state["connected"]:
        raise RuntimeError(state["message"])
    pid = state["pid"] if state is not None else None
    if pid is not None and req.get("game_pid") not in (None, pid):
        raise RuntimeError("游戏进程已变化，请重新检查连接。")
    if command == "growth":
        return growth_session.execute(config(), pid, args, send)
    if command == "auto_play":
        def check_session():
            _bound_process(req, "game")
            _bound_process(req, "host")
        return auto_play_session.execute(config(), pid, args, send, guard=check_session)
    if command == "materials":
        return (material_run or materials.Run(send)).execute(config(), pid, args)
    if command == "rewards":
        if (stream := _responses.get()) is not None:
            stream.may_have_submitted = not args["preview"]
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
    if command in ("coffee", "vine") and (stream := _responses.get()) is not None:
        stream.may_have_submitted = req.get("confirmed") is True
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
    gathering = materials.Run(send, map_enabled=bool(req.get("run_id"))) if req.get("command") == "materials" else None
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
        if req["command"] == "markers":
            return "stopped", dict(message="已停止实时标注。")
        if req["command"] == "assist":
            return "stopped", dict(message="实时辅助已停止。")
        if req["command"] in GAME_TASKS:
            return "stopped", dict(message="已停止等待，已发出的启动或退出请求不会撤销。")
        if requires_review(req):
            return "stopped", dict(needs_review=True,
                                   message="操作已停止。请核对最后一笔消耗与游戏当前页面后，再开始新任务。")
        if gathering:
            return "stopped", gathering.interrupted("已停止，请核对最近一次入包情况。")
        return "stopped", dict(message="已停止。请核对游戏当前页面及结算状态。")
    except Exception as e:
        code = getattr(e, "code", type(e).__name__)
        message = REASONS.get(code, str(e) or code)
        detail = getattr(e, "detail", {})
        if code == "navigation_combat_stopped" and detail.get("reason") == "battle_state_unavailable":
            message = "连续 4 秒没有有效的新战斗状态，已停止。请检查游戏是否暂停或最小化。"
        extra = {}
        if requires_review(req):
            extra["needs_review"] = True
        if gathering:
            stops = {"movement_interrupted": "采集已停止，请核对最近一次入包情况。",
                     "bridge_foreground_conflict": "窗口状态异常，采集已停止。请核对缺口后手动继续。",
                     "window_not_visible": "当前步骤无法获取有效的游戏窗口，采集已停止。请还原窗口后核对进度。"}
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
            count += len(groups.get("property_income", {}).get("purchase", {}).get("receipts", []))
            if group := daily_rewards.NAMES.get(detail.get("group")):
                message = f"{group}检查中断，已确认 {count} 次操作。{message}"
        if req.get("command") == "training" and isinstance(detail, dict):
            current = detail.get("daily_preparation", {})
            if current.get("claimed"):
                extra["needs_review"] = True
                message = f"本场已领取 {current['multiplier']} 份，请先核对结算页。{message}"
            elif "claim_submitted" in current:
                extra["needs_review"] = True
                message = "本场领取结果未确认，请先检查精力和待领奖励，勿重复领取。"
            if prior := detail.get("training_progress"):
                extra["training"] = prior
                message += f"  此前已结算 {prior['copies']}/{prior['target']} 份。"
        return "error", dict(code=code, message=message, detail=traceback.format_exc(limit=8), **extra)


def serve():
    lock = threading.Lock()
    active = None
    stop = threading.Event()

    def work(req, stream):
        nonlocal active
        token = _responses.set(stream)
        try:
            kind, payload = run_one(req, stop)
            with lock:
                active = None
                try:
                    send(kind, **payload)
                except (TypeError, ValueError):
                    send("error", needs_review=True, message="结果格式异常，请核对已执行操作，不要重复提交。")
        finally:
            _responses.reset(token)

    send("ready", stages=sorted(ROOMS), training=training.catalog(),
         capabilities=["run_id", "training", "growth", "map", "host_order", "game_lifecycle", "assist", "markers", "auto_play"])
    try:
        for line in sys.stdin:
            req = json.loads(line)
            with lock:
                if req["command"] == "stop":
                    if active is not None and req.get("run_id") in (None, active_id):
                        stop.set()
                elif req["command"] in ("assist_update", "markers_update"):
                    # An update can arrive after a terminal event or belong to a previous run.
                    if (active is not None and req["command"] == stream.task + "_update" and active_id
                            and req.get("run_id") == active_id and not stop.is_set()):
                        try:
                            control = stream.assist or stream.markers
                            control.update(req.get("revision"), req.get("args"))
                        except ValueError:
                            stop.set()
                elif active is None:
                    active_id = req.get("run_id")
                    stream = Responses(req)
                    stop.clear()
                    active = threading.Thread(target=work, args=(req, stream), daemon=False)
                    active.start()
                else:
                    send("busy", message="已有操作正在进行。", run_id=req.get("run_id"), seq=1)
    finally:
        # Parent exit/pipe EOF requests the same cooperative stop as the stop button.
        stop.set()


if __name__ == "__main__":
    if not is_running_as_admin():
        sys.exit(740)  # ERROR_ELEVATION_REQUIRED
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8-sig")
    if sys.argv[1:] == ["--serve"]:
        _reserve_protocol()
        serve()
    elif sys.argv[1:] == ["--self-check"]:
        send("result", **self_check())
    else:
        sys.exit("Start the WPF desktop app.")
