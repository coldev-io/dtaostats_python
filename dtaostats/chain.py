"""Stdlib JSON-RPC client + substrate storage access for the shipped package (no third-party dep).
Talks HTTP(S) JSON-RPC to a subtensor node (the owner's local archive node, or a public endpoint)."""
from __future__ import annotations
import json
import os
import time
import urllib.error
import urllib.request
from .xxh import twox64, twox128

DEFAULT_URL = os.environ.get("DTAOSTATS_RPC_URL", "https://archive.chain.opentensor.ai:443")


class Rpc:
    def __init__(self, url: str = DEFAULT_URL, timeout: int = 60, retries: int = 5):
        self.url = url
        self.timeout = timeout
        self.retries = retries
        self._id = 0

    def call(self, method: str, params):
        self._id += 1
        body = json.dumps({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}).encode()
        delay = 1.0
        for attempt in range(self.retries):
            try:
                req = urllib.request.Request(self.url, data=body, headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=self.timeout) as r:  # noqa: S310 - operator-configured RPC URL
                    d = json.loads(r.read())
                if "error" in d:
                    raise RuntimeError(f"{method}: {d['error']}")
                return d["result"]
            except urllib.error.HTTPError as e:
                if e.code in (429, 500, 502, 503, 504) and attempt < self.retries - 1:
                    time.sleep(delay); delay = min(delay * 2, 30); continue
                raise
            except (urllib.error.URLError, TimeoutError) as e:
                if attempt < self.retries - 1:
                    time.sleep(delay); delay = min(delay * 2, 30); continue
                raise RuntimeError(f"{method}: {e}")
        raise RuntimeError(f"{method}: retries exhausted")

    # --- chain ---
    def finalized_hash(self):
        return self.call("chain_getFinalizedHead", [])

    def header_number(self, block_hash=None):
        h = self.call("chain_getHeader", [block_hash] if block_hash else [])
        return int(h["number"], 16)

    def block_hash(self, n):
        return self.call("chain_getBlockHash", [n])

    def runtime_version(self, at=None):
        return self.call("state_getRuntimeVersion", [at] if at else [])

    # --- storage ---
    @staticmethod
    def prefix(pallet, item):
        return twox128(pallet.encode()) + twox128(item.encode())

    def storage(self, key_hex, at):
        return self.call("state_getStorage", [key_hex, at])

    def value(self, pallet, item, at, nbytes, signed=False):
        v = self.storage("0x" + self.prefix(pallet, item).hex(), at)
        return None if v is None else int.from_bytes(bytes.fromhex(v[2:])[:nbytes], "little", signed=signed)

    def map_entries(self, pallet, item, at):
        """Identity-hashed NetUid map -> {netuid:int -> value_hex}."""
        pfx = "0x" + self.prefix(pallet, item).hex()
        out, start = {}, None
        while True:
            keys = self.call("state_getKeysPaged", [pfx, 500, start, at])
            if not keys:
                break
            changes = self.call("state_queryStorageAt", [keys, at])[0]["changes"]
            vmap = dict(changes)
            for k in keys:
                out[int.from_bytes(bytes.fromhex(k[len(pfx):len(pfx)+4]), "little")] = vmap.get(k)
            if len(keys) < 500:
                break
            start = keys[-1]
        return out

    def swap_map(self, item, at, nbytes):
        """Twox64Concat NetUid map under the Swap pallet -> {netuid:int -> int}."""
        pfx = "0x" + self.prefix("Swap", item).hex()
        out, start = {}, None
        while True:
            keys = self.call("state_getKeysPaged", [pfx, 500, start, at])
            if not keys:
                break
            changes = self.call("state_queryStorageAt", [keys, at])[0]["changes"]
            vmap = dict(changes)
            for k in keys:
                nu = int.from_bytes(bytes.fromhex(k[-4:]), "little")
                v = vmap.get(k)
                out[nu] = 0 if v is None else int.from_bytes(bytes.fromhex(v[2:])[:nbytes], "little")
            if len(keys) < 500:
                break
            start = keys[-1]
        return out


def u64le(h):
    return 0 if h is None else int.from_bytes(bytes.fromhex(h[2:])[:8], "little")


def i128le(h, signed):
    return 0 if h is None else int.from_bytes(bytes.fromhex(h[2:])[:16], "little", signed=signed)
