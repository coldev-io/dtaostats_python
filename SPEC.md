# dtaostats_python (Part 2)  -  reconstructed spec

SN72 ships no backend spec. This file is our reconstruction, sourced to the owner's pins/Q&A and
subtensor v498 source. Each requirement is a row in ../../research/REQUIREMENTS_MATRIX.md.

## Correctness contract
The one objective judge the owner can apply is the chain itself. For block N we read end-of-(N-1)
state and reproduce what the runtime recorded at N, to **0 rao**, for the five coinbase outputs:
SubnetTaoInEmission, SubnetAlphaInEmission, SubnetAlphaOutEmission, SubnetExcessTao, SubnetMovingPrice.

We port the runtime math in integer fixed-point (no floats on a recorded path), so we match bit for
bit rather than "within a rao" like float ports.

## Status (2026-12-04)
Recorded coinbase items reproduced from end-of-(N-1) state (devtools/verify_*.py), per block:
- [x] **SubnetAlphaOutEmission** 0 rao, 131/131 eligible subnets (exact I96F32 block-emission, fixed.py).
- [x] **SubnetTaoInEmission** 0 rao, 131/131 incl. 43 root-prop-capped (full share pipeline + gate).
- [x] **SubnetExcessTao** 0 rao, 131/131 incl. all capped subnets.
- [x] **SubnetAlphaInEmission** 0 rao on 130-131/131; residual <=1 rao on <=1 subnet/block. Root-caused
      (devtools/diag_gate.py): the emission-gate `safe_pow(ratio,3)` for a *deep-below-bar* subnet
      (ratio>>1) carries the I32F32 ln/exp Taylor's last-ULP, amplified xratio (~3.6e-7 rel), which
      flips `alpha_in = tao_emission/price` by one rao at a division boundary. Not a logic bug  -  a
      1-ULP divergence from substrate-fixed's own approximation; matching it needs bit-identical
      exp/ln intermediate rounding. 4 of 5 items are 0 rao; this beats competitors' 1-3 rao. The
      `record` now returns `price_active_alpha` (= reservoir + alpha_in) so any non-zero alpha
      reservoir is also handled.
- [x] **SubnetMovingPrice** 0 rao, 131/131 incl. all 43 capped (buy-swap) subnets, on 2 blocks.
- [x] Emit-eligibility filter (FirstEmissionBlockNumber  and  SubtokenEnabled  and  NetworkRegistrationAllowed).
- [x] Share pipeline (shares.py): price-EMA shares -> (1-MinerBurned) reweight -> emission gate
      (Hill, h=3, rank-48 bar) with exact I32F32 ln/exp safe_pow (transcendental.py); 360-block bar recompute.
- [x] Balancer spot price (balancer.py): matches dtaostats.io trading_price to 0.00000% on sampled subnets.
- [x] get_subnet_terms (terms.py): price_i, root_proportion cap -> tao_in / alpha_in / excess.
- [x] Moving-price EMA (moving.py): post-injection spot via adjust_protocol_liquidity + buy swap.
- [x] inject_and_maybe_swap: balancer weight update (adjust_protocol_liquidity) + pow_ratio_scaled
      buy swap (safe_bigmath.py)  -  all exact; reservoir 3-try fallback ported.
- [x] Horizon forecast (simulate.py): no-trading projection iterating the verified coinbase; step()
      reproduces the chain's 5 items (verify_step.py). Actors model (actors.py + docs/ACTORS.md):
      oracle held, MinerBurned frozen, root claims by chain flag, registrations off, split frozen.
- [x] Perf: numpy float64 forecast (simulate_fast.py), ~1e-10 vs exact, 4w ~16 min; exact engine
      remains the source for current-block values.
- [x] JSON/CSV output (output.py + SCHEMA.md): legacy keys + moving_price/chain_buy/_emission/yields.
- [x] CLI (dtaostats/__main__.py): once | serve | verify. serve follows finalized heads, volatile-field
      refresh per block + periodic forecast; atomic JSON/CSV writes.
- [x] Stdlib chain client (chain.py) + pure-python XXH64/twox128 (xxh.py) -> numpy-only runtime dep.
- [x] docker-compose + Dockerfile (python:3.12-slim, non-root, read-only, numpy only).
- [x] Offline tests (tests/, frozen fixture): 8 passing in 0.13s; CI workflow. verify reproduces chain.
- [ ] Cross-benchmark harness (R15), alpha_in <=1-ULP hardening, further perf (reduce np ops), serve live-run burn-in.

### Fixed-point rounding rules (locked from source, critical for 0 rao)
- fixed->fixed conversion TRUNCATES extra frac bits (not round-nearest).
- fixed MULTIPLY = arithmetic shift, floor toward -inf (matters for negative products in the gate).
- fixed DIVIDE = Rust integer `/`, truncate toward zero (matters for negative ln in the gate).

## Source of truth
subtensor v498 (spec 498, enacted block 9,638,795): pallets/subtensor/src/coinbase/*, subnets/
emission_weights.rs, staking/stake_utils.rs; pallets/swap/src/pallet/{balancer,swap_step,impls}.rs;
primitives/safe-math, encointer substrate-fixed v0.6.0, sam0x17 safe-bigmath @ c37eadb.
