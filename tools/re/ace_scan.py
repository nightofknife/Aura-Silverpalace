"""Static recon of a loaded protection module (read-only).

    python tools/re/ace_scan.py --dll <ACE-Base64.dll> --strings
    python tools/re/ace_scan.py --dll <...> --sentinel DEADC0DE
    python tools/re/ace_scan.py --dll <...> --imports
    python tools/re/ace_scan.py --dll <...> --xrefs 0x180123456
"""
from __future__ import annotations

import argparse
import struct
import sys
from pathlib import Path

import capstone
import numpy as np
import pefile

DEFAULT = (r"D:\game\SilverPalaceLauncherCN\Silver Palace\SilverPalace\Binaries\Win64"
           r"\AntiCheatExpert\ACE-Base64.dll")

INTERESTING = [
    # thread creation / injection surface
    "NtCreateThreadEx", "NtCreateThread", "CreateRemoteThread", "CreateRemoteThreadEx",
    "RtlCreateUserThread", "NtQueueApcThread", "QueueUserAPC", "SetThreadContext",
    "NtSetContextThread", "SuspendThread", "NtSuspendThread",
    # module loading surface
    "LdrLoadDll", "LdrRegisterDllNotification", "NtMapViewOfSection", "MapViewOfFile",
    "LoadLibraryExW", "LoadLibraryW", "LdrGetDllHandle",
    # memory surface
    "NtWriteVirtualMemory", "WriteProcessMemory", "NtProtectVirtualMemory",
    "VirtualProtectEx", "NtAllocateVirtualMemory", "VirtualAllocEx",
    # detours
    "DetourAttach", "DetourTransactionBegin", "DetourUpdateThread", "DetourDetour",
    # generic
    "ACE-Base64", "anticheat", "AntiCheat", "0DEADC0DE", "DEADC0DE",
]


