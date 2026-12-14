"""Temporarily enable Unreal accessibility for one normal launcher startup."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from pathlib import Path
import re
from time import monotonic, sleep

import psutil


CLIENT = "SilverPalaceClient-Win64-Shipping.exe"
SETTING = b"Accessibility.Enable=1"


def enabled_config(data: bytes) -> bytes:
    """Keep unrelated settings, encoding and line endings untouched."""
    if b"\0" in data:
        raise ValueError("Only single-byte and UTF-8 Engine.ini files are supported.")
    if re.search(rb"(?im)^\s*Accessibility\.Enable\s*=\s*(?:1|true)\s*$", data):
        return data
    if re.search(rb"(?im)^\s*Accessibility\.Enable\s*=", data):
        raise ValueError("Engine.ini already sets Accessibility.Enable. Check that value before continuing.")
    newline = b"\r\n" if b"\r\n" in data else b"\n"
    section = re.search(rb"(?im)^\[ConsoleVariables\][ \t]*\r?$", data)
    if section:
        index = section.end()
        if data[index:index + 1] == b"\n":
            index += 1
        else:
            return data + newline + SETTING + newline
        return data[:index] + SETTING + newline + data[index:]
    return data + newline + b"[ConsoleVariables]" + newline + SETTING + newline


@contextmanager
def temporary_accessibility(ini: Path):
    backup = ini.with_name("Engine.ini.aura-backup")
    if backup.exists():
        raise FileExistsError(f"Review the existing backup before continuing: {backup}")
    original = ini.read_bytes()
    updated = enabled_config(original)
    if original == updated:
        yield
        return
    with backup.open("xb") as stream:
        stream.write(original)
    try:
        if ini.read_bytes() != original:
            raise RuntimeError("Engine.ini changed before startup.")
        ini.write_bytes(updated)
        yield
    finally:
        current = ini.read_bytes()
        if current == updated:
            ini.write_bytes(original)
        if ini.read_bytes() != original:
            raise RuntimeError(f"Engine.ini changed externally. Original preserved in {backup}")
        backup.unlink()


def client_running(exe: Path) -> bool:
    for proc in psutil.process_iter(["name"]):
        if (proc.info["name"] or "").casefold() != CLIENT.casefold():
            continue
        try:
            if Path(proc.exe()).resolve() == exe:
                return True
        except psutil.NoSuchProcess:
            continue
    return False


def wait_for_game(exe: Path, timeout: float):
    import win32gui
    import win32process

    deadline = monotonic() + timeout
    while monotonic() < deadline:
        found = []

        def visit(hwnd, _):
            if not win32gui.IsWindowVisible(hwnd) or win32gui.GetClassName(hwnd) != "UnrealWindow":
                return
            pid = win32process.GetWindowThreadProcessId(hwnd)[1]
            try:
                if Path(psutil.Process(pid).exe()).resolve() == exe:
                    found.append(hwnd)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                return

        win32gui.EnumWindows(visit, None)
        if found:
            # Engine configuration has been loaded by the time the client shows
            # its main window. Give startup a moment to finish writing settings.
            sleep(6)
            if client_running(exe):
                return
        sleep(0.5)
    raise TimeoutError("No Silver Palace game window appeared within the startup timeout.")


def prepare(game_dir: Path, timeout: float = 180):
    base = game_dir.resolve(strict=True) / "SilverPalace"
    exe = (base / "Binaries" / "Win64" / CLIENT).resolve(strict=True)
    ini = base / "Saved" / "Config" / "WindowsClient" / "Engine.ini"
    if client_running(exe):
        raise RuntimeError("Game already running. This setting takes effect on the next startup.")
    with temporary_accessibility(ini):
        print("配置就绪，请从官方启动器启动游戏。保持此终端打开，Ctrl+C 可取消并恢复配置。", flush=True)
        wait_for_game(exe, timeout)
    print("游戏已启动，原始 Engine.ini 已核对。请运行 bridge_status 检查按钮支持。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("game_dir", type=Path, help="Directory containing SilverPalaceClient.exe")
    parser.add_argument("--timeout", type=float, default=180, help="Launch timeout in seconds")
    args = parser.parse_args()
    prepare(args.game_dir, args.timeout)
