"""Read one consistent snapshot of the chain state the stats need.

A run costs a handful of RPC calls, all pinned to one block hash:
  1. the block hash (finalised head, or the hash of a given block number),
  2. every value in a single `state_queryStorageAt` batch (about 3,000 keys).

The list of netuids (`NetworksAdded`, a paged key listing plus a read) is kept between runs.
The batch also reads `TotalNetworks` and each kept netuid's `NetworksAdded` flag. Registering
and dissolving a subnet both change `TotalNetworks` with the flag (subtensor v497 and
v498, subnets/subnet.rs init_new_network and subnets/dissolution.rs), so if the count is what it was
when the list was taken and every kept netuid is still added, the list is unchanged. Otherwise,
or when the runtime changes, the list is taken again and the batch re-read at the same hash.

The price-drop simulation also needs the root dividend queue and what feeds it (subtensor
v498, coinbase/run_coinbase.rs 940-975 and staking/basket_flush.rs). These are maps keyed by
hotkey, read as raw keys and values in the same pinned block:
  - `RootAlphaDividendsPerSubnet`: each root validator's slice of root's dividend at the last epoch;
  - `PendingBasketDeposits` and `PendingBasketFlushCursor`: the queue and the drain's place in it;
  - for each hotkey in either: `Delegates` (its take), `Uids` on root, and whether it has
    `DeferredBasketRates`;
  - each queued hotkey's basket holdings, from the runtime's `get_validator_basket`;
  - `UnconvertedGammaEmission`: gamma α waiting to be converted.

The snapshot is kept as raw chain integers (fixed-point numbers as their `bits`), so it can be
saved as a test fixture and decoded offline exactly as it is decoded live.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path

import xxhash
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
    ("SubtensorModule", "SubnetMovingAlpha"),
    ("SubtensorModule", "MaxEpochsPerBlock"),
    ("SubtensorModule", "GammaEnabled"),
    ("SubtensorModule", "TaoUsdPrice"),
    ("SubtensorModule", "TaoUsdPriceOracle"),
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
    # The epoch schedule and what an epoch pays out (coinbase/run_coinbase.rs drain_pending).
    ("SubtensorModule", "Tempo"),
    ("SubtensorModule", "LastEpochBlock"),
    ("SubtensorModule", "PendingEpochAt"),
    ("SubtensorModule", "BlocksSinceLastStep"),
    ("SubtensorModule", "SubnetEpochConsensus"),
    ("SubtensorModule", "PendingServerEmission"),
    ("SubtensorModule", "PendingRootAlphaDivs"),
    ("SubtensorModule", "PendingGammaEmission"),
    ("SubtensorModule", "RecycleOrBurn"),
    # The two moving prices (staking/stake_utils.rs) and gamma's price inputs (subnets/gamma.rs).
    ("SubtensorModule", "EMAPriceHalvingBlocks"),
    ("SubtensorModule", "SubnetFastMovingPrice"),
    ("SubtensorModule", "SubnetGammaPrice"),
    ("SubtensorModule", "SubnetGammaEnabled"),
    ("Swap", "FeeRate"),
]
# Read for root only.
ROOT_ITEMS = [("SubtensorModule", "RootClaimableThreshold")]

ROOT_DIVS = ("SubtensorModule", "RootAlphaDividendsPerSubnet")   # (netuid, hotkey) -> α
QUEUE = ("SubtensorModule", "PendingBasketDeposits")             # (hotkey, netuid) -> α
CURSOR = ("SubtensorModule", "PendingBasketFlushCursor")
DEFERRED = ("SubtensorModule", "DeferredBasketRates")            # (hotkey, netuid) -> ...
DELEGATES = ("SubtensorModule", "Delegates")                     # hotkey -> take (u16 parts)
UIDS = ("SubtensorModule", "Uids")                               # (netuid, hotkey) -> uid
UNCONVERTED = ("SubtensorModule", "UnconvertedGammaEmission")     # (netuid, target) -> α
HOTKEY_ALPHA = ("SubtensorModule", "TotalHotkeyAlpha")           # (hotkey, netuid) -> α (root: τ)
BASKET_SHARES = ("SubtensorModule", "BasketShares")               # hotkey -> shares
PAGE = 1000


def twox128(text: str) -> bytes:
    data = text.encode()
    return xxhash.xxh64(data, seed=0).digest()[::-1] + xxhash.xxh64(data, seed=1).digest()[::-1]


def prefix(item: tuple[str, str]) -> bytes:
    return twox128(item[0]) + twox128(item[1])


def blake2_128_concat(data: bytes) -> bytes:
    return hashlib.blake2b(data, digest_size=16).digest() + data


def u64_le(raw: str | None) -> int:
    return int.from_bytes(bytes.fromhex(raw[2:])[:8], "little") if raw else 0


def basket_holdings(raw: str) -> list[list[int]]:
    """SCALE Vec<(u16 netuid, u64 α, u64 τ)>: get_validator_basket's answer, as [netuid, α]."""
    data = bytes.fromhex(raw[2:])
    mode = data[0] & 3  # compact length
    if mode == 0:
        count, i = data[0] >> 2, 1
    elif mode == 1:
        count, i = int.from_bytes(data[:2], "little") >> 2, 2
    else:
        count, i = int.from_bytes(data[:4], "little") >> 2, 4
    out = []
    for _ in range(count):
        netuid = int.from_bytes(data[i:i + 2], "little")
        alpha = int.from_bytes(data[i + 2:i + 10], "little")
        out.append([netuid, alpha])
        i += 18
    return out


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
        for pallet, name in ROOT_ITEMS:
            sk = await self.substrate.create_storage_key(pallet, name, [0], block_hash=block_hash)
            keys.append((sk, None, name))
        self._key_cache = (cache_id, keys)
        return keys

    async def snapshot(self, block: int | None = None, block_hash: str | None = None, roots: bool = True) -> dict:
        """Raw state at `block` (default: finalised head) as plain JSON-able integers. `roots`:
        also read the root dividend queue (many calls; only a price-drop run needs it)."""
        if block is None or block_hash is None:
            block, block_hash = await self.block_hash(block)
        version = (await self.substrate.init_runtime(block_hash=block_hash)).runtime_version
        raw = None
        if self._listed and self._listed[0] == version:
            raw = await self._read(block, block_hash, version, self._listed[1])
            total = raw["globals"]["TotalNetworks"]
            if total != self._listed[2] or not all(s.get("NetworksAdded") for s in raw["subnets"].values()):
                raw = None
        if raw is None:
            netuids = await self._netuids(block_hash)
            raw = await self._read(block, block_hash, version, netuids)
            self._listed = (version, netuids, raw["globals"]["TotalNetworks"])
        if roots:
            raw["roots"] = await self._root_dividends(block_hash)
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

    async def _rpc(self, method: str, params: list):
        return (await self.substrate.rpc_request(method, params))["result"]

    async def _keys_paged(self, start: bytes, block_hash: str) -> list[str]:
        keys, last = [], None
        while True:
            page = await self._rpc("state_getKeysPaged", ["0x" + start.hex(), PAGE, last, block_hash])
            keys += page
            if len(page) < PAGE:
                return keys
            last = page[-1]

    async def _values(self, keys: list[str], block_hash: str) -> dict[str, str | None]:
        out: dict[str, str | None] = {}
        for i in range(0, len(keys), PAGE):
            chunk = keys[i:i + PAGE]
            result = await self._rpc("state_queryStorageAt", [chunk, block_hash])
            for change_set in result:
                out.update(dict(change_set["changes"]))
        return out

    async def _map(self, item: tuple[str, str], block_hash: str) -> dict[str, str | None]:
        """Every (raw key suffix after the item prefix, raw value) of a storage map."""
        start = prefix(item)
        keys = await self._keys_paged(start, block_hash)
        values = await self._values(keys, block_hash)
        cut = 2 + 2 * len(start)
        return {k[cut:]: values.get(k) for k in keys}

    async def _root_dividends(self, block_hash: str) -> dict:
        """The root dividend queue and what it depends on. Hotkeys are hex account ids."""
        divs = [[int.from_bytes(bytes.fromhex(k[:4]), "little"), k[4 + 32:], u64_le(v)]
                for k, v in (await self._map(ROOT_DIVS, block_hash)).items()]
        queue = [[k[32:96], int.from_bytes(bytes.fromhex(k[96:100]), "little"), u64_le(v)]
                 for k, v in (await self._map(QUEUE, block_hash)).items()]
        cut = 2 + 2 * len(prefix(DEFERRED))
        deferred = sorted([k[cut + 32:cut + 96], int.from_bytes(bytes.fromhex(k[cut + 96:cut + 100]), "little")]
                          for k in await self._keys_paged(prefix(DEFERRED), block_hash))
        unconverted = [[int.from_bytes(bytes.fromhex(k[:4]), "little"), int.from_bytes(bytes.fromhex(k[4:8]), "little"),
                        u64_le(v)] for k, v in (await self._map(UNCONVERTED, block_hash)).items()]
        hotkeys = sorted({d[1] for d in divs} | {q[0] for q in queue})
        delegate_keys = ["0x" + (prefix(DELEGATES) + blake2_128_concat(bytes.fromhex(h))).hex() for h in hotkeys]
        uid_keys = ["0x" + (prefix(UIDS) + (0).to_bytes(2, "little") + blake2_128_concat(bytes.fromhex(h))).hex()
                    for h in hotkeys]
        stake_keys = ["0x" + (prefix(HOTKEY_ALPHA) + blake2_128_concat(bytes.fromhex(h)) + (0).to_bytes(2, "little")).hex()
                      for h in hotkeys]
        share_keys = ["0x" + (prefix(BASKET_SHARES) + blake2_128_concat(bytes.fromhex(h))).hex() for h in hotkeys]
        values = await self._values(delegate_keys + uid_keys + stake_keys + share_keys + ["0x" + prefix(CURSOR).hex()],
                                    block_hash)
        root_stake = {h: u64_le(values.get(k)) for h, k in zip(hotkeys, stake_keys, strict=True)}
        shares = {h: u64_le(values.get(k)) for h, k in zip(hotkeys, share_keys, strict=True)}
        takes = {h: (int.from_bytes(bytes.fromhex(values[k][2:]), "little") if values.get(k) else None)
                 for h, k in zip(hotkeys, delegate_keys, strict=True)}
        on_root = [h for h, k in zip(hotkeys, uid_keys, strict=True) if values.get(k)]
        cursor = values.get("0x" + prefix(CURSOR).hex())
        answers = await asyncio.gather(*(
            self._rpc("state_call", ["BetaBasketRuntimeApi_get_validator_basket", "0x" + h, block_hash])
            for h in hotkeys))
        holdings = {h: basket_holdings(a) for h, a in zip(hotkeys, answers, strict=True)}
        return {
            "dividends": divs, "queue": queue, "cursor": cursor, "deferred": deferred, "takes": takes,
            "on_root": on_root, "holdings": holdings, "unconverted_gamma": unconverted,
            "root_stake": root_stake, "basket_shares": shares,
        }


def save_snapshot(raw: dict, path: Path) -> None:
    path.write_text(json.dumps(raw, indent=0, sort_keys=True))


def load_snapshot(path: Path) -> dict:
    return json.loads(path.read_text())
