"""Fingerprint a client binary: section headers, sample bytes, entropy, exports."""
from __future__ import annotations

import math
import struct
import sys
from pathlib import Path

DEFAULT = (r"D:\game\SilverPalaceLauncherCN\Silver Palace\SilverPalace\Binaries\Win64"
           r"\SilverPalaceClient-Win64-Shipping.exe")


def entropy(blob: bytes) -> float:
    if not blob:
        return 0.0
    counts = [0] * 256
    for b in blob:
        counts[b] += 1
    total = len(blob)
    return -sum((c / total) * math.log2(c / total) for c in counts if c)


def main(path: str) -> int:
    data = Path(path).read_bytes()
    pe_off = struct.unpack_from("<I", data, 0x3C)[0]
    assert data[pe_off:pe_off + 4] == b"PE\0\0"
    nsec, = struct.unpack_from("<H", data, pe_off + 6)
    opt_size, = struct.unpack_from("<H", data, pe_off + 20)
    opt = pe_off + 24
    magic = struct.unpack_from("<H", data, opt)[0]
    image_base = struct.unpack_from("<Q", data, opt + 24)[0] if magic == 0x20B else struct.unpack_from("<I", data, opt + 28)[0]
    entry = struct.unpack_from("<I", data, opt + 16)[0]
    print(f"magic {magic:#x} imagebase {image_base:#x} entry_rva {entry:#x} sections {nsec} optsize {opt_size}")
    sec_off = opt + opt_size
    print(f"{'raw name':18} {'va':>12} {'vsize':>10} {'rawptr':>10} {'rawsize':>10} {'chars':>10}  ent(file)  head")
    for i in range(nsec):
        off = sec_off + i * 40
        raw_name = data[off:off + 8]
        vsize, va, rawsize, rawptr = struct.unpack_from("<IIII", data, off + 8)
        chars, = struct.unpack_from("<I", data, off + 36)
        sample = data[rawptr:rawptr + 512]
        head = " ".join(f"{b:02x}" for b in sample[:24])
        print(f"{raw_name.hex():18} {image_base + va:>12x} {vsize:>10x} {rawptr:>10x} {rawsize:>10x} {chars:>10x}  {entropy(sample):8.3f}  {head}")
    # export table
    exp_rva, exp_size = struct.unpack_from("<II", data, opt + 112)
    print(f"export dir rva={exp_rva:#x} size={exp_size:#x}")
    if exp_rva:
        try:
            secoff = None
            for i in range(nsec):
                off = sec_off + i * 40
                vsize, va, rawsize, rawptr = struct.unpack_from("<IIII", data, off + 8)
                if va <= exp_rva < va + max(vsize, rawsize):
                    secoff = exp_rva - va + rawptr
                    break
            if secoff:
                nfuncs, nnames = struct.unpack_from("<II", data, secoff + 20)
                print(f"exports: {nfuncs} functions, {nnames} names")
                name_rva = struct.unpack_from("<I", data, secoff + 32)[0]
                print(f"name table rva {name_rva:#x}")
        except Exception as exc:
            print("export parse:", exc)
    # imports
    imp_rva, imp_size = struct.unpack_from("<II", data, opt + 104)
    print(f"import dir rva={imp_rva:#x} size={imp_size:#x}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else DEFAULT))
