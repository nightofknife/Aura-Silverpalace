"""Print PE header facts for a client binary (read-only)."""
from __future__ import annotations

import pathlib
import sys

import pefile

DEFAULT = (r"D:\game\SilverPalaceLauncherCN\Silver Palace\SilverPalace\Binaries\Win64"
           r"\SilverPalaceClient-Win64-Shipping.exe")


def main(path: str) -> int:
    pe = pefile.PE(path, fast_load=True)
    print(f"file      {path}")
    print(f"machine   {pe.FILE_HEADER.Machine:#x}  characteristics {pe.FILE_HEADER.Characteristics:#x}")
    print(f"timestamp {pe.FILE_HEADER.TimeDateStamp}  subsystem {pe.OPTIONAL_HEADER.Subsystem}")
    print(f"dllchars  {pe.OPTIONAL_HEADER.DllCharacteristics:#x}  imagebase {pe.OPTIONAL_HEADER.ImageBase:#x}")
    print(f"entry     {pe.OPTIONAL_HEADER.ImageBase + pe.OPTIONAL_HEADER.AddressOfEntryPoint:#x}")
    print(f"size      {pathlib.Path(path).stat().st_size:,} bytes")
    print(f"{'name':10} {'va':>14} {'vsize':>14} {'raw':>14} {'rawsize':>14} {'flags':>12}  entropy")
    for s in pe.sections:
        name = s.Name.rstrip(b"\x00").decode("latin-1")
        try:
            ent = s.get_entropy()
        except Exception:
            ent = float("nan")
        print(f"{name:10} {s.VirtualAddress + pe.OPTIONAL_HEADER.ImageBase:>14} {s.Misc_VirtualSize:>14} "
              f"{s.PointerToRawData:>14} {s.SizeOfRawData:>14} {s.Characteristics:>12}  {ent:.3f}")
    try:
        pe.parse_data_directories()
        print("directories present:", [d.name for d in pe.OPTIONAL_HEADER.DATA_DIRECTORY if d.VirtualAddress])
        for d in pe.OPTIONAL_HEADER.DATA_DIRECTORY:
            if d.VirtualAddress:
                print(f"  {d.name:24} rva={d.VirtualAddress:#x} size={d.Size:#x}")
    except Exception as exc:  # pragma: no cover
        print("directory parse failed:", exc)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else DEFAULT))
