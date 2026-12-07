"""Storage-key hashers used by Substrate: xxHash64-based twox and blake2."""

import hashlib
import struct

_P1 = 11400714785074694791
_P2 = 14029467366897019727
_P3 = 1609587929392839161
_P4 = 9650029242287828579
_P5 = 2870177450012600261
_M = (1 << 64) - 1


def _rotl(x, r):
    return ((x << r) | (x >> (64 - r))) & _M


def _round(acc, lane):
    acc = (acc + lane * _P2) & _M
    return (_rotl(acc, 31) * _P1) & _M


def _merge(acc, val):
    acc ^= _round(0, val)
    return (acc * _P1 + _P4) & _M


def xxh64(data: bytes, seed: int = 0) -> int:
    n = len(data)
    i = 0
    if n >= 32:
        v1 = (seed + _P1 + _P2) & _M
        v2 = (seed + _P2) & _M
        v3 = seed
        v4 = (seed - _P1) & _M
        while i + 32 <= n:
            a, b, c, d = struct.unpack_from("<4Q", data, i)
            v1, v2, v3, v4 = _round(v1, a), _round(v2, b), _round(v3, c), _round(v4, d)
            i += 32
        h = (_rotl(v1, 1) + _rotl(v2, 7) + _rotl(v3, 12) + _rotl(v4, 18)) & _M
        for v in (v1, v2, v3, v4):
            h = _merge(h, v)
    else:
        h = (seed + _P5) & _M
    h = (h + n) & _M
    while i + 8 <= n:
        (k,) = struct.unpack_from("<Q", data, i)
        h ^= _round(0, k)
        h = (_rotl(h, 27) * _P1 + _P4) & _M
        i += 8
    if i + 4 <= n:
        (k,) = struct.unpack_from("<I", data, i)
        h ^= (k * _P1) & _M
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
    h ^= h >> 32
    return h


def twox(data: bytes, bits: int) -> bytes:
    return b"".join(struct.pack("<Q", xxh64(data, seed)) for seed in range(bits // 64))


def blake2(data: bytes, bits: int) -> bytes:
    return hashlib.blake2b(data, digest_size=bits // 8).digest()


# Index order of the StorageHasher enum in metadata v14.
HASHERS = {
    0: lambda k: blake2(k, 128),              # Blake2_128
    1: lambda k: blake2(k, 256),              # Blake2_256
    2: lambda k: blake2(k, 128) + k,          # Blake2_128Concat
    3: lambda k: twox(k, 128),                # Twox128
    4: lambda k: twox(k, 256),                # Twox256
    5: lambda k: twox(k, 64) + k,             # Twox64Concat
    6: lambda k: k,                           # Identity
}
