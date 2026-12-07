"""One consistent read of the chain state the model needs, at one block.

A block costs the node two requests: the subnet list (a key listing) and one
batched `state_queryStorageAt` for every item below. The items are declared by
name; adding one is a one-line change. Storage keys and value types come from
the runtime metadata, so nothing here hard-codes an encoding.
"""

import logging
import time

from .scale import Metadata

log = logging.getLogger("dtaostats.snapshot")

SUB, SWAP = "SubtensorModule", "Swap"

# Fraction bits of the substrate_fixed types the model reads (pallets/subtensor/src/lib.rs).
FRAC = {"U64F64": 64, "I64F64": 64, "U96F32": 32, "I96F32": 32}

# name -> (pallet, item, fixed-point type or None). Keyed by netuid.
PER_SUBNET = {
    # pool and reserves
    "tao_in": (SUB, "SubnetTAO", None),
    "alpha_in": (SUB, "SubnetAlphaIn", None),
    "alpha_out": (SUB, "SubnetAlphaOut", None),
    "alpha_protocol": (SUB, "SubnetProtocolAlpha", None),
    "alpha_staked": (SUB, "TotalAlphaStaked", None),
    "subnet_locked": (SUB, "SubnetLocked", None),
    "quote": (SWAP, "SwapBalancer", None),                  # TAO-side weight, 1e18 parts
    "tao_reservoir": (SWAP, "BalancerTaoReservoir", None),
    "alpha_reservoir": (SWAP, "BalancerAlphaReservoir", None),
    "fee_rate": (SWAP, "FeeRate", None),
    "pool_initialized": (SWAP, "PalSwapInitialized", None),
    "mechanism": (SUB, "SubnetMechanism", None),
    # prices
    "moving_price": (SUB, "SubnetMovingPrice", "I96F32"),
    "fast_price": (SUB, "SubnetFastMovingPrice", "U64F64"),  # None until first set
    "gamma_price": (SUB, "SubnetGammaPrice", "U64F64"),
    "ema_halving": (SUB, "EMAPriceHalvingBlocks", None),
    # emission and its split
    "miner_burned": (SUB, "MinerBurned", "U96F32"),
    "recycle_or_burn": (SUB, "RecycleOrBurn", None),
    "root_prop": (SUB, "RootProp", "U96F32"),
    "emission_weights": (SUB, "SubnetEmissionWeights", None),
    "gamma_shares": (SUB, "SubnetGammaEmission", None),
    "gamma_enabled": (SUB, "SubnetGammaEnabled", None),
    "pending_server": (SUB, "PendingServerEmission", None),
    "pending_validator": (SUB, "PendingValidatorEmission", None),
    "pending_root": (SUB, "PendingRootAlphaDivs", None),
    "pending_owner": (SUB, "PendingOwnerCut", None),
    "pending_gamma": (SUB, "PendingGammaEmission", None),
    "tao_in_emission": (SUB, "SubnetTaoInEmission", None),
    "alpha_in_emission": (SUB, "SubnetAlphaInEmission", None),
    "alpha_out_emission": (SUB, "SubnetAlphaOutEmission", None),
    "excess_tao": (SUB, "SubnetExcessTao", None),
    # schedule and status
    "tempo": (SUB, "Tempo", None),
    "last_epoch_block": (SUB, "LastEpochBlock", None),
    "pending_epoch_at": (SUB, "PendingEpochAt", None),
    "blocks_since_step": (SUB, "BlocksSinceLastStep", None),
    "consensus": (SUB, "SubnetEpochConsensus", None),
    "first_emission_block": (SUB, "FirstEmissionBlockNumber", None),
    "subtoken_enabled": (SUB, "SubtokenEnabled", None),
    "registration_allowed": (SUB, "NetworkRegistrationAllowed", None),
    "emission_enabled": (SUB, "SubnetEmissionEnabled", None),
    "registered_at": (SUB, "NetworkRegisteredAt", None),
}

# name -> (pallet, item, fixed-point type or None, *keys)
GLOBAL = {
    "total_issuance": (SUB, "TotalIssuance", None),
    "balances_issuance": ("Balances", "TotalIssuance", None),
    "root_tao": (SUB, "SubnetTAO", None, 0),
    "tao_weight": (SUB, "TaoWeight", None),              # u64 parts of u64::MAX
    "moving_alpha": (SUB, "SubnetMovingAlpha", "I96F32"),
    "gate_bar": (SUB, "EmissionGateBar", "U64F64"),
    "gate_exponent": (SUB, "EmissionGateExponent", "U64F64"),
    "bar_rank": (SUB, "EmissionBarRank", None),
    "bar_quantile": (SUB, "EmissionBarQuantile", "U64F64"),
    "max_epochs_per_block": (SUB, "MaxEpochsPerBlock", None),
    "gamma_on": (SUB, "GammaEnabled", None),
    "tao_usd": (SUB, "TaoUsdPrice", None),               # {accepted, feed, fed_at} or None
    "refund_deployment_block": (SUB, "TaoInRefundDeploymentBlock", None),
    "network_immunity": (SUB, "NetworkImmunityPeriod", None),
}

