from .emission import Subnet, demand_shares
from .fixed import I64_MAX, Q32, Q64, U128_MAX, exp, ln, udiv, umul, whole_rao


def safe_pow(value: int, exponent: int) -> int:
    """coinbase/subnet_emissions.rs:181-194. U64F64 in/out; signed I32F32 inside."""
    logarithm = ln(min(I64_MAX, value >> 32))
    if logarithm is None:
        return 0
    h = min(I64_MAX, exponent >> 32)
    product = max(-I64_MAX - 1, min(I64_MAX, (h * logarithm) >> 32))
    power = exp(product)
    if power is None:
        power = ((1 << 31) - 1) * Q32
    return power << 32


def refresh_bar(height: int, shares: dict[int, int], bar: int, rank: int, quantile: int) -> int:
    """coinbase/subnet_emissions.rs:399-456. A zero candidate leaves storage intact."""
    if bar and height % 360:
        return bar
    ordered = sorted(shares.values(), reverse=True)
    candidate = 0
    if rank:
        positive = [share for share in ordered if share]
        if positive:
            candidate = positive[min(rank, len(positive)) - 1]
    else:
        cumulative = 0
        for candidate in ordered:
            cumulative = min(U128_MAX, cumulative + candidate)
            if cumulative >= quantile:
                break
    return candidate or bar


def apply_gate(
    shares: dict[int, int], bar: int, exponent: int
) -> tuple[dict[int, int | None], dict[int, int], bool]:
    """coinbase/subnet_emissions.rs:470-508. Return factors, normalized shares, restore flag."""
    if not bar:
        return {n: Q64 for n in shares}, shares.copy(), False
    factors = {}
    products = {}
    for n, share in shares.items():
        if share == 0:
            factors[n], products[n] = None, 0
            continue
        power = safe_pow(udiv(bar, share, 64), exponent)
        factor = udiv(Q64, min(U128_MAX, Q64 + power), 64)
        factors[n], products[n] = factor, umul(share, factor, 64)
    mass = min(sum(products.values()), U128_MAX)
    if not mass:
        return factors, shares.copy(), True
    return factors, {n: udiv(s, mass, 64) for n, s in products.items()}, False


def gate_and_awards(block: int, rows: dict[int, Subnet], *, credit_rao: int, bar: int,
                    rank: int, quantile: int, exponent: int) -> dict:
    """coinbase/subnet_emissions.rs:34-75,354-360. Input block B, allocation at start of B+1."""
    demand, root_allowed = demand_shares(rows)
    theta = refresh_bar(block + 1, demand, bar, rank, quantile)
    factors, gated, restored = apply_gate(demand, theta, exponent)
    enabled_sum = min(U128_MAX, sum(s for n, s in gated.items() if rows[n].emission_enabled))
    redistribute = any(not rows[n].emission_enabled for n in gated)
    awards = {}
    for n, share in gated.items():
        if redistribute:
            share = udiv(share, enabled_sum, 64) if rows[n].emission_enabled else 0
        award = umul(credit_rao * Q64, share, 64) >> 32
        awards[n] = dict(demand_share=demand[n], gate=factors[n], gated_share=gated[n],
                         emission_share=share, emission_enabled=rows[n].emission_enabled,
                         tao_award_q32=award, tao_emission_rao=str(whole_rao(award)))
    return {
        "observed": dict(label="OBSERVED", block=block, emission_gate_bar=bar,
                         emission_bar_rank=rank, emission_bar_quantile=quantile,
                         emission_gate_exponent=exponent),
        "next": dict(label="PROJECTED", block=block + 1, emission_gate_bar=theta,
                     gate_restored=restored, root_allowed=root_allowed, subnets=awards),
    }
