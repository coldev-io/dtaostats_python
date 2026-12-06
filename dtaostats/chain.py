"""Chain snapshot: everything the model needs at one block, in whole units.

All amounts are converted from rao to τ / α (floats) here, so the rest of
the code never deals with rao. Fixed-point values keep the precision the
runtime uses where it matters (the moving price grid, see simulate.py).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

from . import storage
from .rpc import Rpc
from .scale import Reader, u64

log = logging.getLogger(__name__)

RAO = 1e9
U64_MAX = 2**64 - 1
PERQUINTILL = 1e18

# Runtime constants (subtensor spec 497).
BLOCKS_PER_DAY = 7200
ONE_YEAR = 7200 * 365 + 1800                 # staking/lock.rs: takeover age gate
DEFAULT_OWNER_CUT = 11796 / 65535            # InitialSubnetOwnerCut
DEFAULT_VALIDATOR_SHARE = (1 - DEFAULT_OWNER_CUT) / 2   # V0: root's cut is V0 * root_prop
EMISSION_BAR_UPDATE_INTERVAL = 360
TOTAL_SUPPLY = 21_000_000.0                  # τ
ALPHA_HALVING_SUPPLY = 21_000_000.0          # α, same curve per subnet
MIN_QUOTE_WEIGHT = 0.01                      # balancer weight bounds
MAX_QUOTE_WEIGHT = 0.99


@dataclass
class Subnet:
    netuid: int
    name: str | None
    registered_at: int
    mechanism: int
    first_emission_block: int | None
    subtoken_enabled: bool
    registration_allowed: bool
    emission_enabled: bool
    tao_in: float               # SubnetTAO
    alpha_in: float             # SubnetAlphaIn
    alpha_out: float            # SubnetAlphaOut
    alpha_protocol: float       # SubnetProtocolAlpha (bought by chain buys)
    alpha_burned: float         # AlphaAssets::AlphaBurned (still inside alpha_out)
    pending: float              # epoch pots + gamma backlog (inside alpha_out, owned by nobody yet)
    moving_price: float         # SubnetMovingPrice (I96F32, exact)
    ema_halving_blocks: int
    miner_burned: float         # share of miner incentive withheld (0..1)
    weights: tuple[float, float, float, float, float]   # burn, recycle, owner, validator, miner
    gamma: list[tuple[int, float]]                      # (target netuid, share of alpha_out)
    gamma_enabled: bool         # may receive gamma conversions
    recycle_owner_incentive: bool
    tempo: int
    last_epoch_block: int
    quote_weight: float         # balancer TAO weight w_q (0.5 = constant product)
    tao_reservoir: float
    alpha_reservoir: float
    fee_rate: float
    root_prop: float            # RootProp written by the runtime last block
    # Per-block emission views of the last block (for verification / display).
    tao_in_emission: float
    alpha_in_emission: float
    alpha_out_emission: float
    excess_tao: float
    root_sell_tao: float

    @property
    def emitting(self) -> bool:
        """In get_subnets_to_emit_to: started, subtoken on, registration allowed."""
        return (self.first_emission_block is not None and self.subtoken_enabled
                and self.registration_allowed)

    @property
    def price(self) -> float:
        """Balancer spot price (w_b / w_q) * y / x."""
        if self.alpha_in <= 0:
            return 0.0
        return (1 - self.quote_weight) / self.quote_weight * self.tao_in / self.alpha_in

    @property
    def alpha_held(self) -> float:
        """Alpha owned by holders (protocol alpha included): alpha out minus
        burned alpha and minus emission still waiting in epoch pots."""
        return self.alpha_out - self.alpha_burned - self.pending


@dataclass
class Snapshot:
    block: int
    block_hash: str
    timestamp: float            # unix seconds (Timestamp::Now)
    total_issuance: float       # τ, SubtensorModule::TotalIssuance
    root_stake: float           # τ, SubnetTAO[0]
    tao_weight: float
    moving_alpha: float         # SubnetMovingAlpha
    gate_bar: float
    gate_rank: int
    gate_quantile: float
    gate_exponent: float
    gamma_enabled: bool
    network_immunity_period: int
    tao_in_refund_block: int
    subnet_limit: int
    subnets: dict[int, Subnet] = field(default_factory=dict)
    fetch_seconds: float = 0.0
    rpc_summary: str = ""


TIMESTAMP = storage.Item("Timestamp", "Now", u64, 0)


def _weights(raw: list[int] | None) -> tuple[float, float, float, float, float]:
    if not raw:  # runtime default: owner cut, then validator / miner halves
        return (0.0, 0.0, DEFAULT_OWNER_CUT, DEFAULT_VALIDATOR_SHARE,
                1 - DEFAULT_OWNER_CUT - DEFAULT_VALIDATOR_SHARE)
    parts = [v / U64_MAX for v in raw] + [0.0] * (5 - len(raw))
    return tuple(parts[:5])  # type: ignore[return-value]


def load(rpc: Rpc, block: int | None = None) -> Snapshot:
    """Read a snapshot at ``block`` (default: the finalized head)."""
    started = time.monotonic()
    block_hash = rpc.block_hash(block) if block is not None else rpc.finalized_head()
    number = rpc.block_number(block_hash) if block is None else block
    ids = storage.netuids(rpc, block_hash)
    glob, raw = storage.fetch(rpc, block_hash, ids)
    unconverted = storage.unconverted_gamma(rpc, block_hash)
    ts = rpc.query_storage_at([TIMESTAMP.key()], block_hash)[TIMESTAMP.key()]
    timestamp = (Reader(bytes.fromhex(ts[2:])).uint(8) / 1000) if ts else time.time()

    snap = Snapshot(
        block=number,
        block_hash=block_hash,
        timestamp=timestamp,
        total_issuance=glob["total_issuance"] / RAO,
        root_stake=raw[0]["tao_in"] / RAO if 0 in raw else 0.0,
        tao_weight=glob["tao_weight"] / U64_MAX,
        moving_alpha=glob["moving_alpha_bits"] / 2**32,
        gate_bar=glob["gate_bar"],
        gate_rank=glob["gate_rank"],
        gate_quantile=glob["gate_quantile"],
        gate_exponent=glob["gate_exponent"],
        gamma_enabled=glob["gamma_enabled"],
        network_immunity_period=glob["network_immunity_period"],
        tao_in_refund_block=glob["tao_in_refund_block"],
        subnet_limit=glob["subnet_limit"],
    )
    for n in ids:
        if n == 0:
            continue
        r = raw[n]
        pending = (r["pending_server"] + r["pending_validator"] + r["pending_root"]
                   + r["pending_owner"] + r["pending_gamma"] + unconverted.get(n, 0))
        snap.subnets[n] = Subnet(
            netuid=n,
            name=(r["name"] or None),
            registered_at=r["registered_at"],
            mechanism=r["mechanism"],
            first_emission_block=r["first_emission_block"],
            subtoken_enabled=r["subtoken_enabled"],
            registration_allowed=r["registration_allowed"],
            emission_enabled=r["emission_enabled"],
            tao_in=r["tao_in"] / RAO,
            alpha_in=r["alpha_in"] / RAO,
            alpha_out=r["alpha_out"] / RAO,
            alpha_protocol=r["alpha_protocol"] / RAO,
            alpha_burned=r["alpha_burned"] / RAO,
            pending=pending / RAO,
            moving_price=r["moving_price_bits"] / 2**32,
            ema_halving_blocks=r["ema_halving_blocks"],
            miner_burned=r["miner_burned"],
            weights=_weights(r["emission_weights"]),
            gamma=[(target, share / U64_MAX) for target, share in r["gamma_emission"]],
            gamma_enabled=r["gamma_enabled"],
            recycle_owner_incentive=r["recycle_or_burn"] == 1,
            tempo=r["tempo"],
            last_epoch_block=r["last_epoch_block"],
            quote_weight=r["quote_weight"] / PERQUINTILL,
            tao_reservoir=r["tao_reservoir"] / RAO,
            alpha_reservoir=r["alpha_reservoir"] / RAO,
            fee_rate=r["fee_rate"] / 65535,
            root_prop=r["root_prop"],
            tao_in_emission=r["tao_in_emission"] / RAO,
            alpha_in_emission=r["alpha_in_emission"] / RAO,
            alpha_out_emission=r["alpha_out_emission"] / RAO,
            excess_tao=r["excess_tao"] / RAO,
            root_sell_tao=r["root_sell_tao"] / RAO,
        )
    snap.fetch_seconds = time.monotonic() - started
    snap.rpc_summary = rpc.stats.summary()
    log.debug("snapshot %d: %d subnets in %.2f s (%s)", number, len(snap.subnets),
              snap.fetch_seconds, snap.rpc_summary)
    return snap
