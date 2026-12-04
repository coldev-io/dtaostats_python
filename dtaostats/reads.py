"""What a run reads: the v497 storage items, the self-check calls, the read plan and the decoded snapshot.

Names, hashers, value types and defaults follow subtensor v497 (24e1fc7b12ea):
pallets/subtensor/src/lib.rs, pallets/swap/src/pallet/mod.rs, pallets/alpha-assets/src/lib.rs,
pallets/subtensor/runtime-api/src/lib.rs, pallets/swap/runtime-api/src/lib.rs. Every default below
equals the v497 metadata default. Values stay raw integers: balances in rao, U64F64 / I96F32 / U96F32
as their bits, Perquintill as parts of 10**18.
"""

from dataclasses import dataclass, field
from typing import Any, Callable, NamedTuple

from .decode import Reader, ScaleError, decode, identity, storage_key, twox64concat

SPEC_VERSION = 497  # the runtime the layouts below are written from
# The runtime spec versions read without a warning (main.SPEC_WARNING). 498 is read as 497: the block-hook code is
# identical (v497 -> v498 changed only user gamma calls and runtime APIs).
KNOWN_SPEC_VERSIONS = (SPEC_VERSION, 498)
QUERY_CHUNK = 2048  # keys per state_queryStorageAt
KEYS_PAGE = 1000
SELFCHECK_AMOUNT = 10**9  # the sim_swap amount: 1 TAO, or 1 alpha, in rao
SELFCHECK_BLOCKS = 10  # the per-subnet self-checks move to the next netuid every 10 blocks

SM = "SubtensorModule"
U64_MAX = (1 << 64) - 1

ALPHA_PRICES = "SwapRuntimeApi_current_alpha_price_all"
BLOCK_EMISSION = "SubnetInfoRuntimeApi_get_block_emission"
SUBNET_TO_PRUNE = "SubnetInfoRuntimeApi_get_subnet_to_prune"
EMISSION_WEIGHTS = "SubnetInfoRuntimeApi_get_subnet_emission_weights"
SIM_TAO_FOR_ALPHA = "SwapRuntimeApi_sim_swap_tao_for_alpha"
SIM_ALPHA_FOR_TAO = "SwapRuntimeApi_sim_swap_alpha_for_tao"


class Item(NamedTuple):
    pallet: str
    name: str
    read: Callable[[Reader], Any]
    default: Any  # the value when the key is absent
    hasher: Callable[[bytes], bytes] | None = None  # None for a StorageValue

    @property
    def field(self):
        """The snapshot key: the bare name for SubtensorModule items, else Pallet.Name."""
        return self.name if self.pallet == SM else f"{self.pallet}.{self.name}"

    def key(self, netuid=None):
        if self.hasher is None:
            return storage_key(self.pallet, self.name)
        return storage_key(self.pallet, self.name, self.hasher, netuid.to_bytes(2, "little"))


def _emission_weights(r):
    return r.vec(r.u64, limit=5)  # EmissionWeightsVec, subnets/emission_weights.rs:54


def _gamma_emission(r):
    return r.vec(lambda: (r.u16(), r.u64()), limit=16)  # GammaEmission, subnets/emission_weights.rs:86


def _tao_usd_price(r):
    return {"accepted": r.u64(), "feed": r.u64(), "fed_at": r.u64()}  # TaoUsdPriceState, lib.rs:771


# EpochConsensus (lib.rs:654-661): the variants in index order. SubnetEpochConsensus is a ValueQuery with the default
# Yuma (lib.rs:3090): an absent key reads as Yuma.
EPOCH_CONSENSUS = ("Yuma", "Null")


def _epoch_consensus(r):
    index = r.u8()
    if index >= len(EPOCH_CONSENSUS):
        raise ScaleError(f"EpochConsensus has no variant {index}")
    return EPOCH_CONSENSUS[index]


def _default_emission_weights():
    """default_emission_weights() (subnets/emission_weights.rs:256) with InitialSubnetOwnerCut 11_796."""
    owner = 11_796 * U64_MAX // 65_535
    validator = (U64_MAX - owner) // 2
    return (0, 0, owner, validator, U64_MAX - owner - validator)


