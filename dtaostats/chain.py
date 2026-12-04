"""Read one block's subnet state from a node: every value pinned to one block hash."""

import logging
import struct
from dataclasses import dataclass, field

from . import scale as sc

log = logging.getLogger(__name__)

ST = "SubtensorModule"
SPEC_VERSION = 497  # the runtime this model follows (subtensor v497)

# Per-subnet storage: (field, pallet, item, decoder, default when absent).
SUBNET_ITEMS = [
    ("tao_in", ST, "SubnetTAO", sc.rao, 0.0),
    ("alpha_in", ST, "SubnetAlphaIn", sc.rao, 0.0),
    ("alpha_out", ST, "SubnetAlphaOut", sc.rao, 0.0),
    ("alpha_protocol", ST, "SubnetProtocolAlpha", sc.rao, 0.0),
    ("alpha_staked", ST, "TotalAlphaStaked", sc.rao, 0.0),
    ("moving_price", ST, "SubnetMovingPrice", sc.i96f32, 0.0),
    ("ema_halving_blocks", ST, "EMAPriceHalvingBlocks", sc.u64, 201_600),
    ("first_emission_block", ST, "FirstEmissionBlockNumber", sc.u64, None),
    ("subtoken_enabled", ST, "SubtokenEnabled", sc.boolean, False),
    ("registration_allowed", ST, "NetworkRegistrationAllowed", sc.boolean, True),
    ("emission_enabled", ST, "SubnetEmissionEnabled", sc.boolean, True),
    ("mechanism", ST, "SubnetMechanism", sc.u16, 0),
    ("miner_burned", ST, "MinerBurned", sc.u96f32, 0.0),
    ("emission_weights", ST, "SubnetEmissionWeights", sc.u64_vec, None),
    ("gamma_shares", ST, "SubnetGammaEmission", sc.gamma_shares, []),
    ("pending_server", ST, "PendingServerEmission", sc.rao, 0.0),
    ("pending_validator", ST, "PendingValidatorEmission", sc.rao, 0.0),
    ("pending_root", ST, "PendingRootAlphaDivs", sc.rao, 0.0),
    ("pending_owner", ST, "PendingOwnerCut", sc.rao, 0.0),
    ("pending_gamma", ST, "PendingGammaEmission", sc.rao, 0.0),
    ("root_prop", ST, "RootProp", sc.u96f32, 0.0),
    ("registered_at", ST, "NetworkRegisteredAt", sc.u64, 0),
    ("tempo", ST, "Tempo", sc.u16, 360),
    ("last_epoch_block", ST, "LastEpochBlock", sc.u64, 0),
    ("chain_buy_tao", ST, "SubnetExcessTao", sc.rao, 0.0),
    ("tao_in_emission", ST, "SubnetTaoInEmission", sc.rao, 0.0),
    ("alpha_in_emission", ST, "SubnetAlphaInEmission", sc.rao, 0.0),
    ("alpha_out_emission", ST, "SubnetAlphaOutEmission", sc.rao, 0.0),
    ("symbol", ST, "TokenSymbol", sc.utf8, ""),
    ("name", ST, "SubnetIdentitiesV3", sc.first_text, "", "blake2_128concat"),
    ("w_quote", "Swap", "SwapBalancer", sc.perquintill, 0.5),
    ("tao_reservoir", "Swap", "BalancerTaoReservoir", sc.rao, 0.0),
    ("alpha_reservoir", "Swap", "BalancerAlphaReservoir", sc.rao, 0.0),
]

# Network-wide values: (field, pallet, item, decoder, default).
GLOBAL_ITEMS = [
    ("tao_weight", ST, "TaoWeight", lambda b: sc.u64(b) / (2**64 - 1), 0.0),
    ("total_issuance", ST, "TotalIssuance", sc.rao, 0.0),
    ("moving_alpha", ST, "SubnetMovingAlpha", sc.i96f32, 0.000003),
    ("gate_bar", ST, "EmissionGateBar", sc.u64f64, 0.0),
    ("gate_exponent", ST, "EmissionGateExponent", sc.u64f64, 3.0),
    ("bar_rank", ST, "EmissionBarRank", sc.u16, 32),
    ("bar_quantile", ST, "EmissionBarQuantile", sc.u64f64, 0.61),
    ("immunity_period", ST, "NetworkImmunityPeriod", sc.u64, 432_000),
    ("refund_block", ST, "TaoInRefundDeploymentBlock", sc.u64, 0),
    ("timestamp_ms", "Timestamp", "Now", sc.u64, 0),
]


