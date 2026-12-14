#!/usr/bin/env python3
"""持续驻留的 SimulateClickTab Hook 绑定器。

正常由 tools/hook_silver_tab.ps1（管理员）启动。它会：
1. 寻找唯一的 SilverPalaceClient-Win64-Shipping.exe；
2. 把 auratab.dll 注入目标并等待命名管道就绪；
3. 持续心跳；进程重启后自动重新绑定；
4. 定时只读查询页面/选中项，状态变化时写日志。

脚本退出不会卸载 DLL；DLL 随游戏进程存活。退出游戏后重开时，需要本进程仍在运行。
"""
from __future__ import annotations

import argparse
import ctypes
import logging
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plans.silver_city.src.services.tab_controller import SilverTabService  # noqa: E402
from plans.silver_city.src.services.tab_hook_backend import (  # noqa: E402
    DEFAULT_DLL,
    DEFAULT_PROCESS_NAME,
    HookTabController,
    find_game_pids,
)

LOGGER = logging.getLogger("silver_tab_attach")


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def setup_logging(log_dir: Path) -> Path:
    log_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = log_dir / f"attach_{stamp}_{os.getpid()}.log"
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S")
    LOGGER.setLevel(logging.INFO)
    LOGGER.handlers.clear()
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(formatter)
    file_handler = logging.FileHandler(path, encoding="utf-8")
    file_handler.setFormatter(formatter)
    LOGGER.addHandler(console)
    LOGGER.addHandler(file_handler)
    return path


def process_identity(pid: int):
    try:
        import psutil
    except ImportError:
        return None
    try:
        proc = psutil.Process(pid)
        return {
            "pid": pid,
            "name": proc.name(),
            "exe": proc.exe(),
            "created": proc.create_time(),
        }
    except Exception:
        return None


def identity_alive(identity: dict[str, Any] | None) -> bool:
    if not identity:
        return False
    try:
        import psutil
        proc = psutil.Process(identity["pid"])
        return proc.is_running() and abs(proc.create_time() - identity["created"]) < 0.5
    except Exception:
        return False


def status_signature(status: dict[str, Any]) -> tuple:
    return (
        status.get("connection_state"),
        status.get("current_page"),
        status.get("tab_count"),
        status.get("selected_index"),
        status.get("available"),
        status.get("reason"),
    )


