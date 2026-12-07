"""Substrate storage keys and the small SCALE subset used by the pinned schema."""

import hashlib
import json
import struct
from importlib.resources import files

MASK = (1 << 64) - 1
P1, P2, P3, P4, P5 = (
    11400714785074694791, 14029467366897019727, 1609587929392839161,
    9650029242287828579, 2870177450012600261,
)


def rot(x, n):
    return ((x << n) | (x >> (64 - n))) & MASK


def xxh64(data, seed=0):
    """XXH64 reference algorithm; integer overflow is deliberately masked."""
    def rnd(acc, value):
        return (rot((acc + value * P2) & MASK, 31) * P1) & MASK

    n, i = len(data), 0
    if n >= 32:
        vs = [(seed + P1 + P2) & MASK, (seed + P2) & MASK, seed, (seed - P1) & MASK]
        while i <= n - 32:
            for j in range(4):
                vs[j] = rnd(vs[j], struct.unpack_from("<Q", data, i)[0])
                i += 8
        h = sum(rot(v, r) for v, r in zip(vs, [1, 7, 12, 18])) & MASK
        for v in vs:
            h = ((h ^ rnd(0, v)) * P1 + P4) & MASK
    else:
        h = (seed + P5) & MASK
    h = (h + n) & MASK
    while i <= n - 8:
        h = (rot(h ^ rnd(0, struct.unpack_from("<Q", data, i)[0]), 27) * P1 + P4) & MASK
        i += 8
    if i <= n - 4:
        h = (rot(h ^ (struct.unpack_from("<I", data, i)[0] * P1 & MASK), 23) * P2 + P3) & MASK
        i += 4
    while i < n:
        h = rot(h ^ (data[i] * P5 & MASK), 11) * P1 & MASK
        i += 1
    h ^= h >> 33
    h = h * P2 & MASK
    h ^= h >> 29
    h = h * P3 & MASK
    h ^= h >> 32
    return h.to_bytes(8, "little")


def prefix(pallet, name):
    return b"".join(xxh64(s.encode(), seed) for s in (pallet, name) for seed in (0, 1))


def storage_key(field, netuid=None):
    key = prefix(field["pallet"], field["storage"])
    if field.get("map"):
        arg = int(netuid if field.get("arg") is None else field["arg"]).to_bytes(2, "little")
        hasher = field["map"]
        if hasher == "Twox64Concat":
            key += xxh64(arg)
        elif hasher == "Blake2_128Concat":
            key += hashlib.blake2b(arg, digest_size=16).digest()
        elif hasher != "Identity":
            raise ValueError(f"Unsupported map hasher: {hasher}")
        key += arg
    return "0x" + key.hex()


def compact(data, offset=0):
    if offset >= len(data):
        raise ValueError("Truncated SCALE compact value")
    mode = data[offset] & 3
    if mode < 3:
        size = (1, 2, 4)[mode]
        if offset + size > len(data):
            raise ValueError("Truncated SCALE compact value")
        return int.from_bytes(data[offset:offset + size], "little") >> 2, offset + size
    size = (data[offset] >> 2) + 4
    if offset + 1 + size > len(data):
        raise ValueError("Truncated SCALE compact value")
    return int.from_bytes(data[offset + 1:offset + 1 + size], "little"), offset + 1 + size


def decode(raw, field):
    if raw is None:
        if "default" not in field:
            raise ValueError(f"Required storage absent: {field['storage']}")
        return field["default"]
    data = bytes.fromhex(raw.removeprefix("0x"))
    kind = field["codec"]
    if kind == "oracle":
        if len(data) != 24:
            raise ValueError("Malformed TAO/USD oracle state")
        return {"accepted": int.from_bytes(data[:8], "little"),
                "feed": int.from_bytes(data[8:16], "little"),
                "fed_at": int.from_bytes(data[16:24], "little")}
    if kind in ("weights", "gamma"):
        count, pos = compact(data)
        size = 8 if kind == "weights" else 10
        if count > 256 or len(data) != pos + count * size:
            raise ValueError(f"Malformed {kind} storage")
        if kind == "weights":
            return [int.from_bytes(data[i:i + 8], "little") / MASK for i in range(pos, len(data), 8)]
        return [[int.from_bytes(data[i:i + 2], "little"),
                 int.from_bytes(data[i + 2:i + 10], "little") / MASK]
                for i in range(pos, len(data), 10)]
    sizes = {"u16": 2, "u64": 8, "token": 8, "bool": 1,
             "i96f32": 16, "u96f32": 16, "u64f64": 16, "perquintill": 8, "weight": 8}
    if len(data) != sizes[kind]:
        raise ValueError(f"Malformed {field['storage']}: expected {sizes[kind]} bytes, got {len(data)}")
    value = int.from_bytes(data, "little", signed=kind == "i96f32")
    if kind == "bool":
        if value not in (0, 1):
            raise ValueError("Invalid SCALE boolean")
        return bool(value)
    divisor = {"token": 1e9, "i96f32": 2**32, "u96f32": 2**32,
               "u64f64": 2**64, "perquintill": 1e18, "weight": MASK}.get(kind, 1)
    return value / divisor if divisor != 1 else value


def schema(spec_version=498):
    if spec_version not in (497, 498):
        raise ValueError(f"Unsupported runtime version {spec_version}; review and validate the schema first")
    return json.loads(files("dtaostats").joinpath(f"runtime-{spec_version}.json").read_text())
