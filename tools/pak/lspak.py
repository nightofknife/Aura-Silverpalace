"""List and extract entries from one pak.

    python tools/pak/lspak.py --key 0x... --pak pakchunk0_ScriptRelease-WindowsClient.pak
    python tools/pak/lspak.py --key 0x... --pak <name> --list 20
    python tools/pak/lspak.py --key 0x... --pak <name> --extract "*.luac" --out dir --limit 3
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pakread  # noqa: E402

GAME = Path(r"D:\game\SilverPalaceLauncherCN\Silver Palace\SilverPalace")
ROOTS = [GAME / "Content" / "Paks", GAME / "Saved" / "PersistentDownloadDir" / "Paks"]


def find_pak(name: str) -> Path | None:
    for root in ROOTS:
        for candidate in root.rglob(name):
            return candidate
    return None


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--key", required=True)
    ap.add_argument("--pak", required=True)
    ap.add_argument("--list", type=int, default=10)
    ap.add_argument("--filter", default="")
    ap.add_argument("--extract", action="store_true")
    ap.add_argument("--out", default="")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args(argv)

    key = bytes.fromhex(args.key.removeprefix("0x").removeprefix("0X"))
    path = Path(args.pak) if Path(args.pak).exists() else find_pak(args.pak)
    if path is None:
        print(f"pak not found: {args.pak}")
        return 2
    pak = pakread.Pak(path, key)
    print(f"pak      {path.name}")
    print(f"mount    {pak.mount}")
    print(f"entries  {len(pak.entries)}")
    methods = Counter(e.method for e in pak.entries.values())
    print(f"methods  {dict(methods)}")
    encrypted = sum(1 for e in pak.entries.values() if e.encrypted)
    print(f"encrypted {encrypted}")

    names = sorted(pak.entries)
    if args.filter:
        names = [n for n in names if args.filter.lower() in n.lower()]
    if args.extract:
        out = Path(args.out or r".pytest_tmp\pak-out")
        out.mkdir(parents=True, exist_ok=True)
        done = 0
        for name in names:
            entry = pak.entries[name]
            data = pak.read_data(entry)
            rel = name.split("/")[-1] or "entry.bin"
            target = out / rel
            target.write_bytes(data)
            head = data[:16].hex()
            print(f"  {rel:44} {len(data):>9} bytes  {entry.method:6} enc={int(entry.encrypted)} head={head}")
            done += 1
            if args.limit and done >= args.limit:
                break
        print(f"extracted {done} to {out}")
        return 0

    for name in names[: args.list]:
        entry = pak.entries[name]
        print(f"  {name}")
        print(f"    offset={entry.offset} csize={entry.compressed_size} usize={entry.uncompressed_size} "
              f"method={entry.method} enc={int(entry.encrypted)} blocks={len(entry.blocks)} struct={entry.struct_size}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

