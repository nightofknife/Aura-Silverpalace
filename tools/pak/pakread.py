"""UE5 pak reader: v11 primary index, directory index, encoded entries, extraction.

Verified against this client's own bytes:
  primary index  = mount, fileCount, PathHashSeed, hasPathHashIndex(int32 bool),
                   PathHashIndexOffset/Size/Hash, hasDirectoryIndex(int32 bool),
                   DirectoryIndexOffset/Size/Hash, encodedEntriesSize, encoded bytes,
                   nonEncodedCount, nonEncoded FPakEntry[]
  directory index= int32 dirCount, then per dir: FString dir, int32 fileCount,
                   then per file: FString name, int32 location
  location >= 0  -> byte offset into the encoded entries blob
  location <  0  -> index into the non-encoded entries array (-location - 1)

Encoded entry bitfield (UE5 FPakFile::DecodePakEntry):
  bits 0..5   compression block size (0x3f means an explicit uint32 follows, else <<11)
  bits 6..21  compression block count
  bit  22     encrypted
  bits 23..28 compression method index into the pak's method list
  bit  29     compressed size is 32-bit
  bit  30     uncompressed size is 32-bit
  bit  31     offset is 32-bit
"""
from __future__ import annotations

import hashlib
import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path

from Crypto.Cipher import AES

from paklib import PakError, PakInfo, read_pak_info  # noqa: F401

AES_ALIGN = 16


@dataclass
class PakEntry:
    path: str
    offset: int            # absolute offset of the prepended FPakEntry
    compressed_size: int
    uncompressed_size: int
    method: str = "none"
    encrypted: bool = False
    block_size: int = 0
    blocks: list[tuple[int, int]] = field(default_factory=list)
    struct_size: int = 0

    @property
    def data_offset(self) -> int:
        return self.offset + self.struct_size


def _fstring(buf: bytes, pos: int) -> tuple[str, int]:
    if pos + 4 > len(buf):
        raise PakError("FString length out of range")
    (length,) = struct.unpack_from("<i", buf, pos)
    pos += 4
    if length == 0:
        return "", pos
    if length > 0:
        if pos + length > len(buf):
            raise PakError("FString body out of range")
        return buf[pos:pos + length].rstrip(b"\x00").decode("latin-1", "replace"), pos + length
    count = -length
    if pos + count * 2 > len(buf):
        raise PakError("FString UTF-16 out of range")
    text = buf[pos:pos + count * 2].decode("utf-16-le", "replace").rstrip("\x00")
    return text, pos + count * 2


def _i32(buf: bytes, pos: int) -> tuple[int, int]:
    return struct.unpack_from("<i", buf, pos)[0], pos + 4


def _i64(buf: bytes, pos: int) -> tuple[int, int]:
    return struct.unpack_from("<q", buf, pos)[0], pos + 8


