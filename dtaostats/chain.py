"""What is read from the node, and the snapshot of one block.

Everything is read at one block hash: the netuid list (one `state_getKeysPaged`) and then
every value in one `state_queryStorageAt`. A snapshot is plain JSON-able data (raw chain
integers, fixed-point values as their bits), so a recorded snapshot is a test fixture.
"""
from __future__ import annotations

from .hashing import HASHERS, prefix
from .scale import decode, encode_u16

S = "SubtensorModule"
W = "Swap"
A = "AlphaAssets"

# Default values of ValueQuery items (absent key), from the v498 source
# (pallets/subtensor/src/lib.rs type_values and runtime/src/lib.rs constants).
U64_MAX = (1 << 64) - 1
_OWNER_DEFAULT = (11_796 * U64_MAX) // 65_535
_VALIDATOR_DEFAULT = (U64_MAX - _OWNER_DEFAULT) // 2
DEFAULT_EMISSION_WEIGHTS = [0, 0, _OWNER_DEFAULT, _VALIDATOR_DEFAULT,
                            U64_MAX - _OWNER_DEFAULT - _VALIDATOR_DEFAULT]

# (field, pallet, item, hasher, kind, default)
PER_SUBNET = [
    ("added", S, "NetworksAdded", "Identity", "bool", False),
    ("tao_in", S, "SubnetTAO", "Identity", "u64", 0),
    ("alpha_in", S, "SubnetAlphaIn", "Identity", "u64", 0),
    ("alpha_out", S, "SubnetAlphaOut", "Identity", "u64", 0),
    ("protocol_alpha", S, "SubnetProtocolAlpha", "Identity", "u64", 0),
    ("alpha_staked", S, "TotalAlphaStaked", "Identity", "u64", 0),
    ("moving_price", S, "SubnetMovingPrice", "Identity", "I96F32", 0),
    ("fast_price", S, "SubnetFastMovingPrice", "Identity", "U64F64", None),
    ("gamma_price", S, "SubnetGammaPrice", "Identity", "U64F64", 0),
    ("mechanism", S, "SubnetMechanism", "Identity", "u16", 0),
    ("first_emission", S, "FirstEmissionBlockNumber", "Identity", "u64", None),
    ("subtoken", S, "SubtokenEnabled", "Identity", "bool", False),
    ("reg_allowed", S, "NetworkRegistrationAllowed", "Identity", "bool", True),
    ("emission_enabled", S, "SubnetEmissionEnabled", "Identity", "bool", True),
    ("miner_burned", S, "MinerBurned", "Identity", "U96F32", 0),
    ("emission_weights", S, "SubnetEmissionWeights", "Identity", "Vec<u64>", DEFAULT_EMISSION_WEIGHTS),
    ("gamma_shares", S, "SubnetGammaEmission", "Identity", "Vec<(u16,u64)>", []),
    ("gamma_enabled", S, "SubnetGammaEnabled", "Identity", "bool", False),
    ("root_prop", S, "RootProp", "Identity", "U96F32", 0),
    ("tempo", S, "Tempo", "Identity", "u16", 360),
    ("last_epoch", S, "LastEpochBlock", "Identity", "u64", 0),
    ("pending_epoch_at", S, "PendingEpochAt", "Identity", "u64", 0),
    ("blocks_since_step", S, "BlocksSinceLastStep", "Identity", "u64", 0),
    ("ema_halving", S, "EMAPriceHalvingBlocks", "Identity", "u64", 201_600),
    ("registered_at", S, "NetworkRegisteredAt", "Identity", "u64", 0),
    ("pending_server", S, "PendingServerEmission", "Identity", "u64", 0),
    ("pending_validator", S, "PendingValidatorEmission", "Identity", "u64", 0),
    ("pending_root", S, "PendingRootAlphaDivs", "Identity", "u64", 0),
    ("pending_owner", S, "PendingOwnerCut", "Identity", "u64", 0),
    ("pending_gamma", S, "PendingGammaEmission", "Identity", "u64", 0),
    ("tao_in_emission", S, "SubnetTaoInEmission", "Identity", "u64", 0),
    ("alpha_in_emission", S, "SubnetAlphaInEmission", "Identity", "u64", 0),
    ("alpha_out_emission", S, "SubnetAlphaOutEmission", "Identity", "u64", 0),
    ("excess_tao", S, "SubnetExcessTao", "Identity", "u64", 0),
    ("recycle_or_burn", S, "RecycleOrBurn", "Identity", "enum", 0),
    ("volume", S, "SubnetVolume", "Identity", "u128", 0),
    ("consensus", S, "SubnetEpochConsensus", "Identity", "enum", 0),
    ("owner_cut_accrued", S, "SubnetOwnerCutAccrued", "Identity", "u64", 0),
    ("token_symbol", S, "TokenSymbol", "Identity", "Bytes", b""),
    ("balancer_quote", W, "SwapBalancer", "Twox64Concat", "Perquintill", 500_000_000_000_000_000),
    ("tao_reservoir", W, "BalancerTaoReservoir", "Twox64Concat", "u64", 0),
    ("alpha_reservoir", W, "BalancerAlphaReservoir", "Twox64Concat", "u64", 0),
    ("fee_rate", W, "FeeRate", "Twox64Concat", "u16", 33),
    ("alpha_burned", A, "AlphaBurned", "Twox64Concat", "u64", 0),
    ("alpha_recycled", A, "AlphaRecycled", "Twox64Concat", "u64", 0),
]

