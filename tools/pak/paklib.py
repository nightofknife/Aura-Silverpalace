"""Unreal Engine 5 .pak reader pieces used by the Silver Palace offline analysis.

Read-only: opens paks with "rb" and never writes next to them.

Layout facts this file encodes (UE 5.4, FPakInfo at the end of the file):

    struct FPakInfo {
        FGuid  EncryptionKeyGuid;      // version >= 7
        uint8  bEncryptedIndex;
        uint32 Magic;                  // 0x5A6F12E1
        int32  Version;                // 1..11
        int64  IndexOffset;            // version >= 4
        int64  IndexSize;
        uint8  IndexHash[20];
        // version >= 8: int32 count, then FString per compression method
    };

Strings are FString: int32 length; >0 means `length` bytes of ANSI including a
terminator, <0 means -length UTF-16 code units.
"""
from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass, field
from pathlib import Path

from Crypto.Cipher import AES

PAK_MAGIC = 0x5A6F12E1
MAGIC_BYTES = struct.pack("<I", PAK_MAGIC)
TAIL_WINDOW = 4096

# UE CompressionFlags.
COMPRESSION_NONE = 0x00
COMPRESSION_ZLIB = 0x01
COMPRESSION_GZIP = 0x02
COMPRESSION_CUSTOM = 0x04  # Oodle and friends; the name lives in the pak info

VERSION_NAMES = {
    1: "Initial", 2: "NoTimestamps", 3: "CompressionEncryption", 4: "IndexEncryption",
    5: "RelativeChunkOffsets", 6: "DeleteRecords", 7: "EncryptionKeyGuid",
    8: "FNameBasedCompressionMethod", 9: "FrozenIndex", 10: "PathHashIndex",
    11: "Fnv64BugFix",
}


class PakError(RuntimeError):
    pass


def read_fstring(buf: bytes, pos: int) -> tuple[str, int]:
    if pos + 4 > len(buf):
        raise PakError("FString length out of range")
    (length,) = struct.unpack_from("<i", buf, pos)
    pos += 4
    if length == 0:
        return "", pos
    if length > 0:
        if pos + length > len(buf):
            raise PakError("FString body out of range")
        raw = buf[pos:pos + length]
        pos += length
        return raw.rstrip(b"\x00").decode("latin-1", "replace"), pos
    count = -length
    if pos + count * 2 > len(buf):
        raise PakError("FString UTF-16 body out of range")
    raw = buf[pos:pos + count * 2]
    pos += count * 2
    return raw.decode("utf-16-le", "replace").rstrip("\x00"), pos


@dataclass
class PakInfo:
    version: int
    version_name: str
    index_offset: int
    index_size: int
    encrypted_index: bool
    index_hash: bytes
    compression_methods: list[str] = field(default_factory=list)
    encryption_key_guid: bytes = b"\x00" * 16
    info_offset: int = 0
    file_size: int = 0


def read_pak_info(path: Path) -> PakInfo:
    """Locate and parse FPakInfo from the tail of a pak file."""
    size = path.stat().st_size
    with path.open("rb") as handle:
        window = min(TAIL_WINDOW, size)
        handle.seek(size - window)
        tail = handle.read(window)
    magic_at = tail.rfind(MAGIC_BYTES)
    while magic_at >= 0:
        candidate = _parse_info_at(tail, magic_at, size, size - window)
        if candidate is not None:
            return candidate
        magic_at = tail.rfind(MAGIC_BYTES, 0, magic_at)
    raise PakError(f"{path.name}: no plausible FPakInfo in the last {window} bytes")


def _parse_info_at(tail: bytes, magic_at: int, file_size: int, tail_base: int):
    pos = magic_at + 4
    if pos + 4 > len(tail):
        return None
    (version,) = struct.unpack_from("<i", tail, pos)
    if version < 1 or version > 11:
        return None
    pos += 4
    if version >= 4:
        if pos + 16 + 20 > len(tail):
            return None
        index_offset, index_size = struct.unpack_from("<qq", tail, pos)
        pos += 16
        index_hash = tail[pos:pos + 20]
        pos += 20
        if index_offset < 0 or index_size <= 0 or index_offset + index_size > file_size:
            return None
    else:
        return None

    # Compression method names. This client writes the UE5 fixed-width area:
    # five 32-byte slots. Slot content is the *name list* only: entry method
    # index 0 means "none" and index N refers to names[N-1], which is why a pak
    # whose only method is Oodle has "Oodle" in the first slot while 1955 of its
    # 7293 entries still decode as stored.
    methods: list[str] = []
    region = tail[pos:magic_at + 204] if magic_at + 204 <= len(tail) else tail[pos:]
    for slot in range(0, min(len(region), 160), 32):
        raw = region[slot:slot + 32].split(b"\x00", 1)[0]
        if raw and all(32 <= b < 127 for b in raw):
            methods.append(raw.decode("ascii"))

    guid = b"\x00" * 16
    encrypted = False
    if version >= 7:
        head = magic_at - 17
        if head < 0:
            return None
        guid = tail[head:head + 16]
        encrypted = tail[head + 16] != 0
    return PakInfo(
        version=version,
        version_name=VERSION_NAMES.get(version, "?"),
        index_offset=index_offset,
        index_size=index_size,
        encrypted_index=encrypted,
        index_hash=index_hash,
        compression_methods=methods,
        encryption_key_guid=guid,
        info_offset=tail_base + magic_at - 17 if version >= 7 else tail_base + magic_at,
        file_size=file_size,
    )


@dataclass
class IndexBlob:
    raw: bytes            # bytes as stored (possibly encrypted)
    plain: bytes          # bytes after any decryption
    encrypted: bool
    hash_ok_raw: bool
    hash_ok_plain: bool


def read_index(path: Path, info: PakInfo, key: bytes | None) -> IndexBlob:
    with path.open("rb") as handle:
        handle.seek(info.index_offset)
        raw = handle.read(info.index_size)
    if len(raw) != info.index_size:
        raise PakError(f"{path.name}: short index read")
    digest = hashlib.sha1(raw).digest()
    hash_ok_raw = digest == info.index_hash
    plain = raw
    if info.encrypted_index:
        if not key:
            raise PakError(f"{path.name}: index is encrypted and no key was supplied")
        if all(b == 0 for b in info.encryption_key_guid):
            cipher_key = key
        else:
            # A named key GUID means the pak expects a specific key slot; the
            # caller's key is used as-is and the mismatch shows up in the hash.
            cipher_key = key
        cipher = AES.new(cipher_key, AES.MODE_ECB)
        if len(raw) % 16:
            raise PakError(f"{path.name}: encrypted index is not block aligned")
        plain = cipher.decrypt(raw)
        # UE stores the index hash over the encrypted bytes; keep both verdicts.
    hash_ok_plain = hashlib.sha1(plain).digest() == info.index_hash
    return IndexBlob(raw=raw, plain=plain, encrypted=info.encrypted_index,
                     hash_ok_raw=hash_ok_raw, hash_ok_plain=hash_ok_plain)


def load_key(text: str) -> bytes:
    cleaned = text.strip()
    if cleaned.lower().startswith("0x"):
        cleaned = cleaned[2:]
    cleaned = cleaned.replace(" ", "").replace("-", "")
    key = bytes.fromhex(cleaned)
    if len(key) != 32:
        raise PakError(f"expected a 32-byte AES-256 key, got {len(key)} bytes")
    return key
