"""Try a candidate key against the client's encrypted code section.

Read-only. Nothing is written to the installation.

    python tools/re/try_key.py --key 0x3389...
    python tools/re/try_key.py --key-file key.txt --offset 0x600 --length 16384

Scoring is deliberately blunt: decrypt a window, disassemble it, and count how
many bytes capstone can decode without hitting an invalid instruction. Real x64
code decodes almost completely; ciphertext does not.
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

import capstone
from Crypto.Cipher import AES, ChaCha20, Salsa20
from Crypto.Util import Counter

DEFAULT_EXE = (r"D:\game\SilverPalaceLauncherCN\Silver Palace\SilverPalace\Binaries\Win64"
               r"\SilverPalaceClient-Win64-Shipping.exe")

# (label, file offset, length) probed by default: code section, data section,
# second code section.
DEFAULT_REGIONS = [
    ("code0", 0x600, 0x4000),
    ("data1", 0x9150A00, 0x1000),
    ("code9", 0xC7B8A00, 0x4000),
]


def decode_score(blob: bytes, sample: int = 4096) -> tuple[float, int, str]:
    """Fraction of bytes covered by valid instructions, plus a prologue hint."""
    md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_64)
    blob = blob[:sample]
    covered = 0
    offset = 0
    count = 0
    while offset < len(blob) and count < 4096:
        for insn in md.disasm(blob[offset:], 0):
            covered += insn.size
            offset += insn.size
            count += 1
            break
        else:
            break
    prologue = ""
    head = blob[:8].hex()
    for tag, pattern in (
        ("push/mov rbp", "554889e5"),
        ("sub rsp", "4881ec"),
        ("hotpatch", "cccccccc"),
        ("mov [rsp]", "48894c24"),
        ("push regs", "4053"),
    ):
        if head.startswith(pattern):
            prologue = tag
            break
    return (covered / len(blob) if blob else 0.0), count, prologue


def candidates(key: bytes, blob: bytes):
    """Yield (label, decrypted bytes) for every mode worth trying."""
    n = len(blob)
    zero16 = b"\x00" * 16
    zero8 = b"\x00" * 8
    try:
        yield "aes-256-ecb", AES.new(key, AES.MODE_ECB).decrypt(blob[: n - n % 16])
    except Exception:
        pass
    for label, iv in (("aes-256-cbc/iv0", zero16), ("aes-256-cbc/key", key[:16])):
        try:
            yield label, AES.new(key, AES.MODE_CBC, iv=iv).decrypt(blob[: n - n % 16])
        except Exception:
            pass
    try:
        ctr = Counter.new(128, initial_value=0)
        yield "aes-256-ctr/ctr0", AES.new(key, AES.MODE_CTR, counter=ctr).decrypt(blob)
    except Exception:
        pass
    try:
        ctr = Counter.new(64, prefix=b"\x00" * 8, initial_value=0)
        yield "aes-256-ctr/prefix0", AES.new(key, AES.MODE_CTR, counter=ctr).decrypt(blob)
    except Exception:
        pass
    for label, mode in (("aes-256-ofb/iv0", AES.MODE_OFB), ("aes-256-cfb/iv0", AES.MODE_CFB)):
        try:
            yield label, AES.new(key, mode, iv=zero16).decrypt(blob)
        except Exception:
            pass
    try:
        yield "chacha20/nonce0", ChaCha20.new(key=key, nonce=b"\x00" * 12).decrypt(blob)
    except Exception:
        pass
    try:
        yield "salsa20/nonce0", Salsa20.new(key=key, nonce=zero8).decrypt(blob)
    except Exception:
        pass
    # Repeated-key XOR is crude but appears in simple packers.
    stream = (key * (n // len(key) + 1))[:n]
    yield "xor/key-repeated", bytes(a ^ b for a, b in zip(blob, stream))
    # Per-512-byte XTS-style tweak: encrypted block XORed with a counter block.
    for unit in (512, 4096):
        out = bytearray()
        for index in range(0, n, unit):
            tweak = index.to_bytes(16, "little")
            cipher = AES.new(key, AES.MODE_ECB)
            # Not real XTS: cheap probe for XOR-with-ECB(key, tweak) chains.
            mask = cipher.encrypt(tweak)
            block = bytearray(blob[index:index + unit])
            pad = (mask * (len(block) // 16 + 1))[: len(block)]
            out += bytes(a ^ b for a, b in zip(block, pad))
        yield f"xor/ecb-tweak-{unit}", bytes(out)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--exe", default=DEFAULT_EXE)
    ap.add_argument("--key", default="")
    ap.add_argument("--key-file", default="")
    ap.add_argument("--offset", default="")
    ap.add_argument("--length", type=int, default=0)
    ap.add_argument("--show", action="store_true", help="hexdump the best 64 bytes")
    args = ap.parse_args(argv)

    text = args.key.strip()
    if args.key_file:
        text = Path(args.key_file).read_text(encoding="utf-8").strip()
    text = text.removeprefix("0x").removeprefix("0X").replace(" ", "")
    try:
        key = bytes.fromhex(text)
    except ValueError:
        print("key is not hex")
        return 2
    print(f"key {len(key) * 8} bits  sha256={hashlib.sha256(key).hexdigest()[:16]}")

    data = Path(args.exe).read_bytes()
    regions = DEFAULT_REGIONS
    if args.offset:
        length = args.length or 0x4000
        regions = [("custom", int(args.offset, 0), length)]

    best = []
    for name, offset, length in regions:
        blob = data[offset:offset + length]
        if not blob:
            print(f"{name}: empty")
            continue
        print(f"\n== {name} @" f"0x{offset:x} ({len(blob)} bytes), ciphertext head {blob[:8].hex()}")
        for label, plain in candidates(key, blob):
            if not plain:
                continue
            score, count, prologue = decode_score(plain)
            flag = "  <== candidate" if score > 0.85 else ""
            print(f"  {label:22} decode={score:6.1%} insns={count:5} {prologue:10}{flag}")
            best.append((score, label, name, plain[:64]))
    best.sort(reverse=True)
    if best:
        score, label, name, head = best[0]
        print(f"\nbest {label} on {name}: {score:.1%}")
        if args.show or score > 0.5:
            print(" ".join(f"{b:02x}" for b in head))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
