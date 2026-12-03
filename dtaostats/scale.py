"""Decoders for the few SCALE-encoded types found in the storage we read."""

from __future__ import annotations


def uint(data: bytes) -> int:
    """Unsigned little-endian integer of any width (u8 to u128)."""
    return int.from_bytes(data, "little")


def boolean(data: bytes) -> bool:
    return data[0] != 0


def fixed(frac_bits: int, signed: bool = False):
    """Decoder for a substrate-fixed number, returned as its raw bit pattern.

    The caller divides by 2**frac_bits when a real number is wanted; keeping
    the integer preserves every bit the chain stores.
    """

    def decode(data: bytes) -> int:
        return int.from_bytes(data, "little", signed=signed)

    decode.frac_bits = frac_bits
    return decode


u64f64 = fixed(64)
u96f32 = fixed(32)
i96f32 = fixed(32, signed=True)


def compact(data: bytes, offset: int = 0) -> tuple[int, int]:
    """Decode a compact integer, returning (value, next offset)."""
    mode = data[offset] & 3
    if mode == 0:
        return data[offset] >> 2, offset + 1
    if mode == 1:
        return int.from_bytes(data[offset : offset + 2], "little") >> 2, offset + 2
    if mode == 2:
        return int.from_bytes(data[offset : offset + 4], "little") >> 2, offset + 4
    length = (data[offset] >> 2) + 4
    return int.from_bytes(data[offset + 1 : offset + 1 + length], "little"), offset + 1 + length


def leading_compact(data: bytes) -> int:
    """The first field of a struct that begins with a compact integer."""
    return compact(data)[0]


def hexstr(data: bytes) -> str:
    """Raw bytes such as a block hash, as the node prints them."""
    return "0x" + data.hex()


def u64s(data: bytes) -> list[int]:
    """A struct of u64 fields, in their order."""
    return [uint(data[i : i + 8]) for i in range(0, len(data), 8)]


def vec_u64(data: bytes) -> list[int]:
    count, offset = compact(data)
    return [uint(data[offset + 8 * i : offset + 8 * i + 8]) for i in range(count)]


def vec_netuid_u64(data: bytes) -> list[tuple[int, int]]:
    """Vec<(NetUid, u64)>: a u16 followed by a u64 per element."""
    count, offset = compact(data)
    pairs = []
    for _ in range(count):
        pairs.append((uint(data[offset : offset + 2]), uint(data[offset + 2 : offset + 10])))
        offset += 10
    return pairs