UNCONVERTED_GAMMA = (SUB, "UnconvertedGammaEmission")     # (source, target) -> alpha


def plain(value):
    """Unwrap one-field structs: {'bits': x} (fixed point) and {'quote': x} (balancer)."""
    if isinstance(value, dict) and len(value) == 1:
        return next(iter(value.values()))
    return value


class Snapshot:
    """Chain state at one block: raw integers (fixed point as raw bits)."""

    def __init__(self, block, block_hash, spec_version, timestamp, netuids, subnet, glob, unconverted):
        self.block = block
        self.hash = block_hash
        self.spec_version = spec_version
        self.timestamp = timestamp
        self.netuids = netuids          # non-root subnets, ascending
        self.subnet = subnet            # name -> {netuid: value}
        self.glob = glob                # name -> value
        self.unconverted = unconverted  # (source, target) -> alpha waiting for conversion

    def f(self, name, netuid):
        """A per-subnet fixed-point value as float (None stays None)."""
        raw = self.subnet[name][netuid]
        return None if raw is None else raw / (1 << FRAC[PER_SUBNET[name][2]])

    def g(self, name):
        """A global fixed-point value as float."""
        return self.glob[name] / (1 << FRAC[GLOBAL[name][2]])


class Reader:
    """Reads snapshots, keeping metadata per runtime version."""

    def __init__(self, node):
        self.node = node
        self._meta = {}         # spec_version -> Metadata
        self._pairs = []        # gamma (source, target) pairs seen last block
        self.last_timestamp = None

    def metadata(self, block_hash, spec_version):
        meta = self._meta.get(spec_version)
        if meta is None:
            meta = Metadata(self.node.metadata(block_hash))
            self._check(meta)
            self._meta = {spec_version: meta}
            log.info("loaded runtime metadata for spec %s", spec_version)
        return meta

    @staticmethod
    def _check(meta):
        items = [v[:2] for v in list(PER_SUBNET.values()) + list(GLOBAL.values())]
        items += [UNCONVERTED_GAMMA, (SUB, "NetworksAdded"), ("System", "Number"), ("Timestamp", "Now")]
        missing = [f"{p}::{i}" for p, i in items if (p, i) not in meta.storage]
        if missing:
            raise RuntimeError("runtime lacks storage items the model reads: " + ", ".join(missing))

    def read(self, block_hash, spec_version=None):
        t0 = time.monotonic()
        node = self.node
        if spec_version is None:
            spec_version = node.runtime_version(block_hash)["specVersion"]
        meta = self.metadata(block_hash, spec_version)

        added = meta.item(SUB, "NetworksAdded")
        prefix = "0x" + added.prefix.hex()
        keys = node.keys_paged(prefix, block_hash)
        netuids = sorted(int.from_bytes(bytes.fromhex(k[len(prefix):]), "little") for k in keys)
        netuids = [n for n in netuids if n != 0]

        number_key, now_key = meta.key("System", "Number"), meta.key("Timestamp", "Now")
        want = [number_key, now_key]
        want += [meta.key(p, i, *k) for p, i, _, *k in GLOBAL.values()]
        for p, i, _ in PER_SUBNET.values():
            want += [meta.key(p, i, n) for n in netuids]
        want += [meta.key(*UNCONVERTED_GAMMA, s, t) for s, t in self._pairs]
        raw = node.storage_at(want, block_hash)

        def val(p, i, *k):
            return meta.decode_value(meta.item(p, i), raw[meta.key(p, i, *k)])

        glob = {name: plain(val(p, i, *k)) for name, (p, i, _, *k) in GLOBAL.items()}
        subnet = {name: {n: plain(val(p, i, n)) for n in netuids}
                  for name, (p, i, _) in PER_SUBNET.items()}

        # Unconverted gamma is keyed by (source, target); the pairs come from the gamma
        # splits, which change rarely, so last block's pairs are read in the same batch
        # and only new pairs cost a second request.
        pairs = sorted((s, t) for s in netuids for t, _ in subnet["gamma_shares"][s] or [])
        new = [pk for pk in pairs if pk not in self._pairs]
        if new:
            raw.update(node.storage_at([meta.key(*UNCONVERTED_GAMMA, s, t) for s, t in new], block_hash))
        unconverted = {(s, t): val(*UNCONVERTED_GAMMA, s, t) for s, t in pairs}
        self._pairs = pairs

        block = meta.decode_value(meta.item("System", "Number"), raw[number_key])
        ts = meta.decode_value(meta.item("Timestamp", "Now"), raw[now_key]) / 1000.0
        snap = Snapshot(block, block_hash, spec_version, ts, netuids, subnet, glob, unconverted)
        self.last_timestamp = ts
        log.debug("read block %d: %d subnets, %d keys in %.0f ms",
                  block, len(netuids), len(want), (time.monotonic() - t0) * 1000)
        return snap