# (field, pallet, item, kind, default)
GLOBALS = [
    ("block", "System", "Number", "u32", 0),
    ("now_ms", "Timestamp", "Now", "u64", 0),
    ("spec_version", "System", "LastRuntimeUpgrade", "LastRuntimeUpgradeInfo", None),
    ("total_issuance", S, "TotalIssuance", "u64", 0),
    ("tao_weight", S, "TaoWeight", "u64", 971_718_665_099_567_868),
    ("gate_bar", S, "EmissionGateBar", "U64F64", 0),
    ("bar_rank", S, "EmissionBarRank", "u16", 32),
    ("gate_exponent", S, "EmissionGateExponent", "U64F64", 3 << 64),
    ("bar_quantile", S, "EmissionBarQuantile", "U64F64", None),
    ("max_epochs_per_block", S, "MaxEpochsPerBlock", "u8", 2),
    ("moving_alpha", S, "SubnetMovingAlpha", "I96F32", None),
    ("immunity_period", S, "NetworkImmunityPeriod", "u64", 1_296_000),
    ("refund_deploy_block", S, "TaoInRefundDeploymentBlock", "u64", 0),
    ("ck_burn", S, "CKBurn", "u64", 0),
    ("total_networks", S, "TotalNetworks", "u16", 0),
    ("gamma_enabled", S, "GammaEnabled", "bool", False),
    ("tao_usd", S, "TaoUsdPrice", "TaoUsdPriceState", None),
    ("total_stake", S, "TotalStake", "u64", 0),
]

# Fixed-point defaults that need computing (0.61 as U64F64, 0.000003 as I96F32).
_DEFAULT_QUANTILE = round(0.61 * (1 << 64))
_DEFAULT_MOVING_ALPHA = round(0.000003 * (1 << 32))


# Keys per state_queryStorageAt: one call for the whole block (about 6,200 keys, 0.5 MB of
# request, well under a node's default 15 MB limit).
QUERY_CHUNK = int(__import__("os").environ.get("QUERY_CHUNK", "10000"))


def map_key(pallet: str, item: str, hasher: str, netuid: int) -> str:
    return "0x" + (prefix(pallet, item) + HASHERS[hasher](encode_u16(netuid))).hex()


def value_key(pallet: str, item: str) -> str:
    return "0x" + prefix(pallet, item).hex()


def netuid_order(netuids):
    """Storage iteration order of an Identity(u16) map: by the key's little-endian bytes."""
    return sorted(netuids, key=lambda n: encode_u16(n))


def list_netuids(rpc, block_hash: str) -> list[int]:
    pre = value_key(S, "NetworksAdded")
    keys: list[str] = []
    start = None
    while True:
        page = rpc.call("state_getKeysPaged", [pre, 1000, start, block_hash])
        keys += page
        if len(page) < 1000:
            break
        start = page[-1]
    n = len(pre)
    return sorted(int.from_bytes(bytes.fromhex(k[n:]), "little") for k in keys)


