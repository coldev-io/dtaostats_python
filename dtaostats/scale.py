"""Storage keys and SCALE decoding for the few types dtaostats reads.

Only the standard library: xxHash64 (for the twox hashers) is implemented here,
blake2 comes from hashlib.
"""
import hashlib
import struct

_P1, _P2, _P3, _P4, _P5 = (
    0x9E3779B185EBCA87, 0xC2B2AE3D27D4EB4F, 0x165667B19E3779F9, 0x85EBCA77C2B2AE63, 0x27D4EB2F165667C5)
_M = (1 << 64) - 1


def _rotl(x, r):
    return ((x << r) | (x >> (64 - r))) & _M


def _round(acc, lane):
    acc = (acc + lane * _P2) & _M
    return (_rotl(acc, 31) * _P1) & _M


def xxh64(data: bytes, seed: int = 0) -> int:
    n = len(data)
    i = 0
    if n >= 32:
        v = [(seed + _P1 + _P2) & _M, (seed + _P2) & _M, seed, (seed - _P1) & _M]
        while i + 32 <= n:
            for j in range(4):
                v[j] = _round(v[j], struct.unpack_from('<Q', data, i + 8 * j)[0])
            i += 32
        h = (_rotl(v[0], 1) + _rotl(v[1], 7) + _rotl(v[2], 12) + _rotl(v[3], 18)) & _M
        for x in v:
            h = ((h ^ _round(0, x)) * _P1 + _P4) & _M
    else:
        h = (seed + _P5) & _M
    h = (h + n) & _M
    while i + 8 <= n:
        h ^= _round(0, struct.unpack_from('<Q', data, i)[0])
        h = (_rotl(h, 27) * _P1 + _P4) & _M
        i += 8
    if i + 4 <= n:
        h ^= (struct.unpack_from('<I', data, i)[0] * _P1) & _M
        h = (_rotl(h, 23) * _P2 + _P3) & _M
        i += 4
    while i < n:
        h ^= (data[i] * _P5) & _M
        h = (_rotl(h, 11) * _P1) & _M
        i += 1
    h ^= h >> 33
    h = (h * _P2) & _M
    h ^= h >> 29
    h = (h * _P3) & _M
    return h ^ (h >> 32)


def twox(data: bytes, bits: int) -> bytes:
    return b''.join(struct.pack('<Q', xxh64(data, seed)) for seed in range(bits // 64))


def blake2_128(data: bytes) -> bytes:
    return hashlib.blake2b(data, digest_size=16).digest()


HASHERS = {
    'Identity': lambda k: k,
    'Twox64Concat': lambda k: twox(k, 64) + k,
    'Blake2_128Concat': lambda k: blake2_128(k) + k,
}
# Bytes of the hash that precede the encoded key (so the key can be read back).
HASH_PREFIX = {'Identity': 0, 'Twox64Concat': 8, 'Blake2_128Concat': 16}


def storage_prefix(pallet: str, item: str) -> bytes:
    return twox(pallet.encode(), 128) + twox(item.encode(), 128)


def storage_key(pallet: str, item: str, *keys) -> str:
    """keys: (hasher, encoded_key_bytes) pairs."""
    out = storage_prefix(pallet, item)
    for hasher, key in keys:
        out += HASHERS[hasher](key)
    return '0x' + out.hex()


# --- decoding -----------------------------------------------------------------

def u16(v: int) -> bytes:
    return struct.pack('<H', v)


def unhex(s: str) -> bytes:
    return bytes.fromhex(s[2:] if s.startswith('0x') else s)


class Reader:
    """Sequential SCALE reader."""

    def __init__(self, data: bytes):
        self.data, self.pos = data, 0

    def take(self, n: int) -> bytes:
        b = self.data[self.pos:self.pos + n]
        if len(b) != n:
            raise ValueError('SCALE: unexpected end of data')
        self.pos += n
        return b

    def uint(self, n: int) -> int:
        return int.from_bytes(self.take(n), 'little')

    def bool(self) -> bool:
        return self.take(1) != b'\0'

    def compact(self) -> int:
        b = self.data[self.pos]
        mode = b & 3
        if mode == 0:
            self.pos += 1
            return b >> 2
        if mode == 1:
            return self.uint(2) >> 2
        if mode == 2:
            return self.uint(4) >> 2
        self.pos += 1
        return self.uint((b >> 2) + 4)

    def vec(self, item):
        return [item(self) for _ in range(self.compact())]

    def option(self, item):
        return item(self) if self.bool() else None


def fixed(bits: int, frac: int) -> float:
    """Unsigned fixed-point (U64F64, U96F32, ...) from its raw bits."""
    return bits / (1 << frac)
