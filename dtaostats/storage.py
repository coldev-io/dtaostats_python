"""Which chain storage we read, how it is keyed/decoded, and how it is fetched.

All reads for one run are made at a single block hash. Per-subnet maps are
read with keys we construct (``netuid`` is the only key part), so the whole
per-subnet state comes back in a handful of ``state_queryStorageAt`` calls
regardless of the number of subnets. The few maps keyed by account are
enumerated with ``state_getKeysPaged`` (1000 keys per page); a daemon caches
those listings (StateCache) so that a block costs one bulk query.

Types and defaults mirror subtensor v498 (``pallets/subtensor/src/lib.rs``,
``pallets/swap/src/pallet/mod.rs``, ``pallets/alpha-assets/src/lib.rs``) and
are checked against the runtime metadata of specs 497 and 498, identical for
these items, in ``tests/test_storage_schema.py``.
"""
from __future__ import annotations

import gzip
import json
import logging
from dataclasses import dataclass, field

from . import scale as S

log = logging.getLogger(__name__)

RAO = 1e9
QUERY_CHUNK = 12000  # keys per state_queryStorageAt call (a per-block read fits in one)
KEYS_PAGE = 1000     # keys per state_getKeysPaged call (the node's maximum)

# InitialSubnetOwnerCut 11_796/65_535 -> default emission vector [0, 0, owner, validator, miner]
_U64MAX = 2**64 - 1
_OWNER0 = 11_796 * _U64MAX // 65_535
_VAL0 = (_U64MAX - _OWNER0) // 2
DEFAULT_EMISSION_WEIGHTS = [0, 0, _OWNER0, _VAL0, _U64MAX - _OWNER0 - _VAL0]


@dataclass(frozen=True)
class Item:
    pallet: str
    name: str
    decoder: object
    default: object = None
    hashers: tuple = ()  # empty: plain value

    @property
    def prefix(self) -> bytes:
        return S.storage_prefix(self.pallet, self.name)

    def key(self, *parts: bytes) -> bytes:
        return self.prefix + b"".join(S.hash_key(h, p) for h, p in zip(self.hashers, parts))


SM, SWAP, AA, TS = "SubtensorModule", "Swap", "AlphaAssets", "Timestamp"
ID, TX, B2 = "Identity", "Twox64Concat", "Blake2_128Concat"

# ---- plain values ---------------------------------------------------------
GLOBALS = {i.name: i for i in [
    Item(TS, "Now", S.u64, 0),
    Item(SM, "TotalIssuance", S.u64, 0),
    Item(SM, "TotalStake", S.u64, 0),
    Item(SM, "TaoWeight", S.u64, 971_718_665_099_567_868),
    Item(SM, "CKBurn", S.u64, 0),
    Item(SM, "SubnetMovingAlpha", S.i96f32, 0.000003),
    Item(SM, "EmissionGateBar", S.u64f64, 0.0),
    Item(SM, "EmissionGateExponent", S.u64f64, 3.0),
    Item(SM, "EmissionBarRank", S.u16, 32),
    Item(SM, "EmissionBarQuantile", S.u64f64, 0.61),
    Item(SM, "NetworkImmunityPeriod", S.u64, 1_296_000),
    Item(SM, "TaoInRefundDeploymentBlock", S.u64, 0),
    Item(SM, "NetworkRegistrationStartBlock", S.u64, 0),
    Item(SM, "GammaEnabled", S.boolean, False),
    # subnet set and runtime: a change invalidates the daemon's cache
    Item(SM, "TotalNetworks", S.u16, 0),
    Item("System", "LastRuntimeUpgrade", S.last_runtime_upgrade, None),
]}

