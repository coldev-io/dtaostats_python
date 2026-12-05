"""Pure-Python XXH64 (seed) -> substrate twox64/twox128 storage hashers. No third-party dep, so the
shipped package needs only numpy at runtime. Matches the `xxhash` package bit for bit (tested)."""
from __future__ import annotations

_M = (1 << 64) - 1
P1 = 0x9E3779B185EBCA87
P2 = 0xC2B2AE3D27D4EB4F
P3 = 0x165667B19E3779F9
P4 = 0x85EBCA77C2B2AE63
P5 = 0x27D4EB2F165667C5


def _rotl(x, r):
    return ((x << r) | (x >> (64 - r))) & _M


def _round(acc, inp):
    acc = (acc + (inp * P2 & _M)) & _M
    acc = _rotl(acc, 31)
    return (acc * P1) & _M


def _merge(acc, val):
    acc ^= _round(0, val)
    return ((acc * P1 & _M) + P4) & _M


def xxh64(data: bytes, seed: int = 0) -> int:
    n = len(data)
    i = 0
    if n >= 32:
        v1 = (seed + P1 + P2) & _M
        v2 = (seed + P2) & _M
        v3 = seed & _M
        v4 = (seed - P1) & _M
        while i + 32 <= n:
            v1 = _round(v1, int.from_bytes(data[i:i+8], "little")); i += 8
            v2 = _round(v2, int.from_bytes(data[i:i+8], "little")); i += 8
            v3 = _round(v3, int.from_bytes(data[i:i+8], "little")); i += 8
            v4 = _round(v4, int.from_bytes(data[i:i+8], "little")); i += 8
        h = (_rotl(v1, 1) + _rotl(v2, 7) + _rotl(v3, 12) + _rotl(v4, 18)) & _M
        h = _merge(h, v1); h = _merge(h, v2); h = _merge(h, v3); h = _merge(h, v4)
    else:
        h = (seed + P5) & _M
    h = (h + n) & _M
    while i + 8 <= n:
        h ^= _round(0, int.from_bytes(data[i:i+8], "little"))
        h = (_rotl(h, 27) * P1 + P4) & _M
        i += 8
    if i + 4 <= n:
        h ^= (int.from_bytes(data[i:i+4], "little") * P1) & _M
        h = (_rotl(h, 23) * P2 + P3) & _M
        i += 4
    while i < n:
        h ^= (data[i] * P5) & _M
        h = (_rotl(h, 11) * P1) & _M
        i += 1
    h ^= h >> 33
    h = (h * P2) & _M
    h ^= h >> 29
    h = (h * P3) & _M
    h ^= h >> 32
    return h


def twox64(b: bytes) -> bytes:
    return xxh64(b, 0).to_bytes(8, "little")


def twox128(b: bytes) -> bytes:
    return xxh64(b, 0).to_bytes(8, "little") + xxh64(b, 1).to_bytes(8, "little")