class Image:
    def __init__(self, path: Path):
        self.path = path
        self.pe = pefile.PE(str(path), fast_load=True)
        self.base = self.pe.OPTIONAL_HEADER.ImageBase
        self.sections = []
        for index, s in enumerate(self.pe.sections):
            try:
                entropy = s.get_entropy()
            except Exception:
                entropy = 0.0
            self.sections.append(dict(
                index=index, name=s.Name.rstrip(b"\x00").decode("latin-1"),
                va=self.base + s.VirtualAddress, vsize=s.Misc_VirtualSize,
                raw=s.PointerToRawData, rawsize=s.SizeOfRawData,
                flags=s.Characteristics, entropy=entropy))
        self._blobs: dict[int, bytes] = {}
        self._md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_64)

    def section_of(self, va: int):
        for s in self.sections:
            if s["va"] <= va < s["va"] + max(s["vsize"], s["rawsize"]):
                return s
        return None

    def blob(self, s) -> bytes:
        if s["index"] not in self._blobs:
            with open(self.path, "rb") as fh:
                fh.seek(s["raw"])
                self._blobs[s["index"]] = fh.read(s["rawsize"])
        return self._blobs[s["index"]]

    def read(self, va: int, size: int) -> bytes:
        s = self.section_of(va)
        if not s:
            return b""
        off = va - s["va"]
        return self.blob(s)[off:off + size]

    def find_bytes(self, needle: bytes) -> list[int]:
        hits = []
        for s in self.sections:
            if not s["rawsize"]:
                continue
            blob = self.blob(s)
            pos = blob.find(needle)
            while pos >= 0:
                hits.append(s["va"] + pos)
                pos = blob.find(needle, pos + 1)
        return hits

    def find_text(self, text: str) -> dict[str, list[int]]:
        out = {}
        for label, needle in (("ascii", text.encode("ascii", "ignore")),
                              ("utf16", text.encode("utf-16-le"))):
            if not needle:
                continue
            hits = self.find_bytes(needle)
            if hits:
                out[label] = hits
        return out

    def xrefs(self, target: int) -> list[int]:
        hits = []
        for s in self.sections:
            if not (s["flags"] & 0x20000000) or not s["rawsize"]:
                continue
            arr = np.frombuffer(self.blob(s), dtype=np.uint8)
            for shift in range(4):
                sub = arr[shift:]
                n = (sub.size // 4) * 4
                if n <= 0:
                    continue
                disp = np.frombuffer(sub[:n].tobytes(), dtype="<i4").astype(np.int64)
                positions = s["va"] + shift + np.arange(n // 4, dtype=np.int64) * 4
                for pos in positions[np.nonzero(positions + 4 + disp == target)[0]]:
                    hits.append(int(pos))
        return sorted(set(hits))

    def context(self, va: int, before: int = 32, after: int = 48) -> str:
        lines = []
        for insn in self._md.disasm(self.read(va - before, before + after), va - before):
            marker = "  <<<" if insn.address <= va < insn.address + insn.size else ""
            lines.append(f"    {insn.address:#x}: {insn.mnemonic} {insn.op_str}{marker}")
        return "\n".join(lines)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dll", default=DEFAULT)
    ap.add_argument("--strings", action="store_true")
    ap.add_argument("--imports", action="store_true")
    ap.add_argument("--sentinel", default="")
    ap.add_argument("--pattern", default="")
    ap.add_argument("--xrefs", default="")
    ap.add_argument("--sections", action="store_true")
    args = ap.parse_args(argv)

    img = Image(Path(args.dll))
    print(f"{Path(args.dll).name}  base {img.base:#x}  {Path(args.dll).stat().st_size:,} bytes")

    if args.sections:
        print(f"{'name':10} {'va':>12} {'vsize':>10} {'entropy':>8}")
        for s in img.sections:
            print(f"{s['name']:10} {s['va']:>12x} {s['vsize']:>10x} {s['entropy']:8.3f}")

    if args.strings:
        print("\n== interesting strings")
        for text in INTERESTING:
            hits = img.find_text(text)
            if hits:
                summary = ", ".join(f"{kind}x{len(vas)} @ {vas[0]:#x}"
                                    for kind, vas in hits.items())
                print(f"  {text:28} {summary}")

    if args.imports:
        print("\n== imports")
        try:
            img.pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"]])
            for entry in img.pe.DIRECTORY_ENTRY_IMPORT:
                names = [imp.name.decode() if imp.name else f"ord{imp.ordinal}"
                         for imp in entry.imports]
                interesting = [n for n in names if any(k.lower() in (n or "").lower()
                                                      for k in ("thread", "load", "map", "protect",
                                                                "write", "allocate", "hook", "detour",
                                                                "context", "apc"))]
                print(f"  {entry.dll.decode():28} {len(names):4} imports"
                      f"{'  -> ' + ', '.join(interesting[:8]) if interesting else ''}")
        except Exception as exc:
            print(f"  import parse failed: {exc}")

    if args.sentinel:
        value = int(args.sentinel, 16)
        needle = struct.pack("<I", value)
        print(f"\n== sentinel {args.sentinel} ({needle.hex()})")
        for va in img.find_bytes(needle):
            print(f"  {va:#x} section {img.section_of(va)['name']}")
            print(img.context(va))
        # also the mov eax, imm32 form is covered by the same bytes

    if args.pattern:
        needle = bytes.fromhex(args.pattern)
        print(f"\n== pattern {args.pattern} ({len(img.find_bytes(needle))} hits)")
        for va in img.find_bytes(needle)[:20]:
            print(f"  {va:#x} {img.section_of(va)['name']}")

    if args.xrefs:
        target = int(args.xrefs, 16)
        hits = img.xrefs(target)
        print(f"\n== xrefs to {target:#x}: {len(hits)}")
        for va in hits[:20]:
            print(f"  {va:#x}")
            print(img.context(va))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
