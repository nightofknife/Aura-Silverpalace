import hashlib
import shutil
import struct
from pathlib import Path


def compatible_pak_copy(source: Path, work: Path, key: str) -> Path:
    """Build a temporary index view without deleted-file markers."""
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    cipher = Cipher(algorithms.AES(bytes.fromhex(key)), modes.ECB())
    with source.open('rb') as stream:
        stream.seek(-221, 2)
        footer_position = stream.tell()
        footer = bytearray(stream.read())
        if footer[16:25] != b'\x01\xe1\x12\x6f\x5a\x0b\x00\x00\x00':
            raise ValueError('unsupported encrypted Pak footer')
        index_offset, index_size = struct.unpack_from('<QQ', footer, 25)

        def read_index(offset, size):
            if size < 16 or size % 16 or offset + size > footer_position:
                raise ValueError('invalid encrypted Pak index bounds')
            stream.seek(offset)
            return bytearray(cipher.decryptor().update(stream.read(size)))

        primary = read_index(index_offset, index_size)

        def fstring_end(data, offset):
            count, = struct.unpack_from('<i', data, offset)
            end = offset + 4 + (count if count >= 0 else -2 * count)
            if end > len(data):
                raise ValueError('invalid Pak index string')
            return end

        header = fstring_end(primary, 0) + 12
        has_path_hash, = struct.unpack_from('<I', primary, header)
        directory_header = header + 4 + (36 if has_path_hash else 0)
        has_directory, dir_offset, dir_size = struct.unpack_from('<IQQ', primary, directory_header)
        if not has_directory:
            raise ValueError('Pak lacks an indexed directory')
        directory = read_index(dir_offset, dir_size)
        count, = struct.unpack_from('<I', directory)
        out = bytearray(directory[:4])
        position, removed = 4, 0
        for _ in range(count):
            end = fstring_end(directory, position)
            out += directory[position:end]
            file_count, = struct.unpack_from('<I', directory, end)
            position = end + 4
            valid_entries = []
            for _ in range(file_count):
                end = fstring_end(directory, position)
                entry_offset, = struct.unpack_from('<i', directory, end)
                if entry_offset == -2147483648:
                    removed += 1
                else:
                    valid_entries.append(directory[position:end + 4])
                position = end + 4
            out += struct.pack('<I', len(valid_entries))
            out += b''.join(valid_entries)
        if not removed or len(out) > dir_size:
            raise ValueError('expected deleted-file markers in Pak index')
        out += bytes(dir_size - len(out))
        primary[directory_header + 20:directory_header + 40] = hashlib.sha1(out).digest()
        footer[41:61] = hashlib.sha1(primary).digest()

    destination = work / source.name
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
    with destination.open('r+b') as stream:
        stream.seek(dir_offset)
        stream.write(cipher.encryptor().update(out))
        stream.seek(index_offset)
        stream.write(cipher.encryptor().update(primary))
        stream.seek(footer_position)
        stream.write(footer)
    return destination
