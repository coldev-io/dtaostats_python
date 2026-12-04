# dtaostats_python (Part 2) — reconstructed spec

SN72 ships no backend spec. This file is our reconstruction, sourced to the owner's pins/Q&A and
subtensor v498 source. Each requirement is a row in ../../research/REQUIREMENTS_MATRIX.md.

## Correctness contract
The one objective judge the owner can apply is the chain itself. For block N we read end-of-(N-1)
state and reproduce what the runtime recorded at N, to **0 rao**, for the five coinbase outputs:
SubnetTaoInEmission, SubnetAlphaInEmission, SubnetAlphaOutEmission, SubnetExcessTao, SubnetMovingPrice.

We port the runtime math in integer fixed-point (no floats on a recorded path), so we match bit for
bit rather than "within a rao" like float ports.

## Status (2026-12-04)
- [x] Exact I96F32 block-emission (`dtaostats/fixed.py`): proven 0 rao for SubnetAlphaOutEmission on
      all 131 eligible subnets at blocks 9647400 and 9647674 (`devtools/verify_alpha_out.py`).
- [x] Emit-eligibility filter (FirstEmissionBlockNumber ∧ SubtokenEnabled ∧ NetworkRegistrationAllowed).
- [ ] get_subnet_terms: price_i, root_proportion cap → tao_in / alpha_in / excess.
- [ ] Balancer port (swap pallet): adjust_protocol_liquidity + pow_ratio_scaled → price_active split.
- [ ] Moving-price EMA (post-injection spot).
- [ ] Horizon simulation (1d/1w/4w), actors model, JSON/CSV output, serve loop, docker.

## Source of truth
subtensor v498 (spec 498, enacted block 9,638,795): pallets/subtensor/src/coinbase/*, subnets/
emission_weights.rs, staking/stake_utils.rs; pallets/swap/src/pallet/{balancer,swap_step,impls}.rs;
primitives/safe-math, encointer substrate-fixed v0.6.0, sam0x17 safe-bigmath @ c37eadb.
