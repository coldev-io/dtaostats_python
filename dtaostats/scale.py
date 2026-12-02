"""Minimal SCALE codec and storage-key hashing.

Only the handful of primitive shapes used by the storage items we read are
supported. Keeping this in-tree avoids pulling a full metadata-driven codec
(and its native dependencies) for ~40 fixed storage items whose types are
pinned in ``storage.py`` and checked against chain metadata in the tests.
"""
from __future__ import annotations

import hashlib
import struct

_MASK64 = 0xFFFFFFFFFFFFFFFF
_P1 = 11400714785074694791
_P2 = 14029467366897019727
_P3 = 1609587929392839161
_P4 = 9650029242287828579
_P5 = 2870177450012600261


def _rotl(x: int, r: int) -> int:
    return ((x << r) | (x >> (64 - r))) & _MASK64


def _round(acc: int, lane: int) -> int:
    acc = (acc + lane * _P2) & _MASK64
    return (_rotl(acc, 31) * _P1) & _MASK64


def _merge(acc: int, val: int) -> int:
    acc ^= _round(0, val)
    return (acc * _P1 + _P4) & _MASK64


def xxh64(data: bytes, seed: int = 0) -> int:
    """Pure-python xxHash64 (only used for a few hundred short keys per run)."""
    n = len(data)
    i = 0
    if n >= 32:
        v1 = (seed + _P1 + _P2) & _MASK64
        v2 = (seed + _P2) & _MASK64
        v3 = seed & _MASK64
        v4 = (seed - _P1) & _MASK64
        while i <= n - 32:
            a, b, c, d = struct.unpack_from("<4Q", data, i)
            v1, v2, v3, v4 = _round(v1, a), _round(v2, b), _round(v3, c), _round(v4, d)
            i += 32
        h = (_rotl(v1, 1) + _rotl(v2, 7) + _rotl(v3, 12) + _rotl(v4, 18)) & _MASK64
        for v in (v1, v2, v3, v4):
            h = _merge(h, v)
    else:
        h = (seed + _P5) & _MASK64
    h = (h + n) & _MASK64
    while i <= n - 8:
        (k,) = struct.unpack_from("<Q", data, i)
        h ^= _round(0, k)
        h = (_rotl(h, 27) * _P1 + _P4) & _MASK64
        i += 8
    if i <= n - 4:
        (k,) = struct.unpack_from("<I", data, i)
        h ^= (k * _P1) & _MASK64
        h = (_rotl(h, 23) * _P2 + _P3) & _MASK64
        i += 4
    while i < n:
        h ^= (data[i] * _P5) & _MASK64
        h = (_rotl(h, 11) * _P1) & _MASK64
        i += 1
    h ^= h >> 33
    h = (h * _P2) & _MASK64
    h ^= h >> 29
    h = (h * _P3) & _MASK64
    h ^= h >> 32
    return h


def twox128(data: bytes) -> bytes:
    return struct.pack("<QQ", xxh64(data, 0), xxh64(data, 1))


def twox64(data: bytes) -> bytes:
    return struct.pack("<Q", xxh64(data, 0))


def blake2_128(data: bytes) -> bytes:
    return hashlib.blake2b(data, digest_size=16).digest()


# --- storage key hashers: return (hashed bytes, length of the raw key suffix or 0) ---

def hash_key(hasher: str, raw: bytes) -> bytes:
    if hasher == "Identity":
        return raw
    if hasher == "Twox64Concat":
        return twox64(raw) + raw
    if hasher == "Blake2_128Concat":
        return blake2_128(raw) + raw
    raise ValueError(f"unsupported hasher {hasher}")


# length of the hash prefix that precedes the raw key for each "concat" hasher
HASH_PREFIX_LEN = {"Identity": 0, "Twox64Concat": 8, "Blake2_128Concat": 16}


def storage_prefix(pallet: str, item: str) -> bytes:
    return twox128(pallet.encode()) + twox128(item.encode())


# --- decoders -------------------------------------------------------------

class Reader:
    __slots__ = ("b", "i")

    def __init__(self, b: bytes):
        self.b = b
        self.i = 0

    def take(self, n: int) -> bytes:
        out = self.b[self.i:self.i + n]
        if len(out) != n:
            raise ValueError("SCALE: unexpected end of input")
        self.i += n
        return out

    def compact(self) -> int:
        b0 = self.b[self.i]
        mode = b0 & 3
        if mode == 0:
            self.i += 1
            return b0 >> 2
        if mode == 1:
            return int.from_bytes(self.take(2), "little") >> 2
        if mode == 2:
            return int.from_bytes(self.take(4), "little") >> 2
        self.i += 1
        return int.from_bytes(self.take((b0 >> 2) + 4), "little")


def _uint(n: int):
    return lambda r: int.from_bytes(r.take(n), "little")


def _sint(n: int):
    return lambda r: int.from_bytes(r.take(n), "little", signed=True)


u8, u16, u32, u64, u128 = _uint(1), _uint(2), _uint(4), _uint(8), _uint(16)
i128 = _sint(16)


def boolean(r: Reader) -> bool:
    return r.take(1) != b"\x00"


def account(r: Reader) -> bytes:
    return r.take(32)


def vec(inner):
    def dec(r: Reader):
        return [inner(r) for _ in range(r.compact())]
    return dec


def tup(*inners):
    return lambda r: tuple(f(r) for f in inners)


# Fixed-point numbers are stored as their raw bit pattern.
def u64f64(r: Reader) -> float:
    return u128(r) / 2.0**64


def u96f32(r: Reader) -> float:
    return u128(r) / 2.0**32


def i96f32(r: Reader) -> float:
    return i128(r) / 2.0**32


def safe_float(r: Reader) -> float:
    """share-pool SafeFloat { mantissa: u128, exponent: i64 } = mantissa * 10^exponent."""
    mantissa = u128(r)
    return mantissa * 10.0 ** _sint(8)(r)


def last_runtime_upgrade(r: Reader) -> int:
    """frame_system LastRuntimeUpgradeInfo { spec_version: Compact<u32>, spec_name } -> spec."""
    spec = r.compact()
    r.take(r.compact())
    return spec


def decode(decoder, data: bytes):
    r = Reader(data)
    out = decoder(r)
    if r.i != len(data):
        raise ValueError(f"SCALE: {len(data) - r.i} trailing bytes")
    return out


# --- SS58 (for human-readable owner keys in the output) ------------------

_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def ss58(pubkey: bytes, prefix: int = 42) -> str:
    body = bytes([prefix]) + pubkey
    checksum = hashlib.blake2b(b"SS58PRE" + body, digest_size=64).digest()[:2]
    n = int.from_bytes(body + checksum, "big")
    out = ""
    while n:
        n, rem = divmod(n, 58)
        out = _B58[rem] + out
    return out
