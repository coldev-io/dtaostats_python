"""SCALE decoding of the few value types the model reads.

Fixed-point values are kept as their raw bits (Python ints) so the model can run the
runtime's own fixed-point arithmetic on them; dtaostats/fixed.py converts to floats.
"""
from __future__ import annotations


class Reader:
    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    def take(self, n: int) -> bytes:
        if self.pos + n > len(self.data):
            raise ValueError("SCALE: value too short")
        out = self.data[self.pos : self.pos + n]
        self.pos += n
        return out

    def uint(self, nbytes: int) -> int:
        return int.from_bytes(self.take(nbytes), "little")

    def sint(self, nbytes: int) -> int:
        return int.from_bytes(self.take(nbytes), "little", signed=True)

    def compact(self) -> int:
        b0 = self.data[self.pos]
        mode = b0 & 3
        if mode == 0:
            self.pos += 1
            return b0 >> 2
        if mode == 1:
            return self.uint(2) >> 2
        if mode == 2:
            return self.uint(4) >> 2
        self.pos += 1
        return self.uint((b0 >> 2) + 4)


def _decode(kind: str, r: Reader):
    if kind == "bool":
        return r.uint(1) != 0
    if kind in ("u8", "enum"):
        return r.uint(1)
    if kind == "u16":
        return r.uint(2)
    if kind == "u32":
        return r.uint(4)
    if kind in ("u64", "Perquintill"):
        return r.uint(8)
    if kind in ("u128", "U64F64", "U96F32"):
        return r.uint(16)
    if kind in ("I96F32", "I64F64"):
        return r.sint(16)
    if kind == "i64":
        return r.sint(8)
    if kind == "Vec<u64>":
        return [r.uint(8) for _ in range(r.compact())]
    if kind == "Vec<(u16,u64)>":
        return [[r.uint(2), r.uint(8)] for _ in range(r.compact())]
    if kind == "Bytes":
        return r.take(r.compact())
    if kind == "LastRuntimeUpgradeInfo":
        return r.compact()  # spec_version (the spec name follows)
    if kind == "TaoUsdPriceState":
        return {"accepted": r.uint(8), "feed": r.uint(8), "fed_at": r.uint(8)}
    raise ValueError(f"unknown SCALE kind {kind}")


def decode(kind: str, hexval: str | None):
    """Decode a storage value given as 0x-hex; None stays None (absent key)."""
    if hexval is None:
        return None
    return _decode(kind, Reader(bytes.fromhex(hexval[2:])))


def encode_u16(v: int) -> bytes:
    return v.to_bytes(2, "little")
