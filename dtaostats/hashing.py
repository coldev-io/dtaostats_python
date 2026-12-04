"""Storage key hashing: xxHash64 (twox) and blake2, as the substrate runtime uses them.

xxHash64 is not in the standard library, so it is written out here. It only hashes
the few hundred storage keys a run needs, once, so speed does not matter.
"""
from __future__ import annotations

import hashlib
import struct

_P1 = 11400714785074694791
_P2 = 14029467366897019727
_P3 = 1609587929392839161
_P4 = 9650029242287828579
_P5 = 2870177450012600261
_M = (1 << 64) - 1


def _rotl(x: int, r: int) -> int:
    return ((x << r) | (x >> (64 - r))) & _M


def _round(acc: int, lane: int) -> int:
    acc = (acc + lane * _P2) & _M
    acc = _rotl(acc, 31)
    return (acc * _P1) & _M


def _merge(acc: int, val: int) -> int:
    acc ^= _round(0, val)
    return (acc * _P1 + _P4) & _M


def xxh64(data: bytes, seed: int = 0) -> int:
    n = len(data)
    i = 0
    if n >= 32:
        v1 = (seed + _P1 + _P2) & _M
        v2 = (seed + _P2) & _M
        v3 = seed & _M
        v4 = (seed - _P1) & _M
        while i + 32 <= n:
            a, b, c, d = struct.unpack_from("<4Q", data, i)
            v1 = _round(v1, a)
            v2 = _round(v2, b)
            v3 = _round(v3, c)
            v4 = _round(v4, d)
            i += 32
        h = (_rotl(v1, 1) + _rotl(v2, 7) + _rotl(v3, 12) + _rotl(v4, 18)) & _M
        h = _merge(h, v1)
        h = _merge(h, v2)
        h = _merge(h, v3)
        h = _merge(h, v4)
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


def twox(data: bytes, nbytes: int) -> bytes:
    """Concatenated little-endian xxh64 digests with seeds 0, 1, ... (twox_64/128/256)."""
    return b"".join(struct.pack("<Q", xxh64(data, s)) for s in range(nbytes // 8))


def twox128(data: bytes) -> bytes:
    return twox(data, 16)


def twox64concat(data: bytes) -> bytes:
    return twox(data, 8) + data


def blake2_128concat(data: bytes) -> bytes:
    return hashlib.blake2b(data, digest_size=16).digest() + data


def identity(data: bytes) -> bytes:
    return data


HASHERS = {
    "Identity": identity,
    "Twox64Concat": twox64concat,
    "Blake2_128Concat": blake2_128concat,
}


def prefix(pallet: str, item: str) -> bytes:
    return twox128(pallet.encode()) + twox128(item.encode())
