"""Storage keys and SCALE decoding for the handful of types dtaostats reads.

Substrate storage keys are ``twox128(pallet) ++ twox128(item) ++ hasher(key)``.
Only the hashers and value types used by the items in ``storage.py`` are
implemented here, in pure Python, so the backend needs no substrate library.
"""

from __future__ import annotations

import hashlib
import struct

_P1 = 0x9E3779B185EBCA87
_P2 = 0xC2B2AE3D27D4EB4F
_P3 = 0x165667B19E3779F9
_P4 = 0x85EBCA77C2B2AE63
_P5 = 0x27D4EB2F165667C5
_MASK = (1 << 64) - 1


def _rotl(x: int, r: int) -> int:
    return ((x << r) | (x >> (64 - r))) & _MASK


def _round(acc: int, lane: int) -> int:
    acc = (acc + lane * _P2) & _MASK
    return (_rotl(acc, 31) * _P1) & _MASK


def _merge(acc: int, val: int) -> int:
    acc ^= _round(0, val)
    return (acc * _P1 + _P4) & _MASK


def xxh64(data: bytes, seed: int = 0) -> int:
    """XXH64, as used by substrate's twox hashers."""
    n = len(data)
    p = 0
    if n >= 32:
        v1 = (seed + _P1 + _P2) & _MASK
        v2 = (seed + _P2) & _MASK
        v3 = seed & _MASK
        v4 = (seed - _P1) & _MASK
        while p + 32 <= n:
            v1 = _round(v1, int.from_bytes(data[p:p + 8], "little"))
            v2 = _round(v2, int.from_bytes(data[p + 8:p + 16], "little"))
            v3 = _round(v3, int.from_bytes(data[p + 16:p + 24], "little"))
            v4 = _round(v4, int.from_bytes(data[p + 24:p + 32], "little"))
            p += 32
        h = (_rotl(v1, 1) + _rotl(v2, 7) + _rotl(v3, 12) + _rotl(v4, 18)) & _MASK
        for v in (v1, v2, v3, v4):
            h = _merge(h, v)
    else:
        h = (seed + _P5) & _MASK
    h = (h + n) & _MASK
    while p + 8 <= n:
        h ^= _round(0, int.from_bytes(data[p:p + 8], "little"))
        h = (_rotl(h, 27) * _P1 + _P4) & _MASK
        p += 8
    if p + 4 <= n:
        h ^= (int.from_bytes(data[p:p + 4], "little") * _P1) & _MASK
        h = (_rotl(h, 23) * _P2 + _P3) & _MASK
        p += 4
    while p < n:
        h ^= (data[p] * _P5) & _MASK
        h = (_rotl(h, 11) * _P1) & _MASK
        p += 1
    h ^= h >> 33
    h = (h * _P2) & _MASK
    h ^= h >> 29
    h = (h * _P3) & _MASK
    h ^= h >> 32
    return h


def twox128(data: bytes) -> bytes:
    return xxh64(data, 0).to_bytes(8, "little") + xxh64(data, 1).to_bytes(8, "little")


def twox64_concat(data: bytes) -> bytes:
    return xxh64(data, 0).to_bytes(8, "little") + data


def blake2_128_concat(data: bytes) -> bytes:
    return hashlib.blake2b(data, digest_size=16).digest() + data


HASHERS = {
    "Identity": lambda b: b,
    "Twox64Concat": twox64_concat,
    "Blake2_128Concat": blake2_128_concat,
}


def storage_prefix(pallet: str, item: str) -> bytes:
    return twox128(pallet.encode()) + twox128(item.encode())


def u16_key(value: int) -> bytes:
    return struct.pack("<H", value)


# --------------------------------------------------------------- decoding --

class Reader:
    """Cursor over a SCALE encoded byte string."""

    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    def take(self, n: int) -> bytes:
        if self.pos + n > len(self.data):
            raise ValueError(f"SCALE: need {n} bytes at {self.pos}, have {len(self.data) - self.pos}")
        chunk = self.data[self.pos:self.pos + n]
        self.pos += n
        return chunk

    def uint(self, nbytes: int) -> int:
        return int.from_bytes(self.take(nbytes), "little")

    def sint(self, nbytes: int) -> int:
        return int.from_bytes(self.take(nbytes), "little", signed=True)

    def compact(self) -> int:
        first = self.data[self.pos]
        mode = first & 0b11
        if mode == 0:
            self.pos += 1
            return first >> 2
        if mode == 1:
            return self.uint(2) >> 2
        if mode == 2:
            return self.uint(4) >> 2
        self.pos += 1
        return self.uint((first >> 2) + 4)

    def bytes_vec(self) -> bytes:
        return self.take(self.compact())


# Value decoders: each takes a Reader and returns a Python value. Fixed-point
# numbers are returned as floats except where the raw integer matters to the
# simulation (moving price bits), which keep their own decoder.

def u8(r: Reader) -> int: return r.uint(1)
def u16(r: Reader) -> int: return r.uint(2)
def u64(r: Reader) -> int: return r.uint(8)
def u128(r: Reader) -> int: return r.uint(16)
def boolean(r: Reader) -> bool: return r.uint(1) == 1
def i64(r: Reader) -> int: return r.sint(8)


def i96f32_bits(r: Reader) -> int:
    """I96F32 as its raw signed 128-bit integer (value * 2**32)."""
    return r.sint(16)


def i96f32(r: Reader) -> float: return r.sint(16) / 2**32
def u96f32(r: Reader) -> float: return r.uint(16) / 2**32
def u64f64(r: Reader) -> float: return r.uint(16) / 2**64
def i64f64(r: Reader) -> float: return r.sint(16) / 2**64


def option(inner):
    def decode(r: Reader):
        return inner(r) if r.uint(1) == 1 else None
    return decode


def vec(inner):
    def decode(r: Reader):
        return [inner(r) for _ in range(r.compact())]
    return decode


def tuple_of(*inners):
    def decode(r: Reader):
        return tuple(inner(r) for inner in inners)
    return decode


def text(r: Reader) -> str:
    return r.bytes_vec().decode("utf-8", errors="replace")


def decode(decoder, hex_value: str | None, default=None):
    """Decode a ``0x..`` storage value; ``None`` (absent key) gives ``default``."""
    if hex_value is None:
        return default
    return decoder(Reader(bytes.fromhex(hex_value[2:])))
