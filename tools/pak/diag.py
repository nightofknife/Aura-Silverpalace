"""Per-file diagnosis of FPakInfo / index decryption for one or more paks."""
from __future__ import annotations

import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paklib  # noqa: E402

GAME = Path(r"D:\game\SilverPalaceLauncherCN\Silver Palace\SilverPalace")
PAK_DIRS = [GAME / "Content" / "Paks", GAME / "Saved" / "PersistentDownloadDir" / "Paks"]


def find(name: str) -> Path | None:
    for root in PAK_DIRS:
        for candidate in root.rglob(name):
            return candidate
    return None


def main(argv: list[str]) -> int:
    key = paklib.load_key(argv[0]) if argv and argv[0].startswith("0x") else None
    names = argv[1:] if key else argv
    for name in names:
        path = find(name) if not Path(name).exists() else Path(name)
        if path is None:
            print(f"{name}: not found")
            continue
        size = path.stat().st_size
        with path.open("rb") as handle:
            handle.seek(max(0, size - 8192))
            tail = handle.read()
        positions = []
        start = 0
        while True:
            at = tail.find(paklib.MAGIC_BYTES, start)
            if at < 0:
                break
            positions.append(at)
            start = at + 1
        print(f"\n== {path.name}")
        print(f"   path {path}")
        print(f"   size {size:,}  tail_magic_positions {[(len(tail) - p) for p in positions]} "
              f"(distance from EOF)")
        print(f"   last 48 bytes: {tail[-48:].hex()}")
        try:
            info = paklib.read_pak_info(path)
            print(f"   info: v{info.version}({info.version_name}) enc={info.encrypted_index} "
                  f"index@{info.index_offset}+{info.index_size} methods={info.compression_methods}")
        except paklib.PakError as exc:
            print(f"   info: {exc}")
            continue
        try:
            blob = paklib.read_index(path, info, key)
            print(f"   sha1 raw={blob.hash_ok_raw} plain={blob.hash_ok_plain}")
            head = blob.plain[:48]
            print(f"   plain head: {head.hex()}")
            print(f"   plain text: {''.join(chr(b) if 32 <= b < 127 else '.' for b in blob.plain[:96])}")
        except paklib.PakError as exc:
            print(f"   index: {exc}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
