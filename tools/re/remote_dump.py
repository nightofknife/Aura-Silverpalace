"""Dump the mapped image of a running process with ReadProcessMemory only.

The client's on-disk .text is encrypted and its loader refuses foreign threads,
so the injected dumper cannot run. Reading the already-mapped image from an
elevated process needs no code in the target at all.

    python tools/re/remote_dump.py --pid 32648 --out dump.bin [--base 0x...]
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as w
import subprocess
import sys
from pathlib import Path

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.OpenProcess.restype = w.HANDLE
k32.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
k32.ReadProcessMemory.restype = w.BOOL
k32.ReadProcessMemory.argtypes = [w.HANDLE, w.LPCVOID, w.LPVOID, ctypes.c_size_t,
                                  ctypes.POINTER(ctypes.c_size_t)]
k32.VirtualQueryEx.restype = ctypes.c_size_t
k32.VirtualQueryEx.argtypes = [w.HANDLE, w.LPCVOID, ctypes.c_void_p, ctypes.c_size_t]
k32.CloseHandle.argtypes = [w.HANDLE]

PROCESS_VM_READ = 0x0010
PROCESS_QUERY_INFORMATION = 0x0400
MEM_COMMIT = 0x1000


class MEMORY_BASIC_INFORMATION64(ctypes.Structure):
    _fields_ = [("BaseAddress", ctypes.c_ulonglong), ("AllocationBase", ctypes.c_ulonglong),
                ("AllocationProtect", w.DWORD), ("__alignment1", w.DWORD),
                ("RegionSize", ctypes.c_ulonglong), ("State", w.DWORD),
                ("Protect", w.DWORD), ("Type", w.DWORD), ("__alignment2", w.DWORD)]


def find_module(pid: int, name: str) -> tuple[int, int]:
    """base, size via PowerShell (no psapi dependency here)."""
    script = (f"$m=(Get-Process -Id {pid}).Modules | Where-Object {{$_.ModuleName -eq '{name}'}};"
              "if($m){\"$([int64]$m.BaseAddress) $($m.ModuleMemorySize)\"}")
    out = subprocess.run(["powershell", "-NoProfile", "-Command", script],
                         capture_output=True, text=True, timeout=60).stdout.strip()
    if not out:
        raise SystemExit(f"module {name} not found in pid {pid}")
    base, size = out.split()
    return int(base), int(size)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pid", type=int, required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--base", default="")
    ap.add_argument("--size", default="")
    ap.add_argument("--module", default="SilverPalaceClient-Win64-Shipping.exe")
    ap.add_argument("--chunk", type=int, default=1 << 22)
    args = ap.parse_args(argv)

    if args.base:
        base, size = int(args.base, 0), int(args.size, 0)
    else:
        base, size = find_module(args.pid, args.module)
    print(f"module base {base:#x} size {size:#x}")

    handle = k32.OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION, False, args.pid)
    if not handle:
        raise SystemExit(f"OpenProcess failed: {ctypes.get_last_error()}")

    out = Path(args.out)
    mbi = MEMORY_BASIC_INFORMATION64()
    readable = 0
    blocked = 0
    NOACCESS = 0x01
    GUARD = 0x100
    with out.open("wb") as fh:
        cursor = base
        end = base + size
        piece = 1 << 20
        buffer = (ctypes.c_char * piece)()
        while cursor < end:
            mbi_size = ctypes.sizeof(mbi)
            if not k32.VirtualQueryEx(handle, ctypes.c_void_p(cursor), ctypes.byref(mbi), mbi_size):
                print(f"  query failed at {cursor:#x}, skipping 0x1000")
                fh.write(b"\x00" * 0x1000)
                blocked += 0x1000
                cursor += 0x1000
                continue
            region_end = min(mbi.BaseAddress + mbi.RegionSize, end)
            span = region_end - cursor
            usable = mbi.State == MEM_COMMIT and not (mbi.Protect & (NOACCESS | GUARD))
            if not usable:
                reason = "free" if mbi.State != MEM_COMMIT else f"protect={mbi.Protect:#x}"
                print(f"  hole {cursor:#x} +{span:#x} ({reason})")
                fh.write(b"\x00" * span)
                blocked += span
                cursor = region_end
                continue
            while cursor < region_end:
                want = min(piece, region_end - cursor)
                got = ctypes.c_size_t(0)
                ok = k32.ReadProcessMemory(handle, ctypes.c_void_p(cursor), buffer, want,
                                           ctypes.byref(got))
                if ok and got.value:
                    fh.write(buffer.raw[:got.value])
                    readable += got.value
                    cursor += got.value
                    continue
                # A single unreadable page inside an otherwise readable region.
                err = ctypes.get_last_error()
                print(f"  unreadable {cursor:#x} +{want:#x} (err {err})")
                fh.write(b"\x00" * want)
                blocked += want
                cursor += want
    k32.CloseHandle(handle)
    total = out.stat().st_size
    print(f"written {total:,} bytes (read {readable:,}, holes {blocked:,}) -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