# ---- maps keyed by netuid only --------------------------------------------
_BALANCER = S.u64  # Balancer { quote: Perquintill } -> u64 parts of 1e18
SUBNET_MAPS = {i.name: i for i in [
    Item(SM, "NetworksAdded", S.boolean, False, (ID,)),
    Item(SM, "SubnetMechanism", S.u16, 0, (ID,)),
    Item(SM, "NetworkRegisteredAt", S.u64, 0, (ID,)),
    Item(SM, "FirstEmissionBlockNumber", S.u64, None, (ID,)),
    Item(SM, "SubtokenEnabled", S.boolean, False, (ID,)),
    Item(SM, "NetworkRegistrationAllowed", S.boolean, True, (ID,)),
    Item(SM, "SubnetEmissionEnabled", S.boolean, True, (ID,)),
    Item(SM, "Tempo", S.u16, 360, (ID,)),
    Item(SM, "SubnetTAO", S.u64, 0, (ID,)),
    Item(SM, "SubnetAlphaIn", S.u64, 0, (ID,)),
    Item(SM, "SubnetAlphaOut", S.u64, 0, (ID,)),
    Item(SM, "SubnetProtocolAlpha", S.u64, 0, (ID,)),
    Item(SM, "TotalAlphaStaked", S.u64, 0, (ID,)),
    Item(SM, "SubnetMovingPrice", S.i96f32, 0.0, (ID,)),
    Item(SM, "SubnetFastMovingPrice", S.u64f64, None, (ID,)),
    Item(SM, "SubnetGammaPrice", S.u64f64, 0.0, (ID,)),
    Item(SM, "EMAPriceHalvingBlocks", S.u64, 201_600, (ID,)),
    Item(SM, "MinerBurned", S.u96f32, 0.0, (ID,)),
    Item(SM, "RootProp", S.u96f32, 0.0, (ID,)),
    Item(SM, "SubnetEmissionWeights", S.vec(S.u64), DEFAULT_EMISSION_WEIGHTS, (ID,)),
    Item(SM, "SubnetGammaEmission", S.vec(S.tup(S.u16, S.u64)), [], (ID,)),
    Item(SM, "SubnetGammaEnabled", S.boolean, False, (ID,)),
    Item(SM, "SubnetTaoInEmission", S.u64, 0, (ID,)),
    Item(SM, "SubnetAlphaInEmission", S.u64, 0, (ID,)),
    Item(SM, "SubnetAlphaOutEmission", S.u64, 0, (ID,)),
    Item(SM, "SubnetExcessTao", S.u64, 0, (ID,)),
    Item(SM, "SubnetRootSellTao", S.u64, 0, (ID,)),
    Item(SM, "PendingServerEmission", S.u64, 0, (ID,)),
    Item(SM, "PendingValidatorEmission", S.u64, 0, (ID,)),
    Item(SM, "PendingRootAlphaDivs", S.u64, 0, (ID,)),
    Item(SM, "PendingOwnerCut", S.u64, 0, (ID,)),
    Item(SM, "PendingGammaEmission", S.u64, 0, (ID,)),
    Item(SM, "SubnetOwnerCutAccrued", S.u64, 0, (ID,)),
    Item(SM, "SubnetLocked", S.u64, 0, (ID,)),
    Item(SM, "LastEpochBlock", S.u64, 0, (ID,)),
    Item(SM, "SubnetOwner", S.account, bytes(32), (ID,)),
    Item(SM, "SubnetOwnerHotkey", S.account, bytes(32), (ID,)),
    # keyed by NetUidStorageIndex; = netuid for the main mechanism
    Item(SM, "Incentive", S.vec(S.u16), [], (ID,)),
    Item(SWAP, "SwapBalancer", _BALANCER, 500_000_000_000_000_000, (TX,)),
    Item(SWAP, "FeeRate", S.u16, 33, (TX,)),
    Item(SWAP, "BalancerTaoReservoir", S.u64, 0, (TX,)),
    Item(SWAP, "BalancerAlphaReservoir", S.u64, 0, (TX,)),
    Item(AA, "AlphaBurned", S.u64, 0, (TX,)),
    Item(AA, "AlphaRecycled", S.u64, 0, (TX,)),
    Item(AA, "TotalAlphaIssuance", S.u64, 0, (TX,)),
]}

