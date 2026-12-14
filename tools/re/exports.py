"""Dump export names from a client binary (read-only)."""
from __future__ import annotations

import struct
import sys
from pathlib import Path

DEFAULT = (r"D:\game\SilverPalaceLauncherCN\Silver Palace\SilverPalace\Binaries\Win64"
           r"\SilverPalaceClient-Win64-Shipping.exe")


def va_to_off(data: bytes, sections, rva: int) -> int | None:
    for va, vsize, rawptr, rawsize in sections:
        if va <= rva < va + max(vsize, rawsize):
            return rva - va + rawptr
    return None


def main(path: str, limit: int = 0) -> int:
    data = Path(path).read_bytes()
    pe_off = struct.unpack_from("<I", data, 0x3C)[0]
    nsec, = struct.unpack_from("<H", data, pe_off + 6)
    opt_size, = struct.unpack_from("<H", data, pe_off + 20)
    opt = pe_off + 24
    sections = []
    sec_off = opt + opt_size
    for i in range(nsec):
        off = sec_off + i * 40
        vsize, va, rawsize, rawptr = struct.unpack_from("<IIII", data, off + 8)
        sections.append((va, vsize, rawptr, rawsize))
    exp_rva, exp_size = struct.unpack_from("<II", data, opt + 112)
    if not exp_rva:
        print("no exports")
        return 0
    base = va_to_off(data, sections, exp_rva)
    assert base is not None
    nfuncs, nnames = struct.unpack_from("<II", data, base + 20)
    funcs_rva, names_rva, ords_rva = struct.unpack_from("<III", data, base + 28)
    funcs = va_to_off(data, sections, funcs_rva)
    names = va_to_off(data, sections, names_rva)
    ords = va_to_off(data, sections, ords_rva)
    print(f"functions={nfuncs} names={nnames}")
    for i in range(nnames if not limit else min(nnames, limit)):
        nrva, = struct.unpack_from("<I", data, names + i * 4)
        ordv, = struct.unpack_from("<H", data, ords + i * 2)
        noff = va_to_off(data, sections, nrva)
        end = data.index(b"\0", noff)
        name = data[noff:end].decode("utf-8", "replace")
        frva, = struct.unpack_from("<I", data, funcs + ordv * 4)
        print(f"{ordv:5d} {frva:#010x} {name}")
    return 0


if __name__ == "__main__":
    lim = int(sys.argv[2]) if len(sys.argv) > 2 else 0
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else DEFAULT, lim))