GLOBALS = (
    Item(SM, "TotalIssuance", Reader.u64, 0),  # InitialIssuance, runtime/src/lib.rs:1009
    Item("Balances", "TotalIssuance", Reader.u64, 0),
    Item(SM, "TaoWeight", Reader.u64, 971_718_665_099_567_868),  # runtime/src/lib.rs:1068
    Item(SM, "EmissionGateBar", Reader.u128, 0),
    Item(SM, "EmissionGateExponent", Reader.u128, 3 << 64),
    Item(SM, "EmissionBarRank", Reader.u16, 32),
    Item(SM, "EmissionBarQuantile", Reader.u128, 11_252_513_884_962_826_240),  # int(0.61 * 2**64), exact
    Item(SM, "NetworkRegistrationStartBlock", Reader.u64, 0),
    Item(SM, "TaoInRefundDeploymentBlock", Reader.u64, 0),
    Item(SM, "NetworkImmunityPeriod", Reader.u64, 1_296_000),  # runtime/src/lib.rs:1054
    Item("Timestamp", "Now", Reader.u64, 0),
    Item(SM, "TaoUsdPrice", _tao_usd_price, None),  # OptionQuery, lib.rs:4316
    Item(SM, "GammaEnabled", Reader.boolean, False),
    Item(SM, "MaxEpochsPerBlock", Reader.u8, 2),  # lib.rs:3052
    Item(SM, "SubnetMovingAlpha", Reader.i128, 12_885),  # I96F32 bits, lib.rs:2088
    Item(SM, "TotalStake", Reader.u64, 0),
)

