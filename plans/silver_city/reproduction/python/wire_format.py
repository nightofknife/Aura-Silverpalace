import struct


def number(data: bytes, position: int) -> tuple[int, int]:
    value = 0
    for shift in range(0, 70, 7):
        byte = data[position]
        position += 1
        value |= (byte & 127) << shift
        if byte < 128:
            return value, position
    raise ValueError('invalid varint')


def fields(data: bytes):
    position = 0
    while position < len(data):
        tag, position = number(data, position)
        field, wire = divmod(tag, 8)
        if wire == 0:
            value, position = number(data, position)
        elif wire == 2:
            size, position = number(data, position)
            end = position + size
            if end > len(data):
                raise ValueError('invalid field length')
            value = data[position:end]
            position = end
        elif wire in {1, 5}:
            form = '<d' if wire == 1 else '<f'
            value, = struct.unpack_from(form, data, position)
            position += struct.calcsize(form)
        else:
            raise ValueError(f'unsupported wire type {wire}')
        yield field, value