@dataclass
class Snapshot:
    """State of every subnet at one block (amounts in τ / α, prices in τ per α)."""

    block: int
    block_hash: str
    spec_version: int
    globals: dict
    subnets: dict = field(default_factory=dict)  # netuid -> {field: value}


def _hex(b: bytes) -> str:
    return "0x" + b.hex()


def _keys(rpc, prefix_hex: str, at: str):
    keys, start = [], None
    while True:
        page = rpc.call("state_getKeysPaged", [prefix_hex, 1000, start, at])
        keys += page
        if len(page) < 1000:
            return keys
        start = page[-1]


def _values(rpc, keys, at: str):
    """Values of `keys` at `at`, in batches of 2,000 keys per call."""
    out = {}
    for i in range(0, len(keys), 2000):
        for change in rpc.call("state_queryStorageAt", [keys[i:i + 2000], at])[0]["changes"]:
            out[change[0]] = bytes.fromhex(change[1][2:]) if change[1] else None
    return out


def resolve(rpc, block=None):
    """(number, hash) of `block`, or of the finalized head."""
    if block is None:
        block_hash = rpc.call("chain_getFinalizedHead")
    else:
        block_hash = rpc.call("chain_getBlockHash", [block])
        if block_hash is None:
            raise ValueError(f"block {block} is unknown to the node")
    header = rpc.call("chain_getHeader", [block_hash])
    return int(header["number"], 16), block_hash


def fetch(rpc, block=None) -> Snapshot:
    """Read everything the model needs at `block` (default: finalized head)."""
    number, at = resolve(rpc, block)
    spec = rpc.call("state_getRuntimeVersion", [at])["specVersion"]
    if spec != SPEC_VERSION:
        log.warning("block %s runs spec %s; this model follows spec %s", number, spec, SPEC_VERSION)

    added_prefix = sc.prefix(ST, "NetworksAdded")
    netuids = sorted(struct.unpack("<H", bytes.fromhex(k[2:])[32:34])[0] for k in _keys(rpc, _hex(added_prefix), at))
    netuids = [n for n in netuids if n != 0]

    wanted = {}
    for name, pallet, item, decode, default in GLOBAL_ITEMS:
        wanted[_hex(sc.prefix(pallet, item))] = ("global", None, name, decode, default)
    for netuid in [0] + netuids:
        for name, pallet, item, decode, default, *hasher in SUBNET_ITEMS:
            key = sc.netuid_key(pallet, item, netuid, *hasher)
            wanted[_hex(key)] = ("subnet", netuid, name, decode, default)
    raw = _values(rpc, list(wanted), at)

    globals_, subnets = {}, {n: {"netuid": n} for n in [0] + netuids}
    for key, (kind, netuid, name, decode, default) in wanted.items():
        value = raw.get(key)
        decoded = decode(value) if value else default
        if kind == "global":
            globals_[name] = decoded
        else:
            subnets[netuid][name] = decoded

    # Unconverted gamma emission and queued root dividends count as pending alpha.
    for prefix_name, netuid_at in (("UnconvertedGammaEmission", 32), ("PendingBasketDeposits", None)):
        pfx = sc.prefix(ST, prefix_name)
        keys = _keys(rpc, _hex(pfx), at)
        for key, value in _values(rpc, keys, at).items():
            if not value:
                continue
            raw_key = bytes.fromhex(key[2:])
            netuid = struct.unpack("<H", raw_key[netuid_at:netuid_at + 2] if netuid_at else raw_key[-2:])[0]
            if netuid in subnets:
                subnets[netuid]["pending_extra"] = subnets[netuid].get("pending_extra", 0.0) + sc.rao(value)

    root = subnets.pop(0)
    globals_["root_tao"] = root["tao_in"]
    return Snapshot(number, at, spec, globals_, subnets)