SUBNET_ITEMS = (  # read for every netuid, root included
    Item(SM, "NetworksAdded", Reader.boolean, False, identity),
    Item(SM, "FirstEmissionBlockNumber", Reader.u64, None, identity),  # OptionQuery
    Item(SM, "SubtokenEnabled", Reader.boolean, False, identity),
    Item(SM, "NetworkRegistrationAllowed", Reader.boolean, True, identity),
    Item(SM, "SubnetEmissionEnabled", Reader.boolean, True, identity),
    Item(SM, "SubnetMechanism", Reader.u16, 0, identity),
    Item(SM, "SubnetMovingPrice", Reader.i128, 0, identity),
    Item(SM, "MinerBurned", Reader.u128, 0, identity),
    Item(SM, "SubnetTAO", Reader.u64, 0, identity),
    Item(SM, "SubnetAlphaIn", Reader.u64, 0, identity),
    Item(SM, "SubnetAlphaOut", Reader.u64, 0, identity),
    Item(SM, "SubnetProtocolAlpha", Reader.u64, 0, identity),
    Item(SM, "SubnetExcessTao", Reader.u64, 0, identity),
    Item(SM, "NetworkRegisteredAt", Reader.u64, 0, identity),
    Item(SM, "SubnetLocked", Reader.u64, 0, identity),
    Item(SM, "Tempo", Reader.u16, 360, identity),  # INITIAL_SUBNET_TEMPO, runtime/src/lib.rs:996
    Item(SM, "RootProp", Reader.u128, 0, identity),
    Item(SM, "SubnetEmissionWeights", _emission_weights, _default_emission_weights(), identity),
    Item(SM, "SubnetGammaEmission", _gamma_emission, (), identity),
    Item("Swap", "SwapBalancer", Reader.u64, 10**18 // 2, twox64concat),  # Balancer::default(), balancer.rs:87
    Item("Swap", "BalancerAlphaReservoir", Reader.u64, 0, twox64concat),
    Item("Swap", "BalancerTaoReservoir", Reader.u64, 0, twox64concat),
    Item("AlphaAssets", "AlphaBurned", Reader.u64, 0, twox64concat),
    Item(SM, "SubnetTaoInEmission", Reader.u64, 0, identity),
    Item(SM, "SubnetAlphaInEmission", Reader.u64, 0, identity),
    Item(SM, "SubnetAlphaOutEmission", Reader.u64, 0, identity),
    Item(SM, "PendingServerEmission", Reader.u64, 0, identity),
    Item(SM, "PendingValidatorEmission", Reader.u64, 0, identity),
    Item(SM, "PendingRootAlphaDivs", Reader.u64, 0, identity),
    Item(SM, "PendingOwnerCut", Reader.u64, 0, identity),
    Item(SM, "PendingGammaEmission", Reader.u64, 0, identity),
    Item(SM, "SubnetRootSellTao", Reader.u64, 0, identity),
    Item(SM, "SubnetFastMovingPrice", Reader.u128, None, identity),  # U64F64, OptionQuery, lib.rs:2103
    Item(SM, "SubnetGammaPrice", Reader.u128, 0, identity),  # U64F64, lib.rs:4277
    Item(SM, "EMAPriceHalvingBlocks", Reader.u64, 201_600, identity),  # lib.rs:3036
    Item(SM, "LastEpochBlock", Reader.u64, 0, identity),
    Item(SM, "PendingEpochAt", Reader.u64, 0, identity),
    Item(SM, "BlocksSinceLastStep", Reader.u64, 0, identity),
    Item(SM, "SubnetEpochIndex", Reader.u64, 0, identity),
    Item(SM, "SubnetOwnerCutAccrued", Reader.u64, 0, identity),
    Item(SM, "LastMechansimStepBlock", Reader.u64, 0, identity),  # sic: the chain's spelling
    Item(SM, "SubnetGammaEnabled", Reader.boolean, False, identity),
    Item("Swap", "FeeRate", Reader.u16, 33, twox64concat),  # DefaultFeeRate, swap/src/pallet/mod.rs:97
    Item("AlphaAssets", "AlphaRecycled", Reader.u64, 0, twox64concat),
    Item("AlphaAssets", "TotalAlphaIssuance", Reader.u64, 0, twox64concat),
    Item(SM, "TotalAlphaStaked", Reader.u64, 0, identity),  # lib.rs:2259-2262: the alpha staked on the subnet
    Item(SM, "SubnetEpochConsensus", _epoch_consensus, "Yuma", identity),  # lib.rs:3090
)

NETWORKS_ADDED_PREFIX = storage_key(SM, "NetworksAdded")
# UnconvertedGammaEmission (lib.rs:4294): a double map, Identity source netuid (u16), Identity target netuid (u16)
# -> alpha rao (u64, default 0): the gamma alpha a source subnet has allotted to a target and not yet converted.
# Its keys are walked in POST 2; their values join POST 3's storage keys.
UNCONVERTED_GAMMA_PREFIX = storage_key(SM, "UnconvertedGammaEmission")


def read_alpha_prices(r):
    """current_alpha_price_all: Vec<SubnetPrice{netuid: u16, price: u64}>, as {netuid: price}."""
    return dict(r.vec(lambda: (r.u16(), r.u64())))


def read_subnet_to_prune(r):
    return r.option(r.u16)  # Option<NetUid>


def read_emission_weights_info(r):
    """Option<SubnetEmissionWeightsInfo>, rpc_info/subnet_info.rs:186."""

    def info():
        value = {"netuid": r.compact(16), "weights": r.vec(lambda: r.compact(64))}
        for part in ("burn", "recycle", "owner", "validator", "miner", "root_baseline_share", "root_share"):
            value[part] = r.compact(64)
        value["created_via_lease"] = r.boolean()
        return value

    return r.option(info)


def read_sim_swap(r):
    """SimSwapResult, swap/runtime-api/src/lib.rs:11."""
    parts = ("tao_amount", "alpha_amount", "tao_fee", "alpha_fee", "tao_slippage", "alpha_slippage")
    return {part: r.u64() for part in parts}


API_READERS = {
    ALPHA_PRICES: read_alpha_prices,
    BLOCK_EMISSION: Reader.u64,  # TaoBalance
    SUBNET_TO_PRUNE: read_subnet_to_prune,
    EMISSION_WEIGHTS: read_emission_weights_info,
    SIM_TAO_FOR_ALPHA: read_sim_swap,
    SIM_ALPHA_FOR_TAO: read_sim_swap,
}


@dataclass(frozen=True)
class Answers:
    """The node's raw answers for one run, all at block_hash."""

    block_hash: str
    header: dict
    runtime_version: dict
    netuids: tuple  # non-root netuids from the NetworksAdded keys
    storage: dict  # storage key -> SCALE hex, None when absent
    apis: dict  # runtime API name -> SCALE hex
    selfcheck_netuid: int | None  # the subnet of the per-subnet self-checks
    gamma_keys: dict = field(default_factory=dict)  # (source, target) -> its UnconvertedGammaEmission key


@dataclass(frozen=True)
class Snapshot:
    """Decoded chain state at one block."""

    block: int
    block_hash: str
    spec_version: int
    globals: dict  # item field -> value; "Timestamp.Now" is in ms
    root: dict  # item field -> value at netuid 0
    subnets: dict  # netuid -> {item field: value}, non-root subnets with NetworksAdded true
    alpha_prices: dict  # netuid -> current_alpha_price_all, rao per alpha
    block_emission: int  # get_block_emission, rao
    subnet_to_prune: int | None  # get_subnet_to_prune
    selfcheck: dict  # {"netuid", "emission_weights", "sim_tao_for_alpha", "sim_alpha_for_tao"}, or {}
    unconverted_gamma: dict = field(default_factory=dict)  # (source, target) -> UnconvertedGammaEmission, alpha rao


def selfcheck_netuid(block, netuids):
    """The rotation: every non-root netuid in turn, one per SELFCHECK_BLOCKS blocks."""
    return netuids[(block // SELFCHECK_BLOCKS) % len(netuids)] if netuids else None


def _subnet_keys(netuids):
    return [item.key(netuid) for netuid in netuids for item in SUBNET_ITEMS]


def _queries(keys, block_hash):
    return [
        ("state_queryStorageAt", [keys[i:i + QUERY_CHUNK], block_hash])
        for i in range(0, len(keys), QUERY_CHUNK)
    ]


def _api(name, args, block_hash):
    return ("state_call", [name, "0x" + args, block_hash])


def fetch(client, block_hash, known, netuid=None):
    """All reads at block_hash, in two POSTs.

    POST 2: header, runtime version, the global self-check calls, the NetworksAdded keys, the
    UnconvertedGammaEmission keys and every storage key of the globals, root and the known netuids. POST 3:
    the per-subnet self-check calls (they need H's block number and netuid list from POST 2), the keys of
    netuids not known yet and the UnconvertedGammaEmission values (their keys come from POST 2).
    known: the non-root netuids of the previous run. netuid: the self-check subnet (default: rotation).
    """
    keys = [item.key() for item in GLOBALS] + _subnet_keys((0, *sorted(known)))
    header, version, prices, added, gamma, emission, prune, *changes = client.batch([
        ("chain_getHeader", [block_hash]),
        ("state_getRuntimeVersion", [block_hash]),
        _api(ALPHA_PRICES, "", block_hash),
        ("state_getKeysPaged", [NETWORKS_ADDED_PREFIX, KEYS_PAGE, None, block_hash]),
        ("state_getKeysPaged", [UNCONVERTED_GAMMA_PREFIX, KEYS_PAGE, None, block_hash]),
        _api(BLOCK_EMISSION, "", block_hash),
        _api(SUBNET_TO_PRUNE, "", block_hash),
        *_queries(keys, block_hash),
    ])
    apis = {ALPHA_PRICES: prices, BLOCK_EMISSION: emission, SUBNET_TO_PRUNE: prune}
    netuids = _netuids(added)
    if netuid is None:
        netuid = selfcheck_netuid(int(header["number"], 16), netuids)
    calls = []
    if netuid is not None:
        args = netuid.to_bytes(2, "little").hex()
        amount = SELFCHECK_AMOUNT.to_bytes(8, "little").hex()
        calls = [(name, _api(name, args + extra, block_hash)) for name, extra in (
            (EMISSION_WEIGHTS, ""), (SIM_TAO_FOR_ALPHA, amount), (SIM_ALPHA_FOR_TAO, amount))]
    gamma_keys = _gamma_keys(gamma)
    new_keys = _subnet_keys(sorted(set(netuids) - set(known))) + list(gamma_keys.values())
    if calls or new_keys:
        results = client.batch([call for _, call in calls] + _queries(new_keys, block_hash))
        apis.update((name, result) for (name, _), result in zip(calls, results))
        changes += results[len(calls):]
        keys += new_keys
    return Answers(block_hash, header, version, netuids, _storage(keys, changes, block_hash), apis, netuid,
                   gamma_keys)


def _netuids(keys):
    if len(keys) >= KEYS_PAGE:
        raise ValueError(f"NetworksAdded has {len(keys)} keys, more than one page may hold")
    netuids = set()
    for key in keys:
        if not key.startswith(NETWORKS_ADDED_PREFIX) or len(key) != len(NETWORKS_ADDED_PREFIX) + 4:
            raise ValueError(f"not a NetworksAdded key: {key}")
        netuids.add(int.from_bytes(bytes.fromhex(key[-4:]), "little"))
    return tuple(sorted(netuids - {0}))


def _gamma_keys(keys):
    """{(source netuid, target netuid): key} of the UnconvertedGammaEmission keys. A full page is an error, not a
    silent cut: the read takes one page."""
    if len(keys) >= KEYS_PAGE:
        raise ValueError(f"UnconvertedGammaEmission has {len(keys)} keys, more than one page may hold")
    pairs = {}
    for key in keys:
        if not key.startswith(UNCONVERTED_GAMMA_PREFIX) or len(key) != len(UNCONVERTED_GAMMA_PREFIX) + 8:
            raise ValueError(f"not an UnconvertedGammaEmission key: {key}")
        raw = bytes.fromhex(key[-8:])
        pairs[(int.from_bytes(raw[:2], "little"), int.from_bytes(raw[2:], "little"))] = key
    return dict(sorted(pairs.items()))


def _storage(keys, changes, block_hash):
    values = {}
    for change_sets in changes:
        if len(change_sets) != 1 or change_sets[0]["block"] != block_hash:
            raise ValueError("state_queryStorageAt answered for another block")
        values.update(change_sets[0]["changes"])
    missing = set(keys) - values.keys()
    if missing:
        raise ValueError(f"state_queryStorageAt left out {len(missing)} keys")
    return values


def _decode_api(answers, name):
    try:
        return decode(answers.apis[name], API_READERS[name])
    except ScaleError as error:
        raise ScaleError(f"{name}: {error}") from None


def snapshot(answers):
    """Decode the answers; a layout that does not fit v497 raises ScaleError naming the item."""

    def value(item, netuid=None):
        raw = answers.storage[item.key(netuid)]
        if raw is None:
            return item.default
        try:
            return decode(raw, item.read)
        except ScaleError as error:
            where = "" if netuid is None else f"[{netuid}]"
            raise ScaleError(f"{item.pallet}.{item.name}{where}: {error}") from None

    def values(netuid):
        return {item.field: value(item, netuid) for item in SUBNET_ITEMS}

    subnets = {}
    for netuid in answers.netuids:
        row = values(netuid)
        if row["NetworksAdded"]:
            subnets[netuid] = row
    selfcheck = {}
    if answers.selfcheck_netuid is not None:
        selfcheck = {
            "netuid": answers.selfcheck_netuid,
            "emission_weights": _decode_api(answers, EMISSION_WEIGHTS),
            "sim_tao_for_alpha": _decode_api(answers, SIM_TAO_FOR_ALPHA),
            "sim_alpha_for_tao": _decode_api(answers, SIM_ALPHA_FOR_TAO),
        }
    gamma = {}
    for pair, key in answers.gamma_keys.items():
        raw = answers.storage[key]
        try:
            gamma[pair] = 0 if raw is None else decode(raw, Reader.u64)  # ValueQuery, default 0
        except ScaleError as error:
            raise ScaleError(f"{SM}.UnconvertedGammaEmission{list(pair)}: {error}") from None
    return Snapshot(
        block=int(answers.header["number"], 16),
        block_hash=answers.block_hash,
        spec_version=answers.runtime_version["specVersion"],
        globals={item.field: value(item) for item in GLOBALS},
        root=values(0),
        subnets=subnets,
        alpha_prices=_decode_api(answers, ALPHA_PRICES),
        block_emission=_decode_api(answers, BLOCK_EMISSION),
        subnet_to_prune=_decode_api(answers, SUBNET_TO_PRUNE),
        selfcheck=selfcheck,
        unconverted_gamma=gamma,
    )
