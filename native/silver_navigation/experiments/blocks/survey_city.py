"""Sample the full R3.1 Detour extent, preserving links between adjacent bands."""

import argparse
import concurrent.futures
from pathlib import Path
import subprocess
import struct
import json

import numpy as np
from ground import CELL


def extent(folder):
    # Tile bounds are Detour X,Z,Y (metres). World Y has the opposite sign.
    import mmap

    with (
        (folder / "world.bin").open("rb") as f,
        mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data,
    ):
        size = struct.unpack_from("<I", data, 92)[0]
        at = len(data) - size
        magic, version, n = struct.unpack_from("<3I", data, at)
        if magic != 0x4D534554 or version != 1:
            raise ValueError("wrong Detour revision")
        at += 40
        low = []
        high = []
        for _ in range(n):
            ref, length = struct.unpack_from("<II", data, at)
            nv = struct.unpack_from("<I", data, at + 36)[0]
            pts = np.frombuffer(data, "<f4", 3 * nv, at + 108).reshape(-1, 3)[:, [0, 2, 1]] * [
                100.0,
                -100.0,
                100.0,
            ]
            low.append(pts.min(0))
            high.append(pts.max(0))
            at += 8 + length
        if at != len(data):
            raise ValueError("invalid V9 tiles")
        x, y, z = np.floor(np.min(low, axis=0) / 50.0).astype(int) * 50
        X, Y, Z = np.ceil(np.max(high, axis=0) / 50.0).astype(int) * 50
        if z < -168000 or Z > 232000:
            raise ValueError("floors outside survey height")
        return list(map(int, (x, y, X, Y)))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for k in ["bundle", "tools", "work"]:
        ap.add_argument(k, type=Path)
    ap.add_argument("--jobs", type=int, default=5)
    args = ap.parse_args()
    folder = args.bundle / "map"
    exe = args.tools / "sc_block_grid.exe"
    work = args.work / "bands"
    work.mkdir(exist_ok=True, parents=True)
    x, y, X, Y = extent(folder)
    rev = json.loads((folder / "inputs.json").read_bytes())["revision"]
    print(x, y, X, Y, rev, flush=True)
    bands = [(x, t - (50 if t > y else 0), X, min(t + 11000, Y), 50) for t in range(y, Y, 11000)]

    def collect(i):
        dest = work / f"{i:03d}.dat"
        coords = bands[i]
        temp = dest.with_suffix(".tmp")
        done = subprocess.run(
            [exe, folder, temp, *map(str, coords)], check=True, capture_output=True, text=True
        )
        count = int(done.stdout.split()[0])
        if temp.stat().st_size != 84 + count * CELL.itemsize:
            raise RuntimeError("incomplete grid")
        temp.replace(dest)
        print(i, coords, count, flush=True)

    with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
        list(pool.map(collect, sorted(range(len(bands)), key=lambda i: abs(bands[i][1] - 66000))))
    count = 0
    previous = None
    with (args.work / "city.tmp").open("wb") as f:
        f.write(rev.encode() + struct.pack("<5i", x, y, X, Y, 50))
        for i, box in enumerate(bands):
            with (work / f"{i:03d}.dat").open("rb") as src:
                if src.read(84) != rev.encode() + struct.pack("<5i", *box):
                    raise ValueError("unexpected band header")
                data = np.fromfile(src, dtype=CELL)
            cut = 0
            if previous is not None:
                cut = int(np.sum(data["p"][:, 1] < box[1] + 50))
                if (
                    cut != len(previous)
                    or not np.array_equal(data["p"][:cut], previous["p"])
                    or not np.array_equal(data["face"][:cut], previous["face"])
                ):
                    raise ValueError(f"different floor at band boundary {i}")
            adj = data["adj"][cut:]
            adj[adj != 0xFFFFFFFF] += np.uint32(count - cut)
            previous = data[data["p"][:, 1] >= box[3] - 50].copy()
            data[cut:].tofile(f)
            count += len(data) - cut
    (args.work / "city.tmp").replace(args.work / "city.dat")
    print("merged", count, flush=True)


if __name__ == "__main__":
    main()
