"""The storage items this project reads, and how to build their keys.

Everything the model needs is either a plain value or a map keyed by netuid,
so one batched `state_queryStorageAt` call per block fetches all of it. The
defaults mirror the `ValueQuery` defaults of runtime spec 498; a key the node
does not return decodes to its default, exactly as it does on chain.

When subtensor is upgraded, this table is the place to check: a renamed or
retyped item shows up here and nowhere else.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from . import scale
from .hashing import twox64_concat, twox128

SUBTENSOR = "SubtensorModule"
SWAP = "Swap"

U64_MAX = (1 << 64) - 1
PERQUINTILL = 10**18

# Runtime constants (runtime/src/lib.rs, spec 498).
INITIAL_OWNER_CUT_U16 = 11_796  # 18%
DEFAULT_OWNER_WEIGHT = INITIAL_OWNER_CUT_U16 * U64_MAX // 0xFFFF
DEFAULT_VALIDATOR_WEIGHT = (U64_MAX - DEFAULT_OWNER_WEIGHT) // 2
DEFAULT_EMISSION_WEIGHTS = [
    0,
    0,
    DEFAULT_OWNER_WEIGHT,
    DEFAULT_VALIDATOR_WEIGHT,
    U64_MAX - DEFAULT_OWNER_WEIGHT - DEFAULT_VALIDATOR_WEIGHT,
]


@dataclass(frozen=True)
class Item:
    """One storage item: where it lives, how to decode it, its default."""

    pallet: str
    name: str
    decode: Callable[[bytes], object]
    default: object = 0

    @property
    def prefix(self) -> bytes:
        return twox128(self.pallet.encode()) + twox128(self.name.encode())


def _netuid_suffix(pallet: str, netuid: int) -> bytes:
    """Map key suffix: subtensor maps use Identity, the others Twox64Concat."""
    raw = netuid.to_bytes(2, "little")
    return raw if pallet == SUBTENSOR else twox64_concat(raw)


def value_key(item: Item) -> str:
    return "0x" + item.prefix.hex()


def map_key(item: Item, netuid: int) -> str:
    return "0x" + (item.prefix + _netuid_suffix(item.pallet, netuid)).hex()


def double_map_key(item: Item, first: int, second: int) -> str:
    """Key of a subtensor double map keyed by two netuids (Identity hashers)."""
    return "0x" + (item.prefix + first.to_bytes(2, "little") + second.to_bytes(2, "little")).hex()


NETWORKS_ADDED = Item(SUBTENSOR, "NetworksAdded", scale.boolean, False)
UNCONVERTED_GAMMA = Item(SUBTENSOR, "UnconvertedGammaEmission", scale.uint)

# Plain values.
GLOBALS = [
    Item("System", "Number", scale.uint),
    Item("System", "ParentHash", scale.hexstr, ""),
    Item("System", "LastRuntimeUpgrade", scale.leading_compact, 0),  # spec_version
    Item("Timestamp", "Now", scale.uint),  # milliseconds
    Item(SUBTENSOR, "TotalNetworks", scale.uint),  # changes whenever a subnet is added or removed
    Item(SUBTENSOR, "TotalIssuance", scale.uint),
    Item(SUBTENSOR, "TaoWeight", scale.uint, 971_718_665_099_567_868),
    Item(SUBTENSOR, "SubnetMovingAlpha", scale.i96f32, 12_884),  # 0.000003 as I96F32 bits
    Item(SUBTENSOR, "EmissionGateBar", scale.u64f64, 0),
    Item(SUBTENSOR, "EmissionBarRank", scale.uint, 32),
    Item(SUBTENSOR, "EmissionBarQuantile", scale.u64f64, int(0.61 * 2**64)),
    Item(SUBTENSOR, "EmissionGateExponent", scale.u64f64, 3 << 64),
    Item(SUBTENSOR, "MaxEpochsPerBlock", scale.uint, 2),
    Item(SUBTENSOR, "NetworkImmunityPeriod", scale.uint, 1_296_000),
    Item(SUBTENSOR, "TaoInRefundDeploymentBlock", scale.uint, 0),
    Item(SUBTENSOR, "GammaEnabled", scale.boolean, False),
    Item(SUBTENSOR, "TaoUsdPrice", scale.u64s, None),  # accepted price, latest feed, block of that feed
]

# Maps keyed by netuid.
PER_SUBNET = [
    # Eligibility and schedule.
    Item(SUBTENSOR, "SubnetMechanism", scale.uint, 0),
    Item(SUBTENSOR, "FirstEmissionBlockNumber", scale.uint, None),
    Item(SUBTENSOR, "SubtokenEnabled", scale.boolean, False),
    Item(SUBTENSOR, "NetworkRegistrationAllowed", scale.boolean, True),
    Item(SUBTENSOR, "SubnetEmissionEnabled", scale.boolean, True),
    Item(SUBTENSOR, "NetworkRegisteredAt", scale.uint, 0),
    Item(SUBTENSOR, "Tempo", scale.uint, 360),
    Item(SUBTENSOR, "LastEpochBlock", scale.uint, 0),
    Item(SUBTENSOR, "PendingEpochAt", scale.uint, 0),
    Item(SUBTENSOR, "BlocksSinceLastStep", scale.uint, 0),
    Item(SUBTENSOR, "SubnetEpochConsensus", scale.uint, 0),  # 0 = Yuma, 1 = Null
    # Pool and supply.
    Item(SUBTENSOR, "SubnetTAO", scale.uint),
    Item(SUBTENSOR, "SubnetAlphaIn", scale.uint),
    Item(SUBTENSOR, "SubnetAlphaOut", scale.uint),
    Item(SUBTENSOR, "SubnetProtocolAlpha", scale.uint),
    Item(SUBTENSOR, "TotalAlphaStaked", scale.uint),
    Item(SUBTENSOR, "SubnetVolume", scale.uint),
    Item(SWAP, "SwapBalancer", scale.uint, PERQUINTILL // 2),
    Item(SWAP, "BalancerTaoReservoir", scale.uint),
    Item(SWAP, "BalancerAlphaReservoir", scale.uint),
    Item(SWAP, "FeeRate", scale.uint, 33),
    # Prices.
    Item(SUBTENSOR, "SubnetMovingPrice", scale.i96f32, 0),
    Item(SUBTENSOR, "EMAPriceHalvingBlocks", scale.uint, 201_600),
    Item(SUBTENSOR, "RootProp", scale.u96f32, 0),
    Item(SUBTENSOR, "SubnetFastMovingPrice", scale.u64f64, 0),  # a faster average; 0 until first stored
    Item(SUBTENSOR, "SubnetGammaPrice", scale.u64f64, 0),
    # Emission split.
    Item(SUBTENSOR, "MinerBurned", scale.u96f32, 0),
    Item(SUBTENSOR, "SubnetEmissionWeights", scale.vec_u64, DEFAULT_EMISSION_WEIGHTS),
    Item(SUBTENSOR, "SubnetGammaEmission", scale.vec_netuid_u64, []),
    Item(SUBTENSOR, "SubnetGammaEnabled", scale.boolean, False),  # whether gamma can be minted on the subnet
    Item(SUBTENSOR, "RecycleOrBurn", scale.uint, 0),  # 0 = burn, 1 = recycle
    Item(SUBTENSOR, "PendingServerEmission", scale.uint),
    Item(SUBTENSOR, "PendingValidatorEmission", scale.uint),
    Item(SUBTENSOR, "PendingRootAlphaDivs", scale.uint),
    Item(SUBTENSOR, "PendingOwnerCut", scale.uint),
    Item(SUBTENSOR, "PendingGammaEmission", scale.uint),
    # What the last coinbase did, as recorded by the chain.
    Item(SUBTENSOR, "SubnetTaoInEmission", scale.uint),
    Item(SUBTENSOR, "SubnetAlphaInEmission", scale.uint),
    Item(SUBTENSOR, "SubnetAlphaOutEmission", scale.uint),
    Item(SUBTENSOR, "SubnetExcessTao", scale.uint),
]


def decode(item: Item, raw: str | None):
    """Decode one hex storage value, or return the item's default."""
    if raw is None:
        return item.default
    return item.decode(bytes.fromhex(raw[2:]))
