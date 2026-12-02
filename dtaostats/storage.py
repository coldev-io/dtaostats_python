"""Declarative list of the chain storage dtaostats reads, and one batched fetch.

Every per-subnet item is keyed by netuid, so all keys can be computed locally:
one ``state_getKeysPaged`` call lists the subnets, then a single batched
``state_queryStorageAt`` request reads every item for every subnet.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from . import scale as s


@dataclass(frozen=True)
class Item:
    pallet: str
    name: str
    decoder: Callable
    default: object = None
    hasher: str | None = None      # None: plain value; else hasher of the netuid key

    def prefix(self) -> bytes:
        return s.storage_prefix(self.pallet, self.name)

    def key(self, netuid: int | None = None) -> str:
        raw = self.prefix()
        if self.hasher is not None:
            raw += s.HASHERS[self.hasher](s.u16_key(netuid))
        return "0x" + raw.hex()


ST = "SubtensorModule"
SW = "Swap"
AA = "AlphaAssets"

# ----------------------------------------------------------- plain values --
# Defaults are the runtime's, used when the key is absent from storage.
GLOBALS = {
    "total_issuance": Item(ST, "TotalIssuance", s.u64, 0),
    "tao_weight": Item(ST, "TaoWeight", s.u64, 971_718_665_099_567_868),
    "moving_alpha_bits": Item(ST, "SubnetMovingAlpha", s.i96f32_bits, int(0.000003 * 2**32)),
    "gate_bar": Item(ST, "EmissionGateBar", s.u64f64, 0.0),
    "gate_rank": Item(ST, "EmissionBarRank", s.u16, 32),
    "gate_quantile": Item(ST, "EmissionBarQuantile", s.u64f64, 0.61),
    "gate_exponent": Item(ST, "EmissionGateExponent", s.u64f64, 3.0),
    "max_epochs_per_block": Item(ST, "MaxEpochsPerBlock", s.u8, 2),
    "ck_burn": Item(ST, "CKBurn", s.u64, 0),
    "subnet_limit": Item(ST, "SubnetLimit", s.u16, 128),
    "network_immunity_period": Item(ST, "NetworkImmunityPeriod", s.u64, 1_296_000),
    "network_min_lock_cost": Item(ST, "NetworkMinLockCost", s.u64, 1_000_000_000_000),
    "network_last_lock_cost": Item(ST, "NetworkLastLockCost", s.u64, 0),
    "network_lock_reduction_interval": Item(ST, "NetworkLockReductionInterval", s.u64, 100_800),
    "registration_start_block": Item(ST, "NetworkRegistrationStartBlock", s.u64, 0),
    "tao_in_refund_block": Item(ST, "TaoInRefundDeploymentBlock", s.u64, 0),
    "gamma_enabled": Item(ST, "GammaEnabled", s.boolean, False),
}

# ------------------------------------------------------ per-subnet values --
SUBNET = {
    "added": Item(ST, "NetworksAdded", s.boolean, False, "Identity"),
    "mechanism": Item(ST, "SubnetMechanism", s.u16, 0, "Identity"),
    "first_emission_block": Item(ST, "FirstEmissionBlockNumber", s.u64, None, "Identity"),
    "subtoken_enabled": Item(ST, "SubtokenEnabled", s.boolean, False, "Identity"),
    "registration_allowed": Item(ST, "NetworkRegistrationAllowed", s.boolean, True, "Identity"),
    "emission_enabled": Item(ST, "SubnetEmissionEnabled", s.boolean, True, "Identity"),
    "tao_in": Item(ST, "SubnetTAO", s.u64, 0, "Identity"),
    "alpha_in": Item(ST, "SubnetAlphaIn", s.u64, 0, "Identity"),
    "alpha_out": Item(ST, "SubnetAlphaOut", s.u64, 0, "Identity"),
    "alpha_protocol": Item(ST, "SubnetProtocolAlpha", s.u64, 0, "Identity"),
    "moving_price_bits": Item(ST, "SubnetMovingPrice", s.i96f32_bits, 0, "Identity"),
    "ema_halving_blocks": Item(ST, "EMAPriceHalvingBlocks", s.u64, 201_600, "Identity"),
    "miner_burned": Item(ST, "MinerBurned", s.u96f32, 0.0, "Identity"),
    "emission_weights": Item(ST, "SubnetEmissionWeights", s.vec(s.u64), None, "Identity"),
    "gamma_emission": Item(ST, "SubnetGammaEmission", s.vec(s.tuple_of(s.u16, s.u64)), [], "Identity"),
    "pending_server": Item(ST, "PendingServerEmission", s.u64, 0, "Identity"),
    "pending_validator": Item(ST, "PendingValidatorEmission", s.u64, 0, "Identity"),
    "pending_root": Item(ST, "PendingRootAlphaDivs", s.u64, 0, "Identity"),
    "pending_owner": Item(ST, "PendingOwnerCut", s.u64, 0, "Identity"),
    "pending_gamma": Item(ST, "PendingGammaEmission", s.u64, 0, "Identity"),
    "tempo": Item(ST, "Tempo", s.u16, 360, "Identity"),
    "last_epoch_block": Item(ST, "LastEpochBlock", s.u64, 0, "Identity"),
    "pending_epoch_at": Item(ST, "PendingEpochAt", s.u64, 0, "Identity"),
    "registered_at": Item(ST, "NetworkRegisteredAt", s.u64, 0, "Identity"),
    "recycle_or_burn": Item(ST, "RecycleOrBurn", s.u8, None, "Identity"),
    "root_prop": Item(ST, "RootProp", s.u96f32, 0.0, "Identity"),
    "tao_in_emission": Item(ST, "SubnetTaoInEmission", s.u64, 0, "Identity"),
    "alpha_in_emission": Item(ST, "SubnetAlphaInEmission", s.u64, 0, "Identity"),
    "alpha_out_emission": Item(ST, "SubnetAlphaOutEmission", s.u64, 0, "Identity"),
    "excess_tao": Item(ST, "SubnetExcessTao", s.u64, 0, "Identity"),
    "root_sell_tao": Item(ST, "SubnetRootSellTao", s.u64, 0, "Identity"),
    "volume": Item(ST, "SubnetVolume", s.u128, 0, "Identity"),
    "owner_cut_accrued": Item(ST, "SubnetOwnerCutAccrued", s.u64, 0, "Identity"),
    "locked": Item(ST, "SubnetLocked", s.u64, 0, "Identity"),
    "fast_moving_price": Item(ST, "SubnetFastMovingPrice", s.u64f64, None, "Identity"),  # OptionQuery
    "gamma_enabled": Item(ST, "SubnetGammaEnabled", s.boolean, False, "Identity"),
    # SubnetIdentityV3 starts with the name; the other fields are not needed.
    "name": Item(ST, "SubnetIdentitiesV3", s.text, None, "Blake2_128Concat"),
    "quote_weight": Item(SW, "SwapBalancer", s.u64, 500_000_000_000_000_000, "Twox64Concat"),
    "tao_reservoir": Item(SW, "BalancerTaoReservoir", s.u64, 0, "Twox64Concat"),
    "alpha_reservoir": Item(SW, "BalancerAlphaReservoir", s.u64, 0, "Twox64Concat"),
    "fee_rate": Item(SW, "FeeRate", s.u16, 33, "Twox64Concat"),
    "alpha_burned": Item(AA, "AlphaBurned", s.u64, 0, "Twox64Concat"),
}


UNCONVERTED_GAMMA = Item(ST, "UnconvertedGammaEmission", s.u64, 0)


def unconverted_gamma(rpc, block_hash: str) -> dict[int, int]:
    """Gamma alpha allotted but not yet converted, summed per source subnet.

    A double map (source, target) with Identity hashers; it has few entries,
    so it is listed rather than probed key by key.
    """
    prefix_hex = "0x" + UNCONVERTED_GAMMA.prefix().hex()
    keys = rpc.keys_paged(prefix_hex, block_hash)
    if not keys:
        return {}
    values = rpc.query_storage_at(keys, block_hash)
    totals: dict[int, int] = {}
    for key, value in values.items():
        source = int.from_bytes(bytes.fromhex(key[len(prefix_hex):len(prefix_hex) + 4]), "little")
        totals[source] = totals.get(source, 0) + s.decode(s.u64, value, 0)
    return totals


def netuids(rpc, block_hash: str) -> list[int]:
    """Live subnets (keys of NetworksAdded whose value is true), root included."""
    item = SUBNET["added"]
    prefix_hex = "0x" + item.prefix().hex()
    keys = rpc.keys_paged(prefix_hex, block_hash)
    found = sorted(int.from_bytes(bytes.fromhex(k[len(prefix_hex):]), "little") for k in keys)
    values = rpc.query_storage_at([item.key(n) for n in found], block_hash)
    return [n for n in found if s.decode(item.decoder, values[item.key(n)], False)]


def fetch(rpc, block_hash: str, subnet_ids: list[int]) -> tuple[dict, dict[int, dict]]:
    """All GLOBALS and, for each netuid, all SUBNET items, in one batched request."""
    keys = [item.key() for item in GLOBALS.values()]
    keys += [item.key(n) for n in subnet_ids for item in SUBNET.values()]
    values = rpc.query_storage_at(keys, block_hash)
    glob = {name: s.decode(item.decoder, values[item.key()], item.default)
            for name, item in GLOBALS.items()}
    subnets = {
        n: {name: s.decode(item.decoder, values[item.key(n)], item.default)
            for name, item in SUBNET.items()}
        for n in subnet_ids
    }
    return glob, subnets
