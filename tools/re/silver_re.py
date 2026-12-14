"""Static locator for the Unreal input seam in a shipped UE5 client.

Reads the PE on disk only. It never opens the game process and never writes to
the installation. This client renames every section to ".std" and strips
imports, so sections are selected by index and by content flags, never by name.

    python tools/re/silver_re.py strings UnrealWindow
    python tools/re/silver_re.py xrefs 0x1491668f0 --limit 20
    python tools/re/silver_re.py disasm 0x1400abc00 --count 64
    python tools/re/silver_re.py find-call 0x1400abc00 --slot 0x1b8

Addresses are VA (image base included).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import capstone
import numpy as np
import pefile

EXE = Path(r"D:\game\SilverPalaceLauncherCN\Silver Palace\SilverPalace\Binaries\Win64"
           r"\SilverPalaceClient-Win64-Shipping.exe")


class Image:
    def __init__(self, path: Path):
        self.path = path
        self.pe = pefile.PE(str(path), fast_load=True)
        self.base = self.pe.OPTIONAL_HEADER.ImageBase
        self.sections: list[dict] = []
        for idx, s in enumerate(self.pe.sections):
            try:
                ent = s.get_entropy()
            except Exception:
                ent = 0.0
            self.sections.append(dict(
                idx=idx, va=self.base + s.VirtualAddress, vsize=s.Misc_VirtualSize,
                raw=s.PointerToRawData, rawsize=s.SizeOfRawData,
                flags=s.Characteristics, entropy=ent))
        self._blobs: dict[int, bytes] = {}
        self._arrays: dict[int, np.ndarray] = {}
        self._md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_64)
        self._md.detail = True

    # ---------- sections ----------
    def section_index(self, va: int) -> int | None:
        for s in self.sections:
            span = max(s["vsize"], s["rawsize"])
            if s["va"] <= va < s["va"] + span:
                return s["idx"]
        return None

    def indexed(self) -> list[dict]:
        return [s for s in self.sections if s["rawsize"] and s["entropy"] > 0.05]

    def code_sections(self) -> list[dict]:
        return [s for s in self.sections if s["rawsize"] and (s["flags"] & 0x20000000)]

    def blob(self, idx: int) -> bytes:
        if idx not in self._blobs:
            s = self.sections[idx]
            with open(self.path, "rb") as fh:
                fh.seek(s["raw"])
                self._blobs[idx] = fh.read(s["rawsize"])
        return self._blobs[idx]

    def u8(self, idx: int) -> np.ndarray:
        if idx not in self._arrays:
            self._arrays[idx] = np.frombuffer(self.blob(idx), dtype=np.uint8)
        return self._arrays[idx]

    def read(self, va: int, size: int) -> bytes:
        idx = self.section_index(va)
        if idx is None:
            return b""
        off = va - self.sections[idx]["va"]
        return self.blob(idx)[off:off + size]

    # ---------- search ----------
    def find(self, needle: bytes) -> list[int]:
        hits = []
        for s in self.indexed():
            blob = self.blob(s["idx"])
            pos = blob.find(needle)
            while pos >= 0:
                hits.append(s["va"] + pos)
                pos = blob.find(needle, pos + 1)
        return hits

    def xrefs(self, target: int) -> list[int]:
        """Instruction addresses whose RIP-relative disp4 resolves to target."""
        hits = []
        for s in self.code_sections():
            arr = self.u8(s["idx"])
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

    # ---------- disassembly ----------
    def disasm(self, va: int, count: int):
        data = self.read(va, 16 * count)
        return list(self._md.disasm(data, va))[:count]

    def instr_ending_at(self, end_va: int, window: int = 15):
        start = end_va - window
        for insn in self._md.disasm(self.read(start, window), start):
            if insn.address + insn.size == end_va:
                return insn
        return None

    def function_bounds(self, va: int, limit: int = 4000):
        """Walk forward to the first ret/int3/int 3 boundary and back to the prologue."""
        start = va
        for _ in range(limit):
            data = self.read(start - 15, 15)
            insn = None
            for cand in self._md.disasm(data, start - 15):
                if cand.address + cand.size == start:
                    insn = cand
                    break
            break
        return start


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--exe", default=str(EXE))
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("strings"); s.add_argument("text"); s.add_argument("--enc", default="both", choices=["both", "utf16", "ascii"])
    x = sub.add_parser("xrefs"); x.add_argument("va", type=lambda v: int(v, 0)); x.add_argument("--limit", type=int, default=30)
    d = sub.add_parser("disasm"); d.add_argument("va", type=lambda v: int(v, 0)); d.add_argument("--count", type=int, default=64)
    f = sub.add_parser("find-call"); f.add_argument("va", type=lambda v: int(v, 0)); f.add_argument("--slot", default="")
    f.add_argument("--count", type=int, default=4000)
    c = sub.add_parser("sections")
    a = ap.parse_args(argv)

    img = Image(Path(a.exe))
    print(f"image base {img.base:#x}  sections {len(img.sections)}")
    if a.cmd == "sections":
        for s0 in img.sections:
            print(f"  [{s0['idx']:2}] va={s0['va']:#x} vsize={s0['vsize']:#x} raw={s0['raw']:#x} "
                  f"rawsize={s0['rawsize']:#x} flags={s0['flags']:#x} entropy={s0['entropy']:.3f}")
    elif a.cmd == "strings":
        for enc, needle in (("utf16", a.text.encode("utf-16-le")), ("ascii", a.text.encode("ascii"))):
            if a.enc not in ("both", enc):
                continue
            hits = img.find(needle)
            print(f"{enc} hits {len(hits)}")
            for va in hits[:40]:
                print(f"  {enc} {va:#x} section[{img.section_index(va)}]")
    elif a.cmd == "xrefs":
        hits = img.xrefs(a.va)
        print(f"xrefs {len(hits)}")
        for va in hits[: a.limit]:
            insn = img.instr_ending_at(va + 4)
            tag = f"{insn.mnemonic} {insn.op_str}" if insn else "?"
            print(f"  {va:#x}  {tag}")
    elif a.cmd == "disasm":
        for insn in img.disasm(a.va, a.count):
            print(f"{insn.address:#x}: {insn.bytes.hex():<20} {insn.mnemonic} {insn.op_str}")
    elif a.cmd == "find-call":
        for insn in img.disasm(a.va, a.count):
            if insn.mnemonic != "call" or not insn.op_str.startswith("qword ptr ["):
                continue
            if a.slot and f"+ {a.slot}]" not in insn.op_str:
                continue
            print(f"{insn.address:#x}: {insn.bytes.hex():<20} {insn.mnemonic} {insn.op_str}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
