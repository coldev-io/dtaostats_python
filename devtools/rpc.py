"""Dev-only JSON-RPC helper (uses requests + xxhash). The shipped package will carry its own
stdlib-http + pure-python twox128 port; this is for fast iteration on the verify harness."""
import requests, xxhash, json

ARCHIVE = "https://archive.chain.opentensor.ai:443"
_S = requests.Session()

def rpc(method, params, url=ARCHIVE):
    r = _S.post(url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=60)
    d = r.json()
    if "error" in d:
        raise RuntimeError(f"{method} {params[:1]}: {d['error']}")
    return d["result"]

def twox128(b: bytes) -> bytes:
    return xxhash.xxh64(b, seed=0).intdigest().to_bytes(8, "little") + \
           xxhash.xxh64(b, seed=1).intdigest().to_bytes(8, "little")

def twox64(b: bytes) -> bytes:
    return xxhash.xxh64(b, seed=0).intdigest().to_bytes(8, "little")

def prefix(pallet: str, item: str) -> bytes:
    return twox128(pallet.encode()) + twox128(item.encode())

def head_block():
    h = rpc("chain_getHeader", [])
    return int(h["number"], 16)

def block_hash(n: int) -> str:
    return rpc("chain_getBlockHash", [n])

def map_entries(pallet, item, at_hash, key_len_hex):
    """Return {netuid:int -> value_hex} for an Identity-hashed NetUid map (key = 2-byte LE u16)."""
    pfx = "0x" + prefix(pallet, item).hex()
    out = {}
    start = None
    while True:
        keys = rpc("state_getKeysPaged", [pfx, 500, start, at_hash])
        if not keys:
            break
        vals = rpc("state_queryStorageAt", [keys, at_hash])[0]["changes"]
        vmap = {k: v for k, v in vals}
        for k in keys:
            raw = k[len(pfx):]                       # trailing = identity(netuid) = 2 bytes LE
            netuid = int.from_bytes(bytes.fromhex(raw[:4]), "little")
            out[netuid] = vmap.get(k)
        if len(keys) < 500:
            break
        start = keys[-1]
    return out

def u64le(hexv):
    if hexv is None:
        return 0
    b = bytes.fromhex(hexv[2:])
    return int.from_bytes(b[:8], "little")

def swap_map_entries(item, at_hash, nbytes):
    """Twox64Concat NetUid map under the Swap pallet -> {netuid:int -> int value}.
    Key layout: prefix + twox64(netuid_le2) + netuid_le2, so the netuid is the trailing 2 bytes."""
    pfx = "0x" + prefix("Swap", item).hex()
    out = {}
    start = None
    while True:
        keys = rpc("state_getKeysPaged", [pfx, 500, start, at_hash])
        if not keys:
            break
        changes = rpc("state_queryStorageAt", [keys, at_hash])[0]["changes"]
        vmap = {k: v for k, v in changes}
        for k in keys:
            nu = int.from_bytes(bytes.fromhex(k[-4:]), "little")   # trailing 2 bytes = netuid
            v = vmap.get(k)
            out[nu] = 0 if v is None else int.from_bytes(bytes.fromhex(v[2:])[:nbytes], "little")
        if len(keys) < 500:
            break
        start = keys[-1]
    return out
