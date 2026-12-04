from dataclasses import dataclass

from .amm import effective_moving
from .fixed import I128_MAX, Q32, Q64, U64_MAX, U128_MAX, log2, udiv, umul

SUPPLY = 21_000_000_000_000_000  # subtensor/src/lib.rs:1001-1003; coinbase/tao.rs:26
BASE_EMISSION = 1_000_000_000  # subtensor/src/lib.rs:1049-1051


def alpha_issuance(alpha_in: int, alpha_out: int, reservoir: int) -> int:
    """staking/stake_utils.rs:34-38. Each balance is u64 alpha rao."""
    return min(U64_MAX, alpha_in + alpha_out + reservoir)


def schedule(issuance: int) -> int:
    """coinbase/block_emission.rs:38-80. I96F32 divisions truncate before log2."""
    if issuance >= SUPPLY:
        return 0
    remainder = Q32 - (issuance << 32) // SUPPLY
    residual = log2((Q32 * Q32) // remainder, I128_MAX)
    if residual is None:
        return 0
    # residual.floor() is in [0,32] for this supply and u64 input.
    percentage = Q32 >> (residual >> 32)
    return (percentage * BASE_EMISSION) >> 32


def issuance_emission(block: int, total_issuance: int, balances_total_issuance: int,
                      alpha_in: int, alpha_out: int, alpha_reservoir: int) -> dict:
    """block_emission.rs:21-35, coinbase/tao.rs:246-259, run_coinbase.rs:248-253."""
    scheduled = schedule(total_issuance)
    credit = min(scheduled, max(0, SUPPLY - balances_total_issuance))
    issuance = alpha_issuance(alpha_in, alpha_out, alpha_reservoir)
    return {
        "observed": dict(label="OBSERVED", block=block, scheduled_tao_rao=str(scheduled),
                         alpha_issuance_rao=str(issuance)),
        "next": dict(label="PROJECTED", block=block + 1, block_credit_rao=str(credit),
                     alpha_emission_rao=str(schedule(issuance))),
    }


def root_proportion(root_tao: int, tao_weight_parts: int, issuance: int) -> int:
    """block_step.rs:89-97; subnets/emission_weights.rs:95-98. U96F32."""
    weight = udiv(tao_weight_parts, U64_MAX, 32)
    weighted_root = umul(root_tao * Q32, weight, 32)
    return udiv(weighted_root, min(U128_MAX, weighted_root + issuance * Q32), 32)


@dataclass(frozen=True)
class Subnet:
    networks_added: bool
    first_emission: int | None
    subtoken_enabled: bool
    registration_allowed: bool
    emission_enabled: bool
    mechanism: int
    moving_price: int   # SubnetMovingPrice, I96F32
    miner_burned: int   # MinerBurned, U96F32


def demand_shares(rows: dict[int, Subnet]) -> tuple[dict[int, int], bool]:
    """subnet.rs:56-60; subnet_emissions.rs:21-32,363-394,513-538; run_coinbase.rs:581-590."""
    prices = {n: effective_moving(n, row.mechanism, row.moving_price)
              for n, row in rows.items()
              if n and row.networks_added and row.first_emission is not None
              and row.subtoken_enabled and row.registration_allowed}
    total = sum(prices.values())
    # U64F64 Sum wraps at 2**128 raw bits, i.e. 2**64 whole price units.
    # The separate share denominator saturates (run_coinbase.rs:581-590, subnet_emissions.rs:363-394).
    root_allowed = (total & U128_MAX) > Q64
    shares = {n: udiv(p, min(total, U128_MAX), 64) for n, p in prices.items()}
    products = {n: umul(s, Q64 - min(Q64, rows[n].miner_burned << 32), 64)
                for n, s in shares.items()}
    mass = min(sum(products.values()), U128_MAX)
    if mass:
        shares = {n: udiv(s, mass, 64) for n, s in products.items()}
    return shares, root_allowed
