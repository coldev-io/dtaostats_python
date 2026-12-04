"""Storage keys and SCALE decoding for the few types dtaostats reads (stdlib only)."""

import hashlib
import struct

_P1, _P2, _P3 = 11400714785074694791, 14029467366897019727, 1609587929392839161
_P4, _P5 = 9650029242287828579, 2870177450012600261
_M = (1 << 64) - 1


def _rotl(x, r):
    return ((x << r) | (x >> (64 - r))) & _M


def _round(acc, lane):
    return (_rotl((acc + lane * _P2) & _M, 31) * _P1) & _M


def xxh64(data: bytes, seed: int = 0) -> int:
    """xxHash64, as used by substrate's twox hashers."""
    n, i = len(data), 0
    if n >= 32:
        v = [(seed + _P1 + _P2) & _M, (seed + _P2) & _M, seed, (seed - _P1) & _M]
        while i + 32 <= n:
            v = [_round(acc, lane) for acc, lane in zip(v, struct.unpack_from("<4Q", data, i))]
            i += 32
        h = (_rotl(v[0], 1) + _rotl(v[1], 7) + _rotl(v[2], 12) + _rotl(v[3], 18)) & _M
        for acc in v:
            h = ((h ^ _round(0, acc)) * _P1 + _P4) & _M
    else:
        h = (seed + _P5) & _M
    h = (h + n) & _M
    while i + 8 <= n:
        h = (_rotl(h ^ _round(0, struct.unpack_from("<Q", data, i)[0]), 27) * _P1 + _P4) & _M
        i += 8
    if i + 4 <= n:
        h = (_rotl(h ^ ((struct.unpack_from("<I", data, i)[0] * _P1) & _M), 23) * _P2 + _P3) & _M
        i += 4
    for byte in data[i:]:
        h = (_rotl(h ^ ((byte * _P5) & _M), 11) * _P1) & _M
    h ^= h >> 33
    h = (h * _P2) & _M
    h ^= h >> 29
    h = (h * _P3) & _M
    return h ^ (h >> 32)


def twox128(data: bytes) -> bytes:
    return struct.pack("<QQ", xxh64(data, 0), xxh64(data, 1))


def prefix(pallet: str, item: str) -> bytes:
    """Storage prefix of `pallet::item`."""
    return twox128(pallet.encode()) + twox128(item.encode())


def netuid_key(pallet: str, item: str, netuid: int, hasher: str = "identity") -> bytes:
    """Key of a map on a `u16` netuid with an `Identity` or `Blake2_128Concat` hasher."""
    raw = struct.pack("<H", netuid)
    if hasher == "blake2_128concat":
        raw = hashlib.blake2b(raw, digest_size=16).digest() + raw
    return prefix(pallet, item) + raw


class Reader:
    """Sequential SCALE decoder over one value."""

    def __init__(self, data: bytes):
        self.data, self.pos = data, 0

    def take(self, n: int) -> bytes:
        if self.pos + n > len(self.data):
            raise ValueError("SCALE value too short")
        chunk = self.data[self.pos:self.pos + n]
        self.pos += n
        return chunk

    def uint(self, size: int) -> int:
        return int.from_bytes(self.take(size), "little")

    def compact(self) -> int:
        first = self.data[self.pos]
        mode = first & 3
        if mode < 3:
            return self.uint(1 << mode) >> 2
        return self.take(1) and self.uint((first >> 2) + 4)

    def bytes_(self) -> bytes:
        return self.take(self.compact())


# Decoders: SCALE bytes -> Python value. Fixed-point types become floats.
def u16(b): return Reader(b).uint(2)
def u64(b): return Reader(b).uint(8)
def boolean(b): return Reader(b).uint(1) == 1
def rao(b): return Reader(b).uint(8) / 1e9                                  # TaoBalance / AlphaBalance
def i96f32(b): return int.from_bytes(b[:16], "little", signed=True) / 2**32
def u96f32(b): return int.from_bytes(b[:16], "little") / 2**32
def u64f64(b): return int.from_bytes(b[:16], "little") / 2**64
def perquintill(b): return Reader(b).uint(8) / 1e18
def utf8(b): return Reader(b).bytes_().decode("utf-8", "replace")


def u64_vec(b):
    r = Reader(b)
    return [r.uint(8) for _ in range(r.compact())]


def gamma_shares(b):
    """BoundedVec<(NetUid, u64)> -> [(target netuid, share 0..1)]."""
    r = Reader(b)
    return [(r.uint(2), r.uint(8) / (2**64 - 1)) for _ in range(r.compact())]


def first_text(b):
    """First field of a struct that starts with a Vec<u8> (subnet identity name)."""
    return utf8(b).strip()
