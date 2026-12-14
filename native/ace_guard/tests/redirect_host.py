"""Host used to validate the LoadLibraryExW redirect before touching the game."""

from __future__ import annotations

import ctypes
import json
import os
import sys
import time
from pathlib import Path


def main() -> int:
    source_dll = Path(sys.argv[1])
    ready_file = Path(sys.argv[2])
    go_file = Path(sys.argv[3])
    result_file = Path(sys.argv[4])

    ready_file.write_text("ready", encoding="utf-8")
    (ready_file.parent / "host.pid").write_text(str(os.getpid()), encoding="ascii")
    while not go_file.exists():
        time.sleep(0.02)

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetModuleFileNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint]
    kernel32.GetModuleFileNameW.restype = ctypes.c_uint

    keepalive = ctypes.WinDLL("kernel32.dll", use_last_error=True)
    kernelbase = ctypes.WinDLL("kernelbase.dll", use_last_error=True)
    kernelbase.LoadLibraryExW.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_uint]
    kernelbase.LoadLibraryExW.restype = ctypes.c_void_p
    target_address = ctypes.cast(kernelbase.LoadLibraryExW, ctypes.c_void_p).value
    patch_prefix = ctypes.string_at(target_address, 16).hex()

    loaded_handle = kernelbase.LoadLibraryExW(str(source_dll), None, 0)
    buf = ctypes.create_unicode_buffer(32768)
    kernel32.GetModuleFileNameW(loaded_handle, buf, len(buf))

    result = {
        "requested": str(source_dll),
        "loaded_path": buf.value,
        "kernelbase_loadlibraryexw": hex(target_address),
        "kernelbase_patch_prefix": patch_prefix,
        "kernel32_handle": int(keepalive._handle),
        "loaded_handle": int(loaded_handle or 0),
    }
    result_file.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    time.sleep(0.3)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
