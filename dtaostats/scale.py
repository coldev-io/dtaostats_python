"""SCALE codec driven by the runtime's own metadata (v14).

The node publishes its type registry and storage layout in `state_getMetadata`.
Decoding through that registry means a storage item is read by its name, and a
type change in a runtime upgrade shows up as a clear error naming the item
instead of silently wrong numbers.
"""

import struct

from .hashing import HASHERS

_PRIMS = ["bool", "char", "str", "u8", "u16", "u32", "u64", "u128", "u256",
          "i8", "i16", "i32", "i64", "i128", "i256"]
_INT_SIZE = {"u8": 1, "u16": 2, "u32": 4, "u64": 8, "u128": 16, "u256": 32,
             "i8": 1, "i16": 2, "i32": 4, "i64": 8, "i128": 16, "i256": 32}


class Reader:
    __slots__ = ("b", "i")

    def __init__(self, data: bytes):
        self.b = data
        self.i = 0

    def take(self, n: int) -> bytes:
        out = self.b[self.i:self.i + n]
        if len(out) != n:
            raise ValueError("unexpected end of SCALE data")
        self.i += n
        return out

    def u8(self) -> int:
        v = self.b[self.i]
        self.i += 1
        return v

    def u32(self) -> int:
        (v,) = struct.unpack_from("<I", self.b, self.i)
        self.i += 4
        return v

    def compact(self) -> int:
        b0 = self.b[self.i]
        mode = b0 & 3
        if mode == 0:
            self.i += 1
            return b0 >> 2
        if mode == 1:
            self.i += 2
            return int.from_bytes(self.b[self.i - 2:self.i], "little") >> 2
        if mode == 2:
            self.i += 4
            return int.from_bytes(self.b[self.i - 4:self.i], "little") >> 2
        n = (b0 >> 2) + 4
        self.i += 1
        return int.from_bytes(self.take(n), "little")

    def string(self) -> str:
        return self.take(self.compact()).decode("utf-8", "replace")

    def option(self, fn):
        return fn() if self.u8() else None

    def vec(self, fn):
        return [fn() for _ in range(self.compact())]


