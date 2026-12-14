"""Validate the pak key: parse FPakInfo, decrypt the index, check the SHA-1.

    python tools/pak/probe.py --key 0x3389...
    python tools/pak/probe.py --key-file key.txt --dump-index 0
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paklib  # noqa: E402

GAME = Path(r"D:\game\SilverPalaceLauncherCN\Silver Palace\SilverPalace")
PAK_DIRS = [GAME / "Content" / "Paks", GAME / "Saved" / "PersistentDownloadDir" / "Paks"]


def find_paks() -> list[Path]:
    paks: list[Path] = []
    for root in PAK_DIRS:
        if root.is_dir():
            paks.extend(sorted(root.rglob("*.pak")))
    return paks


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--key", default="")
    ap.add_argument("--key-file", default="")
    ap.add_argument("--dump-index", type=int, default=-1, help="write this pak's decrypted index")
    ap.add_argument("--dir", action="append", default=[])
    args = ap.parse_args(argv)

    text = args.key
    if args.key_file:
        text = Path(args.key_file).read_text(encoding="utf-8")
    key = None
    if text.strip():
        key = paklib.load_key(text)
        print(f"key: AES-256 {key.hex()[:16]}... ({len(key)} bytes)")

    roots = [Path(d) for d in args.dir] or PAK_DIRS
    paks: list[Path] = []
    for root in roots:
        if root.is_dir():
            paks.extend(sorted(root.rglob("*.pak")))
    if not paks:
        print("no pak files found")
        return 1

    print(f"paks: {len(paks)}\n")
    header = f"{'file':44} {'ver':>3} {'enc':>3} {'index bytes':>12} {'sha1':>10} {'methods'}"
    print(header)
    print("-" * len(header))
    good = 0
    bad = 0
    for index, path in enumerate(paks):
        try:
            info = paklib.read_pak_info(path)
        except paklib.PakError as exc:
            print(f"{path.name:44} {'--':>3} {'--':>3} {'--':>12} {'--':>10} {exc}")
            continue
        try:
            blob = paklib.read_index(path, info, key)
        except paklib.PakError as exc:
            print(f"{path.name:44} {info.version:>3} {'yes' if info.encrypted_index else 'no':>3} "
                  f"{info.index_size:>12} {'--':>10} {exc}")
            continue
        verdict = "raw" if blob.hash_ok_raw else ("plain" if blob.hash_ok_plain else "FAIL")
        if verdict == "FAIL":
            bad += 1
        else:
            good += 1
        methods = ",".join(info.compression_methods) or "-"
        print(f"{path.name:44} {info.version:>3} {'yes' if info.encrypted_index else 'no':>3} "
              f"{info.index_size:>12} {verdict:>10} {methods}")
        if index == args.dump_index:
            out = Path(__file__).resolve().parent / f"{path.stem}.index.bin"
            out.write_bytes(blob.plain)
            print(f"    index written to {out} ({len(blob.plain)} bytes)")
            print("    head:", blob.plain[:64].hex())
            printable = "".join(chr(b) if 32 <= b < 127 else "." for b in blob.plain[:160])
            print("    text:", printable)
    print(f"\nverified {good}, failed {bad}")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