# ---- double maps enumerated by prefix -------------------------------------
DOUBLE_MAPS = {i.name: i for i in [
    # (hotkey, netuid) -> root-dividend alpha queued for a validator's beta basket
    Item(SM, "PendingBasketDeposits", S.u64, 0, (B2, ID)),
    # (netuid, target) -> gamma-share alpha allotted but not yet converted
    Item(SM, "UnconvertedGammaEmission", S.u64, 0, (ID, ID)),
    # (netuid, hotkey) -> nominator alpha dividends paid at the last epoch
    Item(SM, "AlphaDividendsPerSubnet", S.u64, 0, (ID, B2)),
    # (netuid, hotkey) -> root dividend queued for the basket at the last epoch (after take)
    Item(SM, "RootAlphaDividendsPerSubnet", S.u64, 0, (ID, B2)),
]}
TOTAL_HOTKEY_ALPHA = Item(SM, "TotalHotkeyAlpha", S.u64, 0, (B2, ID))
# miners: who receives each miner's incentive (miner_incentive_shares)
KEYS = Item(SM, "Keys", S.account, bytes(32), (ID, ID))
OWNER = Item(SM, "Owner", S.account, bytes(32), (B2,))
AUTO_STAKE_DESTINATION = Item(SM, "AutoStakeDestination", S.account, None, (B2, ID))
# beta baskets: the escrow account's stake on each validator hotkey, per subnet
ALPHA_V2 = Item(SM, "AlphaV2", S.safe_float, 0.0, (B2, B2, ID))
TOTAL_HOTKEY_SHARES_V2 = Item(SM, "TotalHotkeySharesV2", S.safe_float, 0.0, (B2, ID))
# PalletId(*b"subtensr").into_sub_account_truncating(b"beta/esc") (claim_root.rs)
BASKET_ESCROW = (b"modl" + b"subtensr" + b"beta/esc").ljust(32, b"\0")
DELEGATES = Item(SM, "Delegates", S.u16, 11_796, (B2,))   # hotkey take, u16::MAX parts

def _split_dmap_key(item: Item, key: bytes) -> tuple:
    """Recover the raw key parts of a double-map key (both hashers are 'concat' style)."""
    rest = key[32:]
    parts = []
    lens = (2, 32) if item.hashers == (ID, B2) else (32, 2) if item.hashers == (B2, ID) else (2, 2)
    for hasher, n in zip(item.hashers, lens):
        rest = rest[S.HASH_PREFIX_LEN[hasher]:]
        parts.append(rest[:n])
        rest = rest[n:]
    out = []
    for p in parts:
        out.append(int.from_bytes(p, "little") if len(p) == 2 else p)
    return tuple(out)


# ---------------------------------------------------------------------------
# Raw storage sources: live node, or a saved snapshot (offline tests / replays)
# ---------------------------------------------------------------------------

class LiveSource:
    def __init__(self, rpc, block_hash: str):
        self.rpc, self.block_hash = rpc, block_hash
        self.raw: dict[str, str | None] = {}

    async def query(self, keys: list[bytes]) -> dict[bytes, bytes | None]:
        import asyncio
        hexkeys = ["0x" + k.hex() for k in keys]
        chunks = [hexkeys[i:i + QUERY_CHUNK] for i in range(0, len(hexkeys), QUERY_CHUNK)]
        results = await asyncio.gather(*(
            self.rpc.call("state_queryStorageAt", [c, self.block_hash]) for c in chunks))
        out: dict[bytes, bytes | None] = {k: None for k in keys}
        for res in results:
            for change_set in res:
                for k, v in change_set["changes"]:
                    self.raw[k] = v
                    out[bytes.fromhex(k[2:])] = bytes.fromhex(v[2:]) if v else None
        for k in hexkeys:
            self.raw.setdefault(k, None)
        return out

    async def keys(self, prefix: bytes) -> list[bytes]:
        out, start = [], None
        p = "0x" + prefix.hex()
        while True:
            page = await self.rpc.call("state_getKeysPaged",
                                       [p, KEYS_PAGE, start or p, self.block_hash])
            out.extend(bytes.fromhex(k[2:]) for k in page)
            if len(page) < KEYS_PAGE:
                return out
            start = page[-1]


