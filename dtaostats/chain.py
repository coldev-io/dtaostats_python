"""Read one consistent snapshot of the chain state the stats need.

A run costs a handful of RPC calls, all pinned to one block hash:
  1. the block hash (finalised head, or the hash of a given block number),
  2. every value in a single `state_queryStorageAt` batch (about 3,000 keys).

The list of netuids (`NetworksAdded`, a paged key listing plus a read) is kept between runs.
The batch also reads `TotalNetworks` and each kept netuid's `NetworksAdded` flag. Registering
and dissolving a subnet both change `TotalNetworks` with the flag (subtensor v497,
subnets/subnet.rs init_new_network and subnets/dissolution.rs), so if the count is what it was
when the list was taken and every kept netuid is still added, the list is unchanged. Otherwise,
or when the runtime changes, the list is taken again and the batch re-read at the same hash.

The snapshot is kept as raw chain integers (fixed-point numbers as their `bits`), so it can be
saved as a test fixture and decoded offline exactly as it is decoded live.
"""

from __future__ import annotations

import json
from pathlib import Path

from async_substrate_interface import AsyncSubstrateInterface

# Values read once per run. (pallet, storage item)
GLOBAL_ITEMS = [
    ("Timestamp", "Now"),
    ("SubtensorModule", "TotalIssuance"),
    ("SubtensorModule", "TaoWeight"),
    ("SubtensorModule", "EmissionGateBar"),
    ("SubtensorModule", "EmissionGateExponent"),
    ("SubtensorModule", "EmissionBarRank"),
    ("SubtensorModule", "EmissionBarQuantile"),
    ("SubtensorModule", "NetworkImmunityPeriod"),
    ("SubtensorModule", "TaoInRefundDeploymentBlock"),
    ("SubtensorModule", "TotalNetworks"),  # checks the kept netuid list, see above
]

# Values read for every netuid, root included (root's SubnetTAO feeds the root proportion).
SUBNET_ITEMS = [
    ("SubtensorModule", "SubnetTAO"),
    ("SubtensorModule", "SubnetAlphaIn"),
    ("SubtensorModule", "SubnetAlphaOut"),
    ("SubtensorModule", "SubnetProtocolAlpha"),
    ("SubtensorModule", "TotalAlphaStaked"),
    ("SubtensorModule", "RootProp"),
    ("SubtensorModule", "MinerBurned"),
    ("SubtensorModule", "SubnetEmissionWeights"),
    ("SubtensorModule", "SubnetGammaEmission"),
    ("SubtensorModule", "SubnetMovingPrice"),
    ("SubtensorModule", "NetworkRegisteredAt"),
    ("SubtensorModule", "FirstEmissionBlockNumber"),
    ("SubtensorModule", "SubtokenEnabled"),
    ("SubtensorModule", "NetworkRegistrationAllowed"),
    ("SubtensorModule", "SubnetEmissionEnabled"),
    ("SubtensorModule", "SubnetMechanism"),
    ("SubtensorModule", "SubnetAlphaOutEmission"),
    ("SubtensorModule", "SubnetAlphaInEmission"),
    ("SubtensorModule", "SubnetTaoInEmission"),
    ("SubtensorModule", "SubnetExcessTao"),
    ("Swap", "SwapBalancer"),
    ("Swap", "BalancerTaoReservoir"),
    ("Swap", "BalancerAlphaReservoir"),
    ("AlphaAssets", "AlphaBurned"),
    ("SubtensorModule", "NetworksAdded"),  # checks the kept netuid list, see above
]


def _plain(value):
    """Strip the decoder's wrappers: fixed-point {'bits': n} and Balancer {'quote': n}."""
    if isinstance(value, dict):
        if "bits" in value:
            return value["bits"]
        if "quote" in value:
            return value["quote"]
    if isinstance(value, tuple):
        return list(value)
    return value


class ChainReader:
    """One websocket connection. The netuid list and storage keys are kept per runtime."""

    def __init__(self, url: str):
        self.url = url
        self.substrate = AsyncSubstrateInterface(url)
        self._key_cache: tuple | None = None
        self._listed: tuple | None = None  # (runtime version, netuids, TotalNetworks when listed)

    async def __aenter__(self):
        await self.substrate.initialize()
        return self

    async def __aexit__(self, *exc):
        await self.substrate.close()

    async def block_hash(self, block: int | None = None) -> tuple[int, str]:
        if block is None:
            block_hash = await self.substrate.get_chain_finalised_head()
            block = await self.substrate.get_block_number(block_hash)
        else:
            block_hash = await self.substrate.get_block_hash(block)
        return block, block_hash

    async def _netuids(self, block_hash: str) -> list[int]:
        result = await self.substrate.query_map(
            "SubtensorModule", "NetworksAdded", block_hash=block_hash, page_size=1000
        )
        netuids = []
        async for key, added in result:
            if _plain(getattr(added, "value", added)):
                netuids.append(int(getattr(key, "value", key)))
        return sorted(netuids)

    async def _keys(self, block_hash: str, version: int, netuids: list[int]):
        cache_id = (version, tuple(netuids))
        if self._key_cache and self._key_cache[0] == cache_id:
            return self._key_cache[1]
        keys = []
        for pallet, name in GLOBAL_ITEMS:
            sk = await self.substrate.create_storage_key(pallet, name, [], block_hash=block_hash)
            keys.append((sk, None, name))
        for netuid in netuids:
            for pallet, name in SUBNET_ITEMS:
                sk = await self.substrate.create_storage_key(pallet, name, [netuid], block_hash=block_hash)
                keys.append((sk, netuid, name))
        self._key_cache = (cache_id, keys)
        return keys

    async def snapshot(self, block: int | None = None, block_hash: str | None = None) -> dict:
        """Raw state at `block` (default: finalised head) as plain JSON-able integers."""
        if block is None or block_hash is None:
            block, block_hash = await self.block_hash(block)
        version = (await self.substrate.init_runtime(block_hash=block_hash)).runtime_version
        if self._listed and self._listed[0] == version:
            raw = await self._read(block, block_hash, version, self._listed[1])
            total = raw["globals"]["TotalNetworks"]
            if total == self._listed[2] and all(s.get("NetworksAdded") for s in raw["subnets"].values()):
                return raw
        netuids = await self._netuids(block_hash)
        raw = await self._read(block, block_hash, version, netuids)
        self._listed = (version, netuids, raw["globals"]["TotalNetworks"])
        return raw

    async def _read(self, block: int, block_hash: str, version: int, netuids: list[int]) -> dict:
        keys = await self._keys(block_hash, version, netuids)
        by_hex = {sk.to_hex(): (netuid, name) for sk, netuid, name in keys}
        pairs = await self.substrate.query_multi([sk for sk, _, _ in keys], block_hash=block_hash)

        raw = {
            "block": block,
            "block_hash": block_hash,
            "spec_version": version,
            "globals": {},
            "subnets": {str(n): {} for n in netuids},
        }
        for sk, value in pairs:
            netuid, name = by_hex[sk.to_hex()]
            value = _plain(getattr(value, "value", value))
            if netuid is None:
                raw["globals"][name] = value
            else:
                raw["subnets"][str(netuid)][name] = value
        return raw


def save_snapshot(raw: dict, path: Path) -> None:
    path.write_text(json.dumps(raw, indent=0, sort_keys=True))


def load_snapshot(path: Path) -> dict:
    return json.loads(path.read_text())
