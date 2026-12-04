"""SCALE decoding and Substrate storage keys, standard library only.

Decoding is strict: a value must use exactly its bytes, bool and Option tags
must be 0 or 1, compact integers must be canonical and fit their type, and a
BoundedVec must stay within its bound. Any violation raises ScaleError.
"""

import re
from functools import cache

M64 = (1 << 64) - 1
P1 = 0x9E3779B185EBCA87
P2 = 0xC2B2AE3D27D4EB4F
P3 = 0x165667B19E3779F9
P4 = 0x85EBCA77C2B2AE63
P5 = 0x27D4EB2F165667C5


HEX = re.compile(r"0x(?:[0-9a-f]{2})*")  # what a node sends: lower case, whole bytes, nothing else


class ScaleError(ValueError):
    """The bytes do not fit the expected type layout."""


class Reader:
    """Reads SCALE values front to back from one byte string."""

    def __init__(self, data):
        self.data = data
        self.pos = 0

    def take(self, size):
        end = self.pos + size
        if end > len(self.data):
            raise ScaleError(f"wants {size} bytes at offset {self.pos} of {len(self.data)}")
        chunk = self.data[self.pos:end]
        self.pos = end
        return chunk

    def uint(self, size):
        return int.from_bytes(self.take(size), "little")

    def u8(self):
        return self.uint(1)

    def u16(self):
        return self.uint(2)

    def u64(self):
        return self.uint(8)

    def u128(self):
        return self.uint(16)

    def i128(self):
        return int.from_bytes(self.take(16), "little", signed=True)

    def boolean(self):
        return self._tag("bool") == 1

    def option(self, read):
        return read() if self._tag("Option") else None

    def _tag(self, kind):
        tag = self.uint(1)
        if tag > 1:
            raise ScaleError(f"{kind} tag {tag} at offset {self.pos - 1}")
        return tag

    def compact(self, bits):
        """A Compact<u{bits}>, refusing the encodings parity-scale-codec refuses."""
        first = self.uint(1)
        mode = first & 3
        if mode == 0:
            value, least = first >> 2, 0
        elif mode == 1:
            value, least = (first | self.uint(1) << 8) >> 2, 1 << 6
        elif mode == 2:
            value, least = (first | self.uint(3) << 8) >> 2, 1 << 14
        else:
            size = (first >> 2) + 4
            value, least = self.uint(size), 1 << max(30, 8 * (size - 1))
        if value < least or value >> bits:
            raise ScaleError(f"compact u{bits} {value} is not canonical or out of range")
        return value

    def vec(self, read, limit=None):
        """A Vec of read() items, or a BoundedVec when limit is given."""
        count = self.compact(32)
        if limit is not None and count > limit:
            raise ScaleError(f"{count} items, bound {limit}")
        return tuple(read() for _ in range(count))

    def byte_vec(self):
        return self.take(self.compact(32))

    def done(self):
        if self.pos != len(self.data):
            raise ScaleError(f"{len(self.data) - self.pos} bytes left after the value")


def decode(hex_value, read):
    """Decode a 0x-hex SCALE value with read(reader); every byte must be used."""
    if not isinstance(hex_value, str) or not HEX.fullmatch(hex_value):
        raise ScaleError(f"not 0x-hex of whole bytes: {str(hex_value)[:24]!r}")
    reader = Reader(bytes.fromhex(hex_value[2:]))
    value = read(reader)
    reader.done()
    return value


def _rotl(x, r):
    return (x << r | x >> (64 - r)) & M64


def _round(acc, lane):
    return _rotl((acc + lane * P2) & M64, 31) * P1 & M64


def xxh64(data, seed=0):
    """XXH64 as specified in xxHash's doc/xxhash_spec.md."""
    size, pos = len(data), 0
    if size >= 32:
        acc = [(seed + P1 + P2) & M64, (seed + P2) & M64, seed, (seed - P1) & M64]
        while pos + 32 <= size:
            for i in range(4):
                acc[i] = _round(acc[i], int.from_bytes(data[pos:pos + 8], "little"))
                pos += 8
        h = (_rotl(acc[0], 1) + _rotl(acc[1], 7) + _rotl(acc[2], 12) + _rotl(acc[3], 18)) & M64
        for lane in acc:
            h = ((h ^ _round(0, lane)) * P1 + P4) & M64
    else:
        h = (seed + P5) & M64
    h = (h + size) & M64
    while pos + 8 <= size:
        h = (_rotl(h ^ _round(0, int.from_bytes(data[pos:pos + 8], "little")), 27) * P1 + P4) & M64
        pos += 8
    if pos + 4 <= size:
        h = (_rotl(h ^ int.from_bytes(data[pos:pos + 4], "little") * P1 & M64, 23) * P2 + P3) & M64
        pos += 4
    for byte in data[pos:]:
        h = _rotl(h ^ byte * P5 & M64, 11) * P1 & M64
    h = (h ^ h >> 33) * P2 & M64
    h = (h ^ h >> 29) * P3 & M64
    return h ^ h >> 32


def twox128(data):
    return xxh64(data, 0).to_bytes(8, "little") + xxh64(data, 1).to_bytes(8, "little")


def twox64concat(key):
    return xxh64(key).to_bytes(8, "little") + key


def identity(key):
    return key


@cache
def _prefix(pallet, item):
    return twox128(pallet.encode()) + twox128(item.encode())


def storage_key(pallet, item, hasher=None, key=b""):
    """The 0x-hex key of a StorageValue (no hasher), or of one StorageMap entry."""
    prefix = _prefix(pallet, item)
    return "0x" + (prefix + hasher(key) if hasher else prefix).hex()
