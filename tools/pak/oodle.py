"""Python side of the Oodle bridge: one Node process per batch of blocks."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
# The bridge lives beside node_modules: ESM resolution ignores NODE_PATH, and
# ooz-wasm is an ESM package imported by bare name.
NODE_DIR = HERE / "node"
BRIDGE = NODE_DIR / "oodle.mjs"
NODE_MODULES = NODE_DIR / "node_modules"


class OodleError(RuntimeError):
    pass


def available() -> bool:
    return shutil.which("node") is not None and (NODE_MODULES / "ooz-wasm").is_dir()


def decompress_batch(blocks: list[bytes], raw_sizes: list[int]) -> list[bytes]:
    """Decompress Oodle blocks in one Node call. Raises when a block fails."""
    if not blocks:
        return []
    if not available():
        raise OodleError("node or ooz-wasm is missing; run npm install in tools/pak/node")
    with tempfile.TemporaryDirectory(prefix="aura-oodle-") as tmp:
        root = Path(tmp)
        offsets = []
        cursor = 0
        for block in blocks:
            offsets.append(cursor)
            cursor += len(block)
        (root / "in.bin").write_bytes(b"".join(blocks))
        manifest = {
            "input": str(root / "in.bin"),
            "output": str(root / "out.bin"),
            "jobs": [
                {"offset": offset, "size": len(block), "raw": raw}
                for offset, block, raw in zip(offsets, blocks, raw_sizes)
            ],
        }
        manifest_path = root / "job.json"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        # Node aborts at startup without the inherited block (SystemRoot and
        # friends), so extend the current environment instead of replacing it.
        env = {**os.environ, "NODE_PATH": str(NODE_MODULES)}
        result = subprocess.run(
            ["node", str(BRIDGE), str(manifest_path)],
            capture_output=True, text=True, timeout=300, env=env, cwd=str(NODE_DIR),
        )
        if result.returncode != 0:
            raise OodleError(f"node exited {result.returncode}: {result.stderr.strip()[:400]}")
        report = json.loads((root / "job.json.result.json").read_text(encoding="utf-8"))
        failed = [r for r in report["results"] if not r["ok"]]
        if failed:
            raise OodleError(f"{len(failed)} block(s) failed: {failed[0]['error']}")
        data = (root / "out.bin").read_bytes()
        out = []
        cursor = 0
        for size in raw_sizes:
            out.append(data[cursor:cursor + size])
            cursor += size
        return out
