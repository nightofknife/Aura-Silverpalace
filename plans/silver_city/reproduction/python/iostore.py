import struct
from pathlib import PurePosixPath

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes


MISSING_INDEX = 0xffffffff


def mounted_files(directory):
    offset = 0

    def read_values(count):
        nonlocal offset
        values = struct.unpack_from(f'<{count}I', directory, offset)
        offset += count * 4
        return values

    def read_string():
        nonlocal offset
        size, = struct.unpack_from('<i', directory, offset)
        offset += 4
        byte_count = -2 * size if size < 0 else size
        end = offset + byte_count
        if end > len(directory):
            raise ValueError('invalid directory string length')
        codec = 'utf-16-le' if size < 0 else 'utf-8'
        value = directory[offset:end].decode(codec).rstrip('\0')
        offset = end
        return value

    mount = read_string()
    if not mount.startswith('../../../'):
        raise ValueError('invalid mount path')
    dirs = [read_values(4) for _ in range(read_values(1)[0])]
    files = [read_values(3) for _ in range(read_values(1)[0])]
    names = [read_string() for _ in range(read_values(1)[0])]
    seen_dirs = set()
    seen_files = set()

    def walk(branch, parent):
        while branch != MISSING_INDEX:
            if branch in seen_dirs:
                raise ValueError('duplicate directory node')
            seen_dirs.add(branch)
            name, child, next_branch, node = dirs[branch]
            nested = parent if name == MISSING_INDEX else parent / names[name]
            while node != MISSING_INDEX:
                if node in seen_files:
                    raise ValueError('duplicate directory file node')
                seen_files.add(node)
                name, next_node, index = files[node]
                yield (nested / names[name]).as_posix(), index
                node = next_node
            yield from walk(child, nested)
            branch = next_branch

    if dirs:
        yield from walk(0, PurePosixPath(mount.removeprefix('../../../')))
    if len(seen_files) != len(files):
        raise ValueError('unreachable files in directory index')


def unpack_directory(toc, key):
    def u32(position):
        return struct.unpack_from('<I', toc, position)[0]

    header_size = u32(20)
    chunk_count = u32(24)
    length_offset = header_size + 12 * chunk_count
    directory_offset = (header_size + 22 * chunk_count + 4 * (u32(84) + u32(96))
                        + u32(28) * u32(32) + u32(36) * u32(40))
    if toc[80] & 4:
        directory_offset += 4 + 2 * u32(directory_offset) + 20 * u32(28)
    directory_end = directory_offset + u32(48)
    if directory_end > len(toc):
        raise ValueError('IoStore directory is outside the container index')
    directory = toc[directory_offset:directory_end]
    if toc[80] & 2:
        if key is None or len(directory) % 16:
            raise ValueError('Invalid key or encrypted directory length')
        decryptor = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
        directory = decryptor.update(directory) + decryptor.finalize()
    return directory, header_size, chunk_count, length_offset


def read_index(toc, key):
    clear, header_size, chunk_count, length_offset = unpack_directory(toc, key)
    for name, index in mounted_files(clear):
        if index >= chunk_count:
            raise ValueError('invalid chunk index')
        pos = length_offset + 10 * index + 5
        size = int.from_bytes(toc[pos:pos + 5], 'big')
        chunk_pos = header_size + 12 * index
        chunk = toc[chunk_pos:chunk_pos + 12].hex()
        yield name, chunk, size