def describe_status(status: dict[str, Any]) -> str:
    return (
        f"connection={status.get('connection_state')} available={status.get('available')} "
        f"page={status.get('current_page')} tabs={status.get('tab_count')} "
        f"selected={status.get('selected_index')} reason={status.get('reason')}"
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="持续绑定白银之城 SimulateClickTab Hook")
    parser.add_argument("--dll", type=Path, default=None, help="auratab.dll 路径")
    parser.add_argument("--pid", type=int, default=None,
                        help="固定目标 PID（夹具/实验用）；缺省时自动寻找唯一游戏客户端")
    parser.add_argument("--interval", type=float, default=2.0, help="心跳间隔秒")
    parser.add_argument("--status-interval", type=float, default=5.0,
                        help="只读状态查询间隔秒；0 关闭定时查询")
    parser.add_argument("--timeout-ms", type=int, default=1500, help="Lua 请求超时毫秒")
    parser.add_argument("--duration", type=float, default=0.0, help="运行总秒数；0 表示持续运行")
    parser.add_argument("--once", action="store_true", help="绑定并报告一次后退出（DLL 留在目标内）")
    parser.add_argument("--log-dir", type=Path, default=ROOT / "logs/silver_tab_hook")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not 100 <= args.timeout_ms <= 30000:
        print("timeout-ms 需在 100..30000 之间", file=sys.stderr)
        return 2
    interval = max(0.2, args.interval)
    status_interval = max(0.0, args.status_interval)
    duration = max(0.0, args.duration)
    dll_path = (args.dll or DEFAULT_DLL).expanduser()
    if not dll_path.is_file():
        print(f"找不到 Hook DLL：{dll_path}，先运行 native\\tab_hook\\build.ps1", file=sys.stderr)
        return 2
    try:
        import psutil  # noqa: F401
    except ImportError:
        print("缺少 psutil；请在项目虚拟环境中运行。", file=sys.stderr)
        return 2

    log_path = setup_logging(args.log_dir)
    LOGGER.info("Silver Tab Hook 绑定器启动 pid=%s admin=%s", os.getpid(), is_admin())
    LOGGER.info("DLL=%s", dll_path.resolve())
    LOGGER.info("日志=%s", log_path.resolve())
    started = time.monotonic()
    deadline = started + duration if duration > 0 else None
    next_wait_log = 0.0
    explicit = args.pid is not None

    def timed_out() -> bool:
        return deadline is not None and time.monotonic() >= deadline

    try:
        while not timed_out():
            if explicit:
                identity = process_identity(args.pid)
                if identity is None:
                    LOGGER.error("固定目标 PID=%s 不存在，退出。", args.pid)
                    return 1
                pid = args.pid
            else:
                pids = find_game_pids()
                now = time.monotonic()
                if not pids:
                    if now >= next_wait_log:
                        LOGGER.info("等待 %s 启动……", DEFAULT_PROCESS_NAME)
                        next_wait_log = now + 15.0
                    time.sleep(min(1.0, interval, max(0.05, (deadline - now) if deadline else 1.0)))
                    continue
                if len(pids) > 1:
                    if now >= next_wait_log:
                        LOGGER.warning("发现多个游戏进程 %s；用 --pid 指定一个。", pids)
                        next_wait_log = now + 15.0
                    time.sleep(min(1.0, interval))
                    continue
                pid = pids[0]
                identity = process_identity(pid)
                if identity is None:
                    time.sleep(0.5)
                    continue

            LOGGER.info("绑定目标 pid=%s exe=%s", pid, identity.get("exe"))
            controller = HookTabController(
                pid=pid, dll_path=dll_path, timeout_ms=args.timeout_ms,
                auto_inject=True, pipe_check_timeout_ms=5000,
            )
            service = SilverTabService(controller)
            status = service.status()
            pong = controller.ping()
            bridge_present = pong is not None

            if not bridge_present:
                LOGGER.error("绑定失败：connection=%s reason=%s detail=%s",
                             status.get("connection_state"), status.get("reason"),
                             status.get("detail"))
                if args.once:
                    return 1
                time.sleep(5.0)
                continue

            LOGGER.info("Hook 已驻留 pid=%s lua_ready=%s status: %s",
                        pid, pong.get("lua_ready") if pong else None, describe_status(status))
            if status.get("reason") and status.get("detail"):
                LOGGER.info("  detail=%s", status.get("detail"))
            if args.once:
                return 0
            last_signature = status_signature(status)
            next_status = time.monotonic() + status_interval if status_interval else 0.0

            while identity_alive(identity) and not timed_out():
                time.sleep(interval)
                if controller.ping() is None:
                    LOGGER.warning("目标 pid=%s 的 Hook 心跳中断。", pid)
                    break
                now = time.monotonic()
                if status_interval and now >= next_status:
                    try:
                        current = service.status()
                    except Exception as exc:  # noqa: BLE001 - keep supervisor alive
                        LOGGER.warning("状态查询异常：%s: %s", type(exc).__name__, exc)
                    else:
                        signature = status_signature(current)
                        if signature != last_signature:
                            LOGGER.info("状态变化：%s", describe_status(current))
                            if current.get("reason"):
                                LOGGER.info("  detail=%s", current.get("detail"))
                            last_signature = signature
                    next_status = now + status_interval

            if explicit:
                LOGGER.info("固定目标 pid=%s 已退出或达到运行时限。", pid)
                return 0
            if identity_alive(identity):
                LOGGER.warning("与目标 pid=%s 的连接中断，准备重连。", pid)
                time.sleep(min(1.0, interval))
            else:
                LOGGER.info("游戏进程 pid=%s 已退出；继续等待重启。", pid)
                time.sleep(min(1.0, interval))
    except KeyboardInterrupt:
        LOGGER.info("收到 Ctrl+C，绑定器停止。auratab.dll 仍保留在游戏进程中直到该进程退出。")
        return 0
    LOGGER.info("达到运行时限，绑定器退出。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
