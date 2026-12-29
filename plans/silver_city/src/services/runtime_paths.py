"""Resolve data shared by the CLI and the self-contained Windows desktop."""
from pathlib import Path
import sys


def cache_dir(name: str) -> Path:
    # PyInstaller's _internal tree is replaceable and must never hold receipts.
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parents[1] / "本地数据" / name
    return Path(__file__).resolve().parents[2] / "data/cache" / name


def navigation_node() -> str:
    if not getattr(sys, "frozen", False):
        return "node"
    binary = Path(sys._MEIPASS) / "navigation/node.exe"
    if not binary.is_file():
        raise RuntimeError("缺少寻路运行库，请完整解压助手。")
    return str(binary)