class SnapshotSource:
    """Replays a snapshot written by ``save_snapshot`` without any network access."""

    def __init__(self, raw: dict[str, str | None]):
        self.raw = raw

    async def query(self, keys):
        out = {}
        for k in keys:
            v = self.raw.get("0x" + k.hex())
            out[k] = bytes.fromhex(v[2:]) if v else None
        return out

    async def keys(self, prefix: bytes):
        p = "0x" + prefix.hex()
        return sorted(bytes.fromhex(k[2:]) for k, v in self.raw.items()
                      if k.startswith(p) and v is not None)


def save_snapshot(path: str, meta: dict, raw: dict):
    with gzip.open(path, "wt") as f:
        json.dump({"meta": meta, "storage": raw}, f, separators=(",", ":"), sort_keys=True)


def load_snapshot(path: str) -> tuple[dict, dict]:
    with gzip.open(path, "rt") as f:
        d = json.load(f)
    return d["meta"], d["storage"]


# ---------------------------------------------------------------------------
# Decoded chain state
# ---------------------------------------------------------------------------

@dataclass
class ChainState:
    block: int
    block_hash: str
    spec_version: int
    timestamp: float
    globals: dict = field(default_factory=dict)
    subnets: dict = field(default_factory=dict)          # netuid -> {item: value}
    pending_basket: dict = field(default_factory=dict)    # netuid -> alpha (rao) queued for baskets
    unconverted_gamma: dict = field(default_factory=dict)  # netuid -> alpha (rao)
    dividend_stake: dict = field(default_factory=dict)   # netuid -> alpha staked on dividend earners
    nominator_divs: dict = field(default_factory=dict)   # netuid -> nominator dividends, last epoch
    gross_divs: dict = field(default_factory=dict)       # netuid -> the same before validator take
    earners: dict = field(default_factory=dict)          # netuid -> hotkeys with dividends, last epoch
    root_divs: dict = field(default_factory=dict)        # netuid -> root dividends queued, last epoch
    root_gross: dict = field(default_factory=dict)       # netuid -> the same before validator take
    basket_hotkeys: int = 0                              # hotkeys with queued basket credits
    basket_queue: dict = field(default_factory=dict)     # (hotkey, netuid) -> queued alpha (rao)
    root_credits: dict = field(default_factory=dict)     # (hotkey, netuid) -> last root credit (rao)
    basket_holdings: dict = field(default_factory=dict)  # (hotkey, netuid) -> escrow stake (rao)
    miner_own: dict = field(default_factory=dict)        # netuid -> incentive share staked on miners' own hotkeys


def _decode(item: Item, raw: bytes | None):
    if raw is None:
        return item.default
    return S.decode(item.decoder, raw)


# Per-subnet items that only change on registration or owner/admin calls: read again
# when the cache is older than StateCache.ttl blocks.
SLOW_SUBNET_ITEMS = ("SubnetMechanism", "NetworkRegisteredAt", "FirstEmissionBlockNumber",
                     "NetworkRegistrationAllowed", "Tempo", "EMAPriceHalvingBlocks",
                     "SubnetOwner", "SubnetOwnerHotkey", "FeeRate")
EPOCH_MAPS = ("AlphaDividendsPerSubnet", "RootAlphaDividendsPerSubnet")


@dataclass
class StateCache:
    """What a daemon keeps between refreshes so that each refresh re-reads only what
    changes per block. Dividend rows, and the stake and take of their earners, are
    re-read for a subnet when its LastEpochBlock moves (they are written at the epoch).
    Subnet registration data, takes, baskets and miners' stake destinations are
    re-read after ``ttl`` blocks."""
    ttl: int = 300                                   # blocks (1 hour)
    epochs: dict = field(default_factory=dict)       # netuid -> (LastEpochBlock, rows dict)
    slow: dict = field(default_factory=dict)         # name -> (block read, value)
    signature: tuple | None = None                   # (TotalNetworks, runtime spec) when filled
    spec: int | None = None                          # state_getRuntimeVersion, until it changes

    def get(self, name: str, block: int):
        hit = self.slow.get(name)
        return hit[1] if hit and block - hit[0] < self.ttl else None

    def put(self, name: str, block: int, value):
        self.slow[name] = (block, value)
        return value

    def keep(self, name: str, value):
        """Update a cached value without renewing it (it still expires ``ttl`` blocks
        after it was read in full)."""
        if name in self.slow:
            self.slow[name] = (self.slow[name][0], value)

    def clear(self):
        self.epochs.clear()
        self.slow.clear()
        self.signature = None
        self.spec = None