def encode_compact(n: int) -> bytes:
    if n < 1 << 6:
        return bytes([n << 2])
    if n < 1 << 14:
        return ((n << 2) | 1).to_bytes(2, "little")
    if n < 1 << 30:
        return ((n << 2) | 2).to_bytes(4, "little")
    raw = n.to_bytes((n.bit_length() + 7) // 8, "little")
    return bytes([((len(raw) - 4) << 2) | 3]) + raw


class Registry:
    """The portable type registry, with a decoder and a key encoder per type."""

    def __init__(self, types):
        self.types = types  # id -> (path, def_kind, def_data)

    def decode(self, tid: int, r: Reader):
        path, kind, d = self.types[tid]
        if kind == "composite":
            if len(d) == 1 and d[0][0] is None:
                return self.decode(d[0][1], r)       # newtype wrapper
            if all(name is None for name, _ in d):
                return tuple(self.decode(t, r) for _, t in d)
            return {name: self.decode(t, r) for name, t in d}
        if kind == "primitive":
            if d == "bool":
                return r.u8() != 0
            if d == "str":
                return r.string()
            if d == "char":
                return chr(r.u32())
            return int.from_bytes(r.take(_INT_SIZE[d]), "little", signed=d[0] == "i")
        if kind == "sequence":
            inner = self.types[d]
            if inner[1] == "primitive" and inner[2] == "u8":
                return r.take(r.compact())
            return [self.decode(d, r) for _ in range(r.compact())]
        if kind == "array":
            n, t = d
            inner = self.types[t]
            if inner[1] == "primitive" and inner[2] == "u8":
                return r.take(n)
            return [self.decode(t, r) for _ in range(n)]
        if kind == "tuple":
            return tuple(self.decode(t, r) for t in d)
        if kind == "compact":
            return r.compact()
        if kind == "variant":
            idx = r.u8()
            if idx not in d:
                raise ValueError(f"unknown variant index {idx} in {'::'.join(path)}")
            name, fields = d[idx]
            if path and path[-1] == "Option":
                return self.decode(fields[0][1], r) if name == "Some" else None
            if not fields:
                return name
            if len(fields) == 1 and fields[0][0] is None:
                return {name: self.decode(fields[0][1], r)}
            if all(n is None for n, _ in fields):
                return {name: tuple(self.decode(t, r) for _, t in fields)}
            return {name: {n: self.decode(t, r) for n, t in fields}}
        if kind == "bitsequence":
            n = r.compact()
            return r.take((n + 7) // 8)
        raise ValueError(f"cannot decode type kind {kind}")

    def encode(self, tid: int, value) -> bytes:
        """Encode a storage-map key component (integers, account ids, tuples)."""
        path, kind, d = self.types[tid]
        if kind == "composite":
            if len(d) == 1:
                return self.encode(d[0][1], value)
            return b"".join(self.encode(t, v) for (_, t), v in zip(d, value))
        if kind == "primitive":
            if d == "bool":
                return bytes([1 if value else 0])
            return int(value).to_bytes(_INT_SIZE[d], "little", signed=d[0] == "i")
        if kind == "array":
            return bytes(value)
        if kind == "tuple":
            return b"".join(self.encode(t, v) for t, v in zip(d, value))
        if kind == "compact":
            return encode_compact(int(value))
        if kind == "sequence":
            return encode_compact(len(value)) + b"".join(self.encode(d, v) for v in value)
        raise ValueError(f"cannot encode key of type kind {kind} ({'::'.join(path)})")


class StorageItem:
    __slots__ = ("pallet", "name", "prefix", "hashers", "key_types", "value_type", "default", "optional")

    def __init__(self, pallet, name, prefix, hashers, key_types, value_type, default, optional):
        self.pallet = pallet
        self.name = name
        self.prefix = prefix              # twox128(pallet) + twox128(item)
        self.hashers = hashers
        self.key_types = key_types
        self.value_type = value_type
        self.default = default            # raw SCALE bytes of the default value
        self.optional = optional


class Metadata:
    """Runtime metadata v14: the type registry, storage items and constants."""

    def __init__(self, raw: bytes):
        r = Reader(raw)
        if r.take(4) != b"meta":
            raise ValueError("not runtime metadata")
        version = r.u8()
        if version != 14:
            raise ValueError(f"metadata v{version} is not supported (expected v14)")
        self.registry = Registry(self._types(r))
        self.storage = {}
        self.constants = {}
        from .hashing import twox
        for _ in range(r.compact()):
            pallet = r.string()
            storage = r.option(lambda: (r.string(), r.vec(lambda: self._entry(r))))
            r.option(r.compact)                       # calls
            r.option(r.compact)                       # events
            consts = r.vec(lambda: (r.string(), r.compact(), r.take(r.compact()), r.vec(r.string)))
            r.option(r.compact)                       # errors
            r.u8()                                    # pallet index
            if storage:
                prefix, entries = storage
                for name, optional, (hashers, key_types, vtype), default in entries:
                    self.storage[(pallet, name)] = StorageItem(
                        pallet, name, twox(prefix.encode(), 128) + twox(name.encode(), 128),
                        hashers, key_types, vtype, default, optional)
            for name, tid, value, _docs in consts:
                self.constants[(pallet, name)] = (tid, value)

    @staticmethod
    def _types(r: Reader):
        types = {}
        for _ in range(r.compact()):
            tid = r.compact()
            path = r.vec(r.string)
            r.vec(lambda: (r.string(), r.option(r.compact)))      # type params
            kind = r.u8()
            field = lambda: (r.option(r.string), r.compact(), r.option(r.string), r.vec(r.string))  # noqa: E731
            if kind == 0:
                d = [(n, t) for n, t, _, _ in r.vec(field)]
                k = "composite"
            elif kind == 1:
                d = {}
                for _v in range(r.compact()):
                    name = r.string()
                    fields = [(n, t) for n, t, _, _ in r.vec(field)]
                    idx = r.u8()
                    r.vec(r.string)
                    d[idx] = (name, fields)
                k = "variant"
            elif kind == 2:
                d, k = r.compact(), "sequence"
            elif kind == 3:
                d, k = (r.u32(), r.compact()), "array"
            elif kind == 4:
                d, k = r.vec(r.compact), "tuple"
            elif kind == 5:
                d, k = _PRIMS[r.u8()], "primitive"
            elif kind == 6:
                d, k = r.compact(), "compact"
            elif kind == 7:
                d, k = (r.compact(), r.compact()), "bitsequence"
            else:
                raise ValueError(f"unknown type def {kind}")
            r.vec(r.string)                                       # docs
            types[tid] = (path, k, d)
        return types

    def _entry(self, r: Reader):
        name = r.string()
        optional = r.u8() == 0
        if r.u8() == 0:
            ty = ([], [], r.compact())
        else:
            hashers = r.vec(r.u8)
            key, value = r.compact(), r.compact()
            if len(hashers) == 1:
                key_types = [key]
            else:
                _p, kind, d = self.registry.types[key]
                key_types = list(d) if kind == "tuple" else [key]
            ty = (hashers, key_types, value)
        default = r.take(r.compact())
        r.vec(r.string)
        return name, optional, ty, default

    # --- storage helpers -------------------------------------------------

    def item(self, pallet: str, name: str) -> StorageItem:
        try:
            return self.storage[(pallet, name)]
        except KeyError:
            raise KeyError(f"storage item {pallet}::{name} is not in this runtime") from None

    def key(self, pallet: str, name: str, *keys) -> str:
        it = self.item(pallet, name)
        if len(keys) != len(it.hashers):
            raise ValueError(f"{pallet}::{name} takes {len(it.hashers)} key(s), got {len(keys)}")
        out = it.prefix
        for h, t, k in zip(it.hashers, it.key_types, keys):
            out += HASHERS[h](self.registry.encode(t, k))
        return "0x" + out.hex()

    def decode_value(self, it: StorageItem, raw):
        """Decode a value as read from the node; None means the key is absent."""
        if raw is None:
            if it.optional:
                return None
            data = it.default
        else:
            data = bytes.fromhex(raw[2:])
        return self.registry.decode(it.value_type, Reader(data))

    def constant(self, pallet: str, name: str):
        tid, value = self.constants[(pallet, name)]
        return self.registry.decode(tid, Reader(value))
