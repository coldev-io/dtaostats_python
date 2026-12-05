"""Mutable chain state for the forward (no-trading) forecast: the per-subnet and global fields that
evolve under the coinbase. Loaded from a block hash via an injected reader, then advanced by
simulate.step()."""
from __future__ import annotations
from dataclasses import dataclass, field


@dataclass
class SubnetState:
    netuid: int
    mechanism: int
    alpha_in: int          # SubnetAlphaIn  (reserve)
    tao: int               # SubnetTAO      (reserve)
    alpha_out: int         # SubnetAlphaOut
    alpha_reservoir: int   # BalancerAlphaReservoir
    tao_reservoir: int     # BalancerTaoReservoir
    quote_weight: int      # SwapBalancer quote (Perquintill)
    moving_price: int      # SubnetMovingPrice (I96F32 bits)
    emission_weights: tuple # [burn, recycle, owner, validator, miner] in u64::MAX parts
    gamma_share: int       # sum of SubnetGammaEmission shares (u64 parts)
    miner_burned: int      # MinerBurned (U96F32 bits)  -- frozen actor
    tempo: int
    first_emission: int | None
    halving: int
    enabled: bool          # SubnetEmissionEnabled
    eligible: bool         # in subnets_to_emit_to
    last_epoch_block: int
    pending_server: int = 0   # accumulated miner-slot alpha awaiting epoch

    def alpha_issuance(self) -> int:
        return self.alpha_in + self.alpha_out + self.alpha_reservoir


@dataclass
class ChainState:
    block: int
    total_issuance: int
    tao_weight: int
    gate_bar: int
    gate_exp: int
    bar_rank: int
    moving_alpha: int      # SubnetMovingAlpha (I96F32 bits, global)
    root_tao: int          # SubnetTAO[0]
    subnets: dict = field(default_factory=dict)   # netuid -> SubnetState