class Pak:
    """Open one pak read-only and decode its index."""

    def __init__(self, path: Path, key: bytes | None):
        self.path = path
        self.key = key
        self.info = read_pak_info(path)
        self.entries: dict[str, PakEntry] = {}
        self.mount = ""
        self._cipher = None
        if self.info.encrypted_index:
            if key is None:
                raise PakError(f"{path.name}: index encrypted, no key")
            self._cipher = AES.new(key, AES.MODE_ECB)
        self._read_index()

    # ---------- index ----------
    def _decrypt(self, blob: bytes) -> bytes:
        if self._cipher is None:
            return blob
        usable = len(blob) - (len(blob) % AES_ALIGN)
        return self._cipher.decrypt(blob[:usable]) + blob[usable:]

    def _read_primary(self) -> tuple[bytes, list[PakEntry], int, int]:
        with self.path.open("rb") as handle:
            handle.seek(self.info.index_offset)
            raw = handle.read(self.info.index_size)
        primary = self._decrypt(raw)
        pos = 0
        mount, pos = _fstring(primary, pos)
        self.mount = mount
        count, pos = _i32(primary, pos)
        _seed, pos = _i64(primary, pos)
        has_ph, pos = _i32(primary, pos)
        if has_ph:
            pos += 36  # path hash index offset/size/hash
        has_dir, pos = _i32(primary, pos)
        if not has_dir:
            raise PakError(f"{self.path.name}: no directory index")
        dir_offset, pos = _i64(primary, pos)
        dir_size, pos = _i64(primary, pos)
        pos += 20  # directory index hash
        encoded_size, pos = _i32(primary, pos)
        encoded = primary[pos:pos + encoded_size]
        pos += encoded_size
        non_encoded_count, pos = _i32(primary, pos)
        non_encoded: list[PakEntry] = []
        for _ in range(max(0, non_encoded_count)):
            entry, pos = self._read_full_entry(primary, pos)
            non_encoded.append(entry)
        return primary, non_encoded, dir_offset, dir_size

    def _read_full_entry(self, buf: bytes, pos: int) -> tuple[PakEntry, int]:
        start = pos
        offset, pos = _i64(buf, pos)
        compressed, pos = _i64(buf, pos)
        uncompressed, pos = _i64(buf, pos)
        method_index, pos = _i32(buf, pos)
        method = self.method_name(method_index)
        pos += 20  # hash
        blocks: list[tuple[int, int]] = []
        block_size = 0
        encrypted = False
        if method != "none":
            count, pos = _i32(buf, pos)
            for _ in range(max(0, count)):
                bstart, pos = _i64(buf, pos)
                bend, pos = _i64(buf, pos)
                blocks.append((bstart, bend))
            encrypted = buf[pos] != 0
            pos += 1
            block_size, pos = struct.unpack_from("<I", buf, pos)[0], pos + 4
        entry = PakEntry(path="", offset=offset, compressed_size=compressed,
                         uncompressed_size=uncompressed, method=method, encrypted=encrypted,
                         block_size=block_size, blocks=blocks, struct_size=pos - start)
        return entry, pos

    def _decode_entry(self, blob: bytes, offset: int, path: str) -> PakEntry:
        bitfield, = struct.unpack_from("<I", blob, offset)
        pos = offset + 4
        raw_block_size = bitfield & 0x3F
        if raw_block_size == 0x3F:
            block_size, = struct.unpack_from("<I", blob, pos)
            pos += 4
        else:
            block_size = raw_block_size << 11
        method_index = (bitfield >> 23) & 0x3F
        method = self.method_name(method_index)
        offset32 = bool(bitfield & (1 << 31))
        usize32 = bool(bitfield & (1 << 30))
        size32 = bool(bitfield & (1 << 29))
        encrypted = bool(bitfield & (1 << 22))
        blocks_count = (bitfield >> 6) & 0xFFFF
        if offset32:
            value, = struct.unpack_from("<I", blob, pos)
            pos += 4
        else:
            value, = struct.unpack_from("<q", blob, pos)
            pos += 8
        if usize32:
            usize, = struct.unpack_from("<I", blob, pos)
            pos += 4
        else:
            usize, = struct.unpack_from("<q", blob, pos)
            pos += 8
        csize = usize
        if method != "none":
            if size32:
                csize, = struct.unpack_from("<I", blob, pos)
                pos += 4
            else:
                csize, = struct.unpack_from("<q", blob, pos)
                pos += 8
        blocks: list[tuple[int, int]] = []
        struct_size = 53  # 8*3 + 4 + 20 + 1 + 4
        if method != "none":
            struct_size += 4 + blocks_count * 16
        if blocks_count == 1 and not encrypted:
            blocks.append((value + struct_size, csize))
        elif blocks_count > 0:
            cursor = value + struct_size
            align = AES_ALIGN if encrypted else 1
            for _ in range(blocks_count):
                length, = struct.unpack_from("<I", blob, pos)
                pos += 4
                blocks.append((cursor, length))
                cursor += (length + align - 1) // align * align
        return PakEntry(path=path, offset=value, compressed_size=csize, uncompressed_size=usize,
                        method=method, encrypted=encrypted, block_size=block_size,
                        blocks=blocks, struct_size=struct_size)

    def _read_index(self) -> None:
        primary, non_encoded, dir_offset, dir_size = self._read_primary()
        with self.path.open("rb") as handle:
            handle.seek(dir_offset)
            raw_dir = handle.read(dir_size)
        directory = self._decrypt(raw_dir)
        pos = 0
        dir_count, pos = _i32(directory, pos)
        if dir_count < 0 or dir_count > 1_000_000:
            raise PakError(f"{self.path.name}: implausible directory count {dir_count}")
        # Encoded entry blob lives in the primary index; re-derive its position.
        enc_pos = 0
        _mount, enc_pos = _fstring(primary, enc_pos)
        enc_pos += 4 + 8 + 4 + 36 + 4 + 16 + 20
        enc_size, = struct.unpack_from("<i", primary, enc_pos)
        encoded = primary[enc_pos + 4:enc_pos + 4 + enc_size]
        for _ in range(dir_count):
            directory_name, pos = _fstring(directory, pos)
            file_count, pos = _i32(directory, pos)
            for _ in range(max(0, file_count)):
                name, pos = _fstring(directory, pos)
                location, pos = _i32(directory, pos)
                path = self._join(directory_name, name)
                if location == -2**31:
                    continue
                if location >= 0:
                    entry = self._decode_entry(encoded, location, path)
                else:
                    index = -location - 1
                    if not (0 <= index < len(non_encoded)):
                        continue
                    entry = non_encoded[index]
                    entry.path = path
                self.entries[path] = entry

    def _join(self, directory: str, name: str) -> str:
        if self.mount.endswith("/") and directory.startswith("/"):
            directory = directory[1:]
        return f"{self.mount}{directory}{name}"

    # ---------- method table ----------
    def method_name(self, index: int) -> str:
        """Entry method index: 0 is stored, N refers to names[N - 1]."""
        if index <= 0:
            return "none"
        names = self.info.compression_methods
        if index - 1 < len(names):
            return names[index - 1].lower()
        return f"method{index}"

    # ---------- data ----------
    def read_data(self, entry: PakEntry) -> bytes:
        with self.path.open("rb") as handle:
            return self._read_blocks(handle, entry)

    def _read_blocks(self, handle, entry: PakEntry) -> bytes:
        if entry.method == "none":
            handle.seek(entry.data_offset)
            data = handle.read(entry.uncompressed_size)
            if entry.encrypted:
                data = self._ecb(data)[:entry.uncompressed_size]
            return data

        # Compressed entries store one AES stream per block, starting exactly at
        # the block offset: this pak does not align block starts to 16 bytes, and
        # 1344-byte stored / 1339-byte stream in AccessPathData.luac proves the
        # per-block length is the stream length, not the stored span.
        raws: list[bytes] = []
        sizes: list[int] = []
        remaining = entry.uncompressed_size
        for start, length in entry.blocks:
            stream = length if length else entry.compressed_size
            handle.seek(start)
            raw = handle.read(stream)
            if entry.encrypted:
                padded = (stream + AES_ALIGN - 1) // AES_ALIGN * AES_ALIGN
                handle.seek(start)
                raw = self._ecb(handle.read(padded))[:stream]
            raws.append(raw)
            expected = min(entry.block_size or remaining, remaining)
            sizes.append(max(0, expected))
            remaining -= expected

        if entry.method == "oodle":
            import oodle  # local module next to this file

            return b"".join(oodle.decompress_batch(raws, sizes))[:entry.uncompressed_size]
        out = bytearray()
        for raw, expected in zip(raws, sizes):
            out += self._decompress(raw, entry.method, expected)
        return bytes(out[:entry.uncompressed_size])

    def _ecb(self, data: bytes) -> bytes:
        if self._cipher is None:
            raise PakError("entry encrypted but no key")
        usable = len(data) - (len(data) % AES_ALIGN)
        return self._cipher.decrypt(data[:usable]) + data[usable:]

    @staticmethod
    def _decompress(raw: bytes, method: str, expected: int) -> bytes:
        if method in ("zlib", "deflate"):
            return zlib.decompress(raw)
        if method == "gzip":
            return zlib.decompress(raw, 16 + zlib.MAX_WBITS)
        if method == "oodle":
            import oodle

            return oodle.decompress(raw, expected, "\x06" if False else None)
        return raw
