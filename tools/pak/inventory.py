"""Compact inventory: which paks decrypt with the supplied key, and which need
a different key slot.

    python tools/pak/inventory.py --key 0x3389... [--all] [--json out.json]
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paklib  # noqa: E402

GAME = Path(r"D:\game\SilverPalaceLauncherCN\Silver Palace\SilverPalace")
PAK_DIRS = [GAME / "Content" / "Paks", GAME / "Saved" / "PersistentDownloadDir" / "Paks"]


def collect(roots: list[Path]) -> list[Path]:
    paks: list[Path] = []
    for root in roots:
        if root.is_dir():
            paks.extend(sorted(root.rglob("*.pak")))
    return paks


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--key", default="")
    ap.add_argument("--key-file", default="")
    ap.add_argument("--dir", action="append", default=[])
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--json", default="")
    args = ap.parse_args(argv)

    key = None
    if args.key_file:
        key = paklib.load_key(Path(args.key_file).read_text(encoding="utf-8"))
    elif args.key:
        key = paklib.load_key(args.key)

    paks = collect([Path(d) for d in args.dir] or PAK_DIRS)
    rows = []
    verdicts = Counter()
    for path in paks:
        row = {"file": path.name, "dir": path.parent.name, "size": path.stat().st_size}
        try:
            info = paklib.read_pak_info(path)
        except paklib.PakError as exc:
            row.update(verdict="no-info", error=str(exc))
            verdicts["no-info"] += 1
            rows.append(row)
            continue
        row.update(version=info.version, index_offset=info.index_offset,
                   index_size=info.index_size, encrypted=info.encrypted_index,
                   key_guid=info.encryption_key_guid.hex(),
                   methods=info.compression_methods)
        if not info.encrypted_index:
            row["verdict"] = "plain-index"
            verdicts["plain-index"] += 1
            rows.append(row)
            continue
        if any(info.encryption_key_guid):
            row["verdict"] = "other-key"
            verdicts["other-key"] += 1
            rows.append(row)
            continue
        try:
            blob = paklib.read_index(path, info, key)
        except paklib.PakError as exc:
            row.update(verdict="error", error=str(exc))
            verdicts["error"] += 1
            rows.append(row)
            continue
        if blob.hash_ok_plain:
            row["verdict"] = "ok"
            row["mount"] = _mount_of(blob.plain)
            verdicts["ok"] += 1
        elif blob.hash_ok_raw:
            row["verdict"] = "ok-unencrypted"
            verdicts["ok-unencrypted"] += 1
        else:
            row["verdict"] = "bad-key"
            row["head"] = blob.plain[:16].hex()
            verdicts["bad-key"] += 1
        rows.append(row)

    print(f"paks: {len(paks)}")
    for key_name, count in sorted(verdicts.items()):
        print(f"  {key_name:16} {count}")

    if args.all:
        for row in rows:
            print(f"  {row['verdict']:14} {row['file']:60} "
                  f"idx={row.get('index_size', '-')} guid={row.get('key_guid', '-')[:16]} "
                  f"mount={row.get('mount', '')}")
    if args.json:
        Path(args.json).write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"report: {args.json}")
    return 0


def _mount_of(plain: bytes) -> str:
    import struct
    if len(plain) < 4:
        return ""
    (length,) = struct.unpack_from("<i", plain, 0)
    if 0 < length < 512 and 4 + length <= len(plain):
        return plain[4:4 + length].rstrip(b"\x00").decode("latin-1", "replace")
    return ""


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