async def fetch_state(source, block: int, block_hash: str, spec_version: int,
                      cache: StateCache | None = None) -> ChainState:
    """Read everything the metrics need at one block, in as few calls as possible.
    With a ``cache`` (daemon), slow-changing storage is reused (see StateCache)."""
    import asyncio
    cache = cache or StateCache(ttl=0)
    pbd, uge = DOUBLE_MAPS["PendingBasketDeposits"], DOUBLE_MAPS["UnconvertedGammaEmission"]

    # -- round 1: one bulk query (globals, per-subnet maps, the known basket queue), plus
    #    the small gamma map; the subnet list and queue keys are listed only when not cached
    netuids = cache.get("netuids", block)
    if netuids is None:
        added = await source.keys(SUBNET_MAPS["NetworksAdded"].prefix)
        netuids = cache.put("netuids", block, sorted(int.from_bytes(k[32:34], "little")
                                                     for k in added))
    static = cache.get("subnet_static", block) or {}
    queue_keys = cache.get("basket_keys", block)
    keys: list[tuple[str, int | None, bytes]] = []
    for name, it in GLOBALS.items():
        keys.append((name, None, it.key()))
    for netuid in netuids:
        nb = netuid.to_bytes(2, "little")
        for name, it in SUBNET_MAPS.items():
            if netuid not in static or name not in SLOW_SUBNET_ITEMS:
                keys.append((name, netuid, it.key(nb)))
    listings = [source.keys(uge.prefix)] + ([source.keys(pbd.prefix)] if queue_keys is None else [])
    bulk, gamma_keys, *listed = await asyncio.gather(
        source.query([k for _, _, k in keys] + sorted(queue_keys or ())), *listings)

    st = ChainState(block=block, block_hash=block_hash, spec_version=spec_version, timestamp=0.0)
    for name, netuid, k in keys:
        item = GLOBALS.get(name) if netuid is None else SUBNET_MAPS[name]
        val = _decode(item, bulk[k])
        if netuid is None:
            st.globals[name] = val
        else:
            st.subnets.setdefault(netuid, {})[name] = val
    signature = (st.globals["TotalNetworks"], st.globals["LastRuntimeUpgrade"])
    if cache.signature is not None and signature != cache.signature:
        log.info("subnet set or runtime changed (%s -> %s): reading everything again",
                 cache.signature, signature)
        cache.clear()
        return await fetch_state(source, block, block_hash, spec_version, cache)
    cache.signature = signature
    st.spec_version = st.globals["LastRuntimeUpgrade"] or spec_version
    for n, sub in st.subnets.items():
        if n in static:
            sub.update(static[n])
        else:
            static[n] = {name: sub[name] for name in SLOW_SUBNET_ITEMS}
    if cache.get("subnet_static", block) is None:
        cache.put("subnet_static", block, static)
    st.subnets = {n: v for n, v in st.subnets.items() if v["NetworksAdded"]}
    st.timestamp = st.globals["Now"] / 1000.0

    # -- round 2: dividend rows of the subnets whose epoch ran since the cached copy
    epoch_of = {n: sub["LastEpochBlock"] for n, sub in st.subnets.items()}
    stale = [n for n in epoch_of if cache.epochs.get(n, (None,))[0] != epoch_of[n]]
    if len(stale) > len(epoch_of) // 4:
        epoch_keys = await asyncio.gather(*(source.keys(DOUBLE_MAPS[m].prefix) for m in EPOCH_MAPS))
    else:
        per = await asyncio.gather(*(source.keys(DOUBLE_MAPS[m].prefix + n.to_bytes(2, "little"))
                                     for m in EPOCH_MAPS for n in stale))
        epoch_keys = [[k for ks in per[i * len(stale):(i + 1) * len(stale)] for k in ks]
                      for i in range(len(EPOCH_MAPS))]
    rows = {m: [_split_dmap_key(DOUBLE_MAPS[m], k) + (k,) for k in ks]
            for m, ks in zip(EPOCH_MAPS, epoch_keys)}
    stale_set = set(stale)

    # -- round 3: one query for everything that depends on rounds 1-2: the values of
    #    those rows, the stake of the alpha earners, takes not cached yet, the queue rows
    #    an epoch just created (one per root validator credited) and the gamma rows
    known = set(queue_keys) if queue_keys is not None else set(listed[0])
    new_queue = {pbd.key(hk, n.to_bytes(2, "little")) for n, hk, _ in
                 rows["RootAlphaDividendsPerSubnet"] if n in stale_set} - known
    stake_keys = {(n, hk): TOTAL_HOTKEY_ALPHA.key(hk, n.to_bytes(2, "little"))
                  for n, hk, _ in rows["AlphaDividendsPerSubnet"] if n in stale_set}
    takes = cache.get("takes", block) or cache.put("takes", block, {})
    hotkeys = {hk for m in EPOCH_MAPS for n, hk, _ in rows[m]}
    hotkeys |= {hk for n, (_, r) in cache.epochs.items() if n not in stale_set
                for part in ("divs", "root") for hk in r[part]}
    missing = sorted(hotkeys - set(takes))
    take_keys = [DELEGATES.key(hk) for hk in missing]
    queue_query = sorted(new_queue | (known if queue_keys is None else set()))
    values = await source.query([k for m in EPOCH_MAPS for *_, k in rows[m]]
                                + list(stake_keys.values()) + take_keys + queue_query
                                + gamma_keys)
    takes.update({hk: _decode(DELEGATES, values[k]) / 65535 for hk, k in zip(missing, take_keys)})

    fresh = {n: {"divs": {}, "root": {}, "stake": {}} for n in stale}
    for m in EPOCH_MAPS:
        for n, hk, k in rows[m]:
            v = _decode(DOUBLE_MAPS[m], values[k])
            if n in fresh and v > 0:
                fresh[n]["divs" if m == "AlphaDividendsPerSubnet" else "root"][hk] = v
    for (n, hk), k in stake_keys.items():
        if hk in fresh[n]["divs"]:
            fresh[n]["stake"][hk] = _decode(TOTAL_HOTKEY_ALPHA, values[k])
    for n, r in fresh.items():
        cache.epochs[n] = (epoch_of[n], r)
    for n in list(cache.epochs):
        if n not in epoch_of:
            del cache.epochs[n]
    epochs = {n: cache.epochs[n][1] for n in epoch_of}

    queue_values = {**{k: bulk.get(k) for k in known}, **{k: values[k] for k in queue_query}}
    basket_hotkeys, present = set(), set()
    for k, raw in queue_values.items():
        if raw is None:              # flushed since it was listed
            continue
        present.add(k)
        a, b = _split_dmap_key(pbd, k)
        v = _decode(pbd, raw)
        st.pending_basket[b] = st.pending_basket.get(b, 0) + v
        st.basket_queue[(a, b)] = v
        basket_hotkeys.add(a)
    st.basket_hotkeys = len(basket_hotkeys)
    if queue_keys is None:
        cache.put("basket_keys", block, present)
    else:
        cache.keep("basket_keys", present)
    for k in gamma_keys:
        a, _ = _split_dmap_key(uge, k)
        st.unconverted_gamma[a] = st.unconverted_gamma.get(a, 0) + _decode(uge, values[k])

    dividend_pairs = [(n, hk, v) for n in epochs for hk, v in epochs[n]["divs"].items()]
    root_pairs = [(n, hk, v) for n in epochs for hk, v in epochs[n]["root"].items()]
    # Take of every hotkey that earned dividends: withheld from nominator dividends and
    # root dividends and staked to the validator (distribute_dividends_and_incentives).
    for n, hk, divs in dividend_pairs:
        st.dividend_stake[n] = st.dividend_stake.get(n, 0) + epochs[n]["stake"][hk]
        st.nominator_divs[n] = st.nominator_divs.get(n, 0) + divs
        st.earners.setdefault(n, set()).add(hk)
        st.gross_divs[n] = st.gross_divs.get(n, 0) + divs / max(1.0 - takes[hk], 1e-9)
    for n, hk, divs in root_pairs:
        st.root_credits[(hk, n)] = divs
        st.root_divs[n] = st.root_divs.get(n, 0) + divs
        st.root_gross[n] = st.root_gross.get(n, 0) + divs / max(1.0 - takes[hk], 1e-9)

    async def cached(name, read):
        value = cache.get(name, block)
        return value if value is not None else cache.put(name, block, await read())

    owners = sorted(basket_hotkeys | {hk for _, hk, _ in root_pairs})
    st.basket_holdings, st.miner_own = await asyncio.gather(
        cached("baskets", lambda: _read_baskets(source, owners)),
        cached("miner_own", lambda: _read_miners(source, st)))
    log.debug("state: %d subnets, %d basket credits (%d hotkeys), %d dividend earners, "
              "%d root dividend earners", len(st.subnets), len(st.basket_queue),
              st.basket_hotkeys, len(dividend_pairs), len(root_pairs))
    return st