def _compact(n: int) -> bytes:
    if n < 1 << 6:
        return bytes([n << 2])
    if n < 1 << 14:
        return ((n << 2) | 1).to_bytes(2, "little")
    if n < 1 << 30:
        return ((n << 2) | 2).to_bytes(4, "little")
    b = n.to_bytes((n.bit_length() + 7) // 8, "little")
    return bytes([((len(b) - 4) << 2) | 3]) + b


def header_hash(header: dict) -> str:
    """The block hash: blake2b-256 of the SCALE-encoded header. Lets a pushed header be read
    at its own hash without asking the node for it."""
    import hashlib
    logs = header["digest"]["logs"]
    enc = (bytes.fromhex(header["parentHash"][2:]) + _compact(int(header["number"], 16))
           + bytes.fromhex(header["stateRoot"][2:]) + bytes.fromhex(header["extrinsicsRoot"][2:])
           + _compact(len(logs)) + b"".join(bytes.fromhex(x[2:]) for x in logs))
    return "0x" + hashlib.blake2b(enc, digest_size=32).hexdigest()


def finalized_block(rpc) -> tuple[int, str]:
    h = rpc.call("chain_getFinalizedHead")
    header = rpc.call("chain_getHeader", [h])
    return int(header["number"], 16), h


def block_hash(rpc, number: int) -> str:
    h = rpc.call("chain_getBlockHash", [number])
    if h is None:
        raise ValueError(f"block {number} not known to the node")
    return h


def unconverted_key(netuid: int, target: int) -> str:
    """UnconvertedGammaEmission (netuid, target): alpha allotted to a gamma share and not
    yet converted (a double map, Identity both)."""
    return "0x" + (prefix(S, "UnconvertedGammaEmission") + encode_u16(netuid) + encode_u16(target)).hex()


def _query(rpc, keys: list[str], block_hash_: str) -> dict[str, str | None]:
    values: dict[str, str | None] = {}
    for start in range(0, len(keys), QUERY_CHUNK):
        res = rpc.call("state_queryStorageAt", [keys[start : start + QUERY_CHUNK], block_hash_])
        for change_set in res:
            for k, v in change_set["changes"]:
                values[k] = v
    return values


def fetch_snapshot(rpc, block_hash_: str, netuids: list[int] | None = None,
                   gamma_pairs: list[tuple[int, int]] | None = None) -> dict:
    """Read every value the model needs at one block; returns a JSON-able snapshot.

    `gamma_pairs` (netuid, target) are read in the same query; pairs the block's gamma
    shares name that were not given cost one more small query."""
    if netuids is None:
        netuids = list_netuids(rpc, block_hash_)
    keys: list[str] = []
    slots: list[tuple] = []
    for name, pallet, item, kind, default in GLOBALS:
        keys.append(value_key(pallet, item))
        slots.append(("g", name, kind, default))
    for n in netuids:
        for name, pallet, item, hasher, kind, default in PER_SUBNET:
            keys.append(map_key(pallet, item, hasher, n))
            slots.append((n, name, kind, default))
    hinted = [tuple(p) for p in (gamma_pairs or []) if p[0] in netuids]
    keys += [unconverted_key(n, t) for n, t in hinted]
    values = _query(rpc, keys, block_hash_)
    snap: dict = {"hash": block_hash_, "globals": {}, "subnets": {}}
    for key, (owner, name, kind, default) in zip(keys, slots):
        v = decode(kind, values.get(key))
        if v is None:
            v = default
        if isinstance(v, bytes):
            v = v.decode("utf-8", errors="replace")
        if owner == "g":
            snap["globals"][name] = v
        else:
            snap["subnets"].setdefault(owner, {})[name] = v
    pairs = [(n, t) for n, sub in snap["subnets"].items() for t, _ in sub["gamma_shares"]]
    missing = [p for p in pairs if p not in hinted]
    if missing:
        values.update(_query(rpc, [unconverted_key(n, t) for n, t in missing], block_hash_))
    for n, sub in snap["subnets"].items():
        sub["unconverted"] = {str(t): decode("u64", values.get(unconverted_key(n, t))) or 0
                              for t, _ in sub["gamma_shares"]}
    g = snap["globals"]
    if g["bar_quantile"] is None:
        g["bar_quantile"] = _DEFAULT_QUANTILE
    if g["moving_alpha"] is None:
        g["moving_alpha"] = _DEFAULT_MOVING_ALPHA
    snap["block"] = g["block"]
    snap["subnets"] = {n: s for n, s in snap["subnets"].items() if s["added"]}
    return snap


def gamma_pairs(snap: dict) -> list[tuple[int, int]]:
    return [(n, t) for n, sub in snap["subnets"].items() for t, _ in sub["gamma_shares"]]


def snapshot_to_json(snap: dict) -> dict:
    out = dict(snap)
    out["subnets"] = {str(n): s for n, s in snap["subnets"].items()}
    return out


def snapshot_from_json(data: dict) -> dict:
    out = dict(data)
    out["subnets"] = {int(n): s for n, s in data["subnets"].items()}
    return out


def runtime_version(rpc, block_hash_: str) -> int:
    return rpc.call("state_getRuntimeVersion", [block_hash_])["specVersion"]


def record_raw(rpc, block_hash_: str) -> dict:
    """Everything a run reads at one block, as the node returned it (for a fake node in tests)."""
    storage: dict[str, str] = {}

    class Recorder:
        def call(self, method, params=None):
            res = rpc.call(method, params)
            if method == "state_queryStorageAt":
                for cs in res:
                    for k, v in cs["changes"]:
                        if v is not None:
                            storage[k] = v
            return res

    fetch_snapshot(Recorder(), block_hash_)
    header = rpc.call("chain_getHeader", [block_hash_])
    pre = value_key(S, "NetworksAdded")
    netuid_keys = rpc.call("state_getKeysPaged", [pre, 1000, None, block_hash_])
    return {"hash": block_hash_, "header": header, "netuid_keys": netuid_keys, "storage": storage,
            "runtime": rpc.call("state_getRuntimeVersion", [block_hash_])}
