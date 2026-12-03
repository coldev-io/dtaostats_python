# The dtaostats model (subtensor spec 498)

What the backend reads, how it projects the chain forward, and what every
output field means. Source references are to
[opentensor/subtensor](https://github.com/opentensor/subtensor) at the
release running on finney (spec 498, live since block 9,638,795; what
`block_step` does is unchanged from spec 497, the release adds gamma transfers
and lets owners set burn and recycle, which the model reads as they are);
`C/` is `pallets/subtensor/src/coinbase/`.

## 1. What changed since the current dtaostats.io

The current site predates several runtime changes. They change the numbers,
not just the code:

| topic | current site | runtime now |
|---|---|---|
| pool | constant product (`x·y = k`) | balancer with weights `w_q` (TAO) and `w_b = 1 − w_q`; price `(w_b/w_q)·y/x` (`pallets/swap/src/pallet/balancer.rs`) |
| injection | moves the price | keeps the price, moves the weights; amounts that would push `w_q` outside [0.01, 0.99] wait in reservoirs (`impls.rs adjust_protocol_liquidity`) |
| chain buys | — | TAO emission above `root_prop × alpha emission × price` buys alpha into protocol ownership, fee free, every block (`C/run_coinbase.rs get_subnet_terms`) |
| emission shares | moving price shares | moving price shares × (1 − MinerBurned), then the Hill emission gate `s/(1+(θ/s)^h)`, θ = the 48th largest share, recomputed every 360 blocks (`C/subnet_emissions.rs`) |
| alpha split | fixed 18 / 41 / 41 | per-subnet emission weights `[burn, recycle, owner, validator, miner]` plus gamma shares; root's cut is `min(0.41·root_prop, validator share)` |
| root dividends | sold for TAO every block | paid into validators' baskets as alpha; **sold only when a staker claims** (`staking/claim_root.rs`, `basket_flush.rs`). Recycled instead when the moving prices sum to ≤ 1 |
| gamma | — | a subnet can route up to 10 % of its alpha per target to buy-and-burn other subnets' alpha at each epoch (`subnets/gamma.rs`); live on finney (e.g. sn3, 76, 81, 91, 93, 97, 120 → mostly sn51) |
| dissolution | one rule | subnets registered after `TaoInRefundDeploymentBlock` (8,334,450) pay holders `y/(x + H)`, older ones `y/H` |

Consequence: with nobody trading, prices only move through chain buys (up)
and gamma conversions (down for sources, up for targets). The price drop
columns of the current site were driven by automatic root selling, which no
longer exists; that risk is now in the *sell pressure* scenario (section 4).

## 2. Inputs

One snapshot per run, read at the finalized head with a single batched
`state_queryStorageAt` (all per-subnet keys are computed locally, so no key
listing is needed except for the subnet list and the small gamma backlog):

- globals: `TotalIssuance`, `TaoWeight`, `SubnetMovingAlpha`,
  `EmissionGateBar/Rank/Quantile/Exponent`, `NetworkImmunityPeriod`,
  `TaoInRefundDeploymentBlock`, `GammaEnabled`, `SubnetLimit`, `Timestamp::Now`;
- per subnet: `SubnetTAO`, `SubnetAlphaIn/Out`, `SubnetProtocolAlpha`,
  `AlphaAssets::AlphaBurned`, `SubnetMovingPrice`, `Swap::SwapBalancer`,
  `Balancer{Tao,Alpha}Reservoir`, `MinerBurned`, `SubnetEmissionWeights`,
  `SubnetGammaEmission`, `SubnetGammaEnabled`, epoch pots, `Tempo`,
  `NetworkRegisteredAt`, `FirstEmissionBlockNumber`, `SubtokenEnabled`,
  `NetworkRegistrationAllowed`, `SubnetEmissionEnabled`, `RecycleOrBurn`,
  `RootProp`, the identity name, and the per-block emission views used by
  `--verify`.

About 12 RPC calls and 0.6 MB per run (see `storage.py`).

## 3. The block loop (`simulate.py`)

Per block, in runtime order (`C/block_step.rs`):

1. `E = 1 τ / 2^⌊log2(1/(1 − I/21M))⌋` from total issuance (0.5 τ now).
2. Shares of emitting subnets: `m_i/Σm`, × `(1 − MinerBurned_i)`,
   renormalised, gated, emission-disabled subnets' share redistributed;
   `TAO_i = E·share_i`.
3. Alpha emission `ae_i = 1 α / 2^⌊log2(1/(1 − A_i/21M))⌋` with
   `A_i = alpha in + alpha out + alpha reservoir`.
4. `α_in = TAO_i/p`, capped at `rp_i·ae_i` with
   `rp_i = R·w/(R·w + A_i)`; capped TAO is the chain buy.
5. Chain buy, then price-neutral injection (weights updated, reservoirs).
6. Alpha out: burn and recycle slots, owner/validator/miner pots, root's cut
   (recycled if `Σ m ≤ 1`), gamma slot; withheld miner incentive is burned
   or recycled per `RecycleOrBurn`.
7. Gamma: the source sells its gamma alpha, the TAO buys and burns alpha on
   each target.
8. Moving price: `m += a·(min(p, 1) − m)`, `a = SubnetMovingAlpha·b/(b + H)`,
   kept on the I96F32 grid (2⁻³²).

`--step N` applies N blocks per step (default 20, as the current site).
Within a step amounts are applied as one swap; epoch payouts are spread
evenly instead of arriving every `tempo` blocks. Step 20 and step 5 give the
same 4-week prices to 1e-7 (see `tests/test_simulate.py`).

### Verification against the chain

The coinbase runs in `on_initialize`, before the block's extrinsics, so the
emission views the runtime stores for block N+1 (`SubnetTaoInEmission`,
`SubnetAlphaInEmission`, `SubnetExcessTao`, `SubnetAlphaOutEmission`,
`SubnetMovingPrice`, `EmissionGateBar`) depend only on the state after
block N. `python -m dtaostats --verify N` predicts them with `--step 1` and
compares, for every subnet:

```
TAO injected        131 subnets  max error      1 rao
alpha injected      131 subnets  max error     19 rao
chain buy TAO       131 subnets  max error      1 rao
alpha emitted       131 subnets  max error      0 rao
moving price        131 subnets  max error      1 ulp
emission gate bar     1 subnets  max error      0 (relative)
```

(1 rao = 1e-9 τ; 1 ulp = 2⁻³² τ/α. The alpha difference comes from the
runtime computing the gate's power in 32-bit fixed point.) The same check
runs offline in the test suite against a recorded block, so a runtime
change that breaks the model fails the tests once the fixture is refreshed
with `python -m tests.record_fixture <block>`.

## 4. Scenarios

- `no_trade`: nobody trades. This is the chain's own drift.
- `sell_pressure`: additionally every miner sells its incentive and root
  dividends are claimed and sold as they accrue (`--root-sell-share`, default
  1.0); the claimed TAO is restaked on root, which raises every root
  proportion a little. This reproduces the risk the current site shows
  through its (then automatic) root selling.

## 5. Output fields

`H` = alpha held = alpha out − burned alpha − epoch pots (protocol alpha
included, as on the current site); `P` = protocol alpha; `x`, `y` = alpha
and TAO in the pool.

| field | definition |
|---|---|
| `price` | balancer spot price |
| `moving_price` | `SubnetMovingPrice`: drives emission shares and the prune order |
| `low_price`, `tao_locked` | pool after all holders except the protocol sell `H − P` |
| `eq_price`, `equilibrium` | trade after which price = `y/H` (legacy liquidation price) |
| `liq_price` | `y/H`, or `y/(x + H)` for subnets registered after `TaoInRefundDeploymentBlock` |
| `tao_dereg_excess` | best profit from buying alpha now and being paid out at dissolution, under the subnet's own rule (0 for the newer rule) |
| `alpha_burned` | `AlphaBurned` (still counted in alpha out) |
| `root_prop` | `RootProp` |
| `tao_emission`, `chain_buy`, `alpha_emission` | per-block flows of the next block |
| `yield.*` | growth of one staked alpha over 1/7/28 days, compounding, dividends shared over all non-protocol held alpha (before validator take); `year` = 4-week × 365.25/28 |
| `price_drop.*` | `1 − p(t)/p(0)` in `no_trade` (negative = price rises) |
| `net_yield_4w` | `(1 + yield)(1 − drop) − 1` for 4 weeks, `no_trade` |
| `est_yield_4w` | same with the `sell_pressure` price |
| `miner_burn` | `MinerBurned` (% of miner incentive withheld by the owner) |
| `dereg` | `status`: `unfavorable` (newer dissolution rule) or `young` (< 1 year, no ownership takeover yet); `next`: the subnet a new registration would prune now (lowest moving price among non-immune subnets) |

Totals: `emission_per_block`, `chain_buys_per_block`,
`root_dividends_per_block` (τ value of root's alpha cut), `burned_per_block`
(τ value of alpha burned or recycled), `locked_increase_per_block` (change of
Σ τ locked over the first simulated day, per block).

## 6. What the projection keeps going, and what it holds constant

"Nobody trades" excludes trading, not the chain's other actors. The model
assumes they keep doing what they did at the snapshot:

| actor | assumption | why, and the trade-off |
|---|---|---|
| TAO/USD oracle | keeps feeding; gamma conversions keep succeeding | a gamma mint needs a feed at most 300 blocks old; on chain the oracle feeds continuously (the unconverted gamma backlog is empty at the snapshot). Without feeds every conversion would stop within an hour, which is not what "nobody trades" means. TAO/USD itself plays no part in the alpha amounts sold. |
| validators | keep setting the same weights | so the owner's `MinerBurned` and each subnet's emission weights stay as they are; they scale the emission shares. If validators stopped, they would fall past the activity cutoff within about a day and incentive would be paid differently, an artifact of the simulation rather than a forecast. |
| owners | change nothing (weights, burn, gamma shares, emission split) | owner decisions cannot be projected; holding them is the neutral choice. |
| registrations, dissolutions | none during the projection | they depend on users; dissolution follows the prune order shown in `dereg`. |
| root stakers | do not claim (`no_trade`) or claim and sell as dividends accrue (`sell_pressure`) | the two bounds of what root's dividends do to prices. |

Smoothed rather than modelled exactly: epochs (their timing is spread over
every step), the per-block epoch cap, gamma's 2 % sale floor and purchase
ceiling (rarely binding: conversions are small next to the pools), and
validator / childkey takes (yields are before take, as on the current site).
The native backend (Part 3) runs the runtime's own code for the same
projection and states how close this model gets.