async def _read_baskets(source, hotkeys: list) -> dict:
    """Each validator's beta basket: the escrow account's stake on the hotkey per subnet
    (root slot included), value = shares / TotalHotkeySharesV2 * TotalHotkeyAlpha."""
    import asyncio
    esc = S.hash_key(B2, BASKET_ESCROW)
    prefixes = [ALPHA_V2.prefix + S.hash_key(B2, hk) + esc for hk in hotkeys]
    found = await asyncio.gather(*(source.keys(p) for p in prefixes))
    pairs = [(hk, int.from_bytes(k[-2:], "little"), k) for hk, ks in zip(hotkeys, found) for k in ks]
    holdings = {}
    if not pairs:
        return holdings
    ths = [TOTAL_HOTKEY_SHARES_V2.key(hk, n.to_bytes(2, "little")) for hk, n, _ in pairs]
    tha = [TOTAL_HOTKEY_ALPHA.key(hk, n.to_bytes(2, "little")) for hk, n, _ in pairs]
    vals = await source.query([k for _, _, k in pairs] + ths + tha)
    for (hk, n, k), ks, ka in zip(pairs, ths, tha):
        shares, total = _decode(ALPHA_V2, vals[k]), _decode(TOTAL_HOTKEY_SHARES_V2, vals[ks])
        if shares > 0 and total > 0:
            holdings[(hk, n)] = shares / total * _decode(TOTAL_HOTKEY_ALPHA, vals[ka])
    return holdings


async def _read_miners(source, st: ChainState) -> dict:
    """Per subnet, the share of miner incentive that is staked on the earning miner's own
    hotkey. Incentive of the owner's hotkey is withheld (MinerBurned); a miner whose coldkey
    set an AutoStakeDestination, or who also validates, adds it to another position."""
    miners = [(n, uid, v) for n, sub in st.subnets.items() if n
              for uid, v in enumerate(sub["Incentive"]) if v]
    keys = [KEYS.key(n.to_bytes(2, "little"), uid.to_bytes(2, "little")) for n, uid, _ in miners]
    hk_raw = await source.query(keys)
    hotkeys = [_decode(KEYS, hk_raw[k]) for k in keys]
    owner_keys = [OWNER.key(hk) for hk in hotkeys]
    owners = await source.query(owner_keys)
    dest_keys = [AUTO_STAKE_DESTINATION.key(_decode(OWNER, owners[ok]), n.to_bytes(2, "little"))
                 for (n, _, _), ok in zip(miners, owner_keys)]
    dests = await source.query(dest_keys)
    own, total = {}, {}
    for (n, _, v), hk, dk in zip(miners, hotkeys, dest_keys):
        if hk == st.subnets[n]["SubnetOwnerHotkey"]:
            continue
        total[n] = total.get(n, 0) + v
        dest = _decode(AUTO_STAKE_DESTINATION, dests[dk])
        if (dest is None or dest == hk) and hk not in st.earners.get(n, ()):
            own[n] = own.get(n, 0) + v
    return {n: own.get(n, 0) / t for n, t in total.items() if t}
