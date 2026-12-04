# Design

dtaostats reads one block's worth of subtensor storage, computes the
dtaostats.io metrics from it, runs a 28-day "nobody trades" forward
simulation of the coinbase, and writes `dtaostats.json` / `dtaostats.csv`.
All chain logic mirrors subtensor **v498**, the Finney runtime since block
9638796. v497 is identical in everything we read ("Runtime upgrade 497 →
498" below). Paths are relative to `pallets/` and the same in both tags. Longer
derivations are in [docs/](docs/).

```
rpc.py      websocket JSON-RPC client, counts calls and bytes
scale.py    storage key hashing (twox, blake2) and the SCALE decoders we need
storage.py  which storage items are read, and how (one block hash, bulk queries, cache)
model.py    decoded state -> numpy column arrays for every started subnet
chain.py    float mirrors of the coinbase / emission / balancer / basket formulas
simulate.py vectorised forward simulation (all subnets x all scenarios at once)
metrics.py  per-subnet metrics + summary numbers
output.py   JSON/CSV rendering, atomic writes
cli.py      one-shot, daemon loop, offline replay
```

## Node usage

Every run reads at a single block hash (default: the latest finalized head).
Per-subnet maps are read by building each netuid's key, so their cost does
not grow with the number of accounts. Account-keyed maps are enumerated only
where needed. At most 4 requests are in flight.

In `--loop`, each new header arrives through `chain_subscribeFinalizedHeads`
(no polling). Each later block then makes three calls: `chain_getBlockHash`,
the gamma map's key listing, and one `state_queryStorageAt` (up to 12,000
keys) for the whole per-block state, which covers globals, per-subnet maps
and the known basket-queue rows. When an epoch ran, there are three more:
the new dividend rows are listed for those subnets, then one query fetches
their values, the earners' stake, new takes and the new queue rows. A change
in `TotalNetworks` or `System.LastRuntimeUpgrade`, both in the bulk read,
drops the cache. Takes, baskets, the miners' stake destinations and the
queue keys are read again hourly.

| public archive endpoint | calls | data | time |
| --- | --- | --- | --- |
| cold read (one-shot, first daemon block) | 94-160 | 19 MB | ~9 s read |
| each later block, before (head polled every 3 s) | 21 + ~8 | 2.75 MB | 2.0-2.7 s |
| **each later block, now** | **3 (10 with epochs)** | **1.25-1.5 MB** | **1.0-1.5 s** |

A cached read differs from a cold read at the same block only in the
yields (≤ 2e-4 relative), because the earners' stake is re-read at each
subnet's epoch. The block metrics take 0.01 s. The forecast takes ~7 s, so
it runs in a worker process (`cli.Forecaster`) rather than inline. Each
block uses the latest finished forecast, which is one block old in practice
(`meta.forecast_block`). Logs show node URLs as scheme://host:port only.
The storage layout is declared in `storage.py` and checked against the
spec-497 and spec-498 metadata (`tests/test_storage_schema.py`). `rpc.py` reconnects once
per dropped connection (`tests/test_rpc.py`).

**Dependencies.**
* websockets: JSON-RPC with pipelined requests.
* numpy: 128 subnets x 3 scenarios x 10,080 steps, with a
  validator x subnet basket matrix.

substrate-interface and bittensor would pull in dozens of packages for ~70
storage items with simple types. Python 3.12+ gets numpy 2.5, and 3.10/3.11
get numpy 2.2.6; both give the same test results.

## The four chain features

* **Chain buys.** Alpha injection is capped at root_prop · alpha emission.
  TAO emission that cannot be matched buys alpha from the pool, and the
  chain keeps that alpha as protocol alpha
  (`coinbase/run_coinbase.rs::get_subnet_terms`, `inject_and_maybe_swap`;
  `SubnetExcessTao`, `SubnetProtocolAlpha`). Code: `chain.py::subnet_terms`,
  simulation step 2. Shows in `chain_buy_tao`, `alpha_protocol`,
  `chain_buy_per_block` and every drop and yield.
* **eTAO.** The per-subnet emission weight vector
  `[burn, recycle, owner, validator, miner]` (`SubnetEmissionWeights`,
  `subnets/emission_weights.rs`, runtime v480/v481; the subtensor docs call
  it "Etao"). Root takes its baseline share off the top of the validator
  slot, min(V, V0 · root_prop) with V0 = (1 − 18 %)/2
  (`get_root_emission_share`). Code: `model.py` (`split`),
  `chain.py::root_emission_share`, simulation step 3. Shows in `*_share`,
  `root_share`, `burnpct` and the yields.
* **Gamma tokens.** Up to 10 % of a subnet's alpha emission per whitelisted
  target (`SubnetGammaEmission`) is sold on the source pool, and the TAO buys
  and burns the target's alpha (`gamma.rs::mint_gamma_emission_share`).
  Code: `simulate.py::_gamma`. Shows in `gamma_share`, `gamma_targets` and
  the drops of sources and targets.
* **Emission gate.** A Hill function of each subnet's price share against a
  bar refreshed every 360 blocks (`subnet_emissions.rs`, `EmissionGateBar`).
  Code: `chain.py::apply_emission_gate`, simulation step 1. Shows in
  `tao_emission` and `meta.emission_gate_bar`.

**Exactness** (`tests/test_replay.py`, `chain.next_block_emission`). Run one
coinbase from the state at block B and compare it per subnet with what the
chain recorded at B+1. Over four pairs, including the gate-bar refresh at
9633600, the worst errors are:
* `SubnetTaoInEmission`: 1.0 rao;
* `SubnetExcessTao`: 1.0 rao;
* `SubnetAlphaInEmission`: 2.8 rao (the pool price is truncated to U96F32,
  as in `get_subnet_terms`).

The recomputed `EmissionGateBar` equals the stored one to 2e-16 relative.

## Metrics

Units: TAO and alpha (not rao). x = `SubnetAlphaIn`, y = `SubnetTAO`,
w = the balancer TAO weight (`Swap.SwapBalancer`, Perquintill), w1 = 1 − w.
The pool is a Balancer weighted pool (`swap/src/pallet/balancer.rs`):
spot = (w1/w)·y/x, and selling dx alpha returns y·(1 − (x/(x+dx))^(w1/w)).
Every key, with its unit and source, is in [SCHEMA.md](SCHEMA.md).

*alpha_held* also counts alpha in `SubnetAlphaOut` that is not yet staked:
pending epoch emissions (`Pending*Emission`, `PendingRootAlphaDivs`,
`PendingOwnerCut`), queued basket credits and unconverted gamma. Without it,
`alpha_burned` would swing by up to one epoch of emission every tempo.
*Protocol alpha* is held but never sold. It is left out of the dump in
`tao_locked` / `low_price`, but it shares in a dissolution.

| column | formula |
| --- | --- |
| `eq_price` | spot where spot = liquidation price: x_eq = w1·(x + held), y_eq = y·(x/x_eq)^(w1/w) |
| `yield_per_day/week/4week%` | growth of a nominator's stake share in the simulation after 1/7/28 days |
| `yield_per_year%` | per-block nominator dividend · 7200 · 365.25 / dividend stake |
| `price_drop_one_day/one_week/four_weeks%` | 1 − simulated spot / spot now, root dividends claimed and sold |
| `net_yield_per_4week%` | (1 + 4w yield) · (1 − 4w drop) − 1 |
| `est_yield_per_4week%` | the same in a run where miners also sell |

*Per-block nominator dividend* = alpha emission · (V − root share) ·
(1 − take). It is shared over the alpha staked on the hotkeys that earned
dividends at the last epoch (`AlphaDividendsPerSubnet` > 0, summed
`TotalHotkeyAlpha`). The take is their dividend-weighted `Delegates` take
(`run_coinbase.rs::distribute_dividends_and_incentives`). Check: the
recorded dividends, grossed up by the takes, equal tempo · alpha emission ·
(V − root share) to 1e-5 on the median subnet.

**Takeover columns.** `TH` … `underwater` were reverse-engineered from the
original CSV. All of them are functions of the pool and the budget TH, with
t = TH/y, φ = min(5 %, t), s = t − φ and a = (1 − φ)^(1/w): `X1` = a/(a+s),
`X2` = (1+s)/(a+s), `adebt` = φ·x, and `abought` = x·X1·(1 − 1/X2) at
w = 0.5. They reproduce the original to ≤ 7e-10. `F` and `gain` are not
reproduced. What the data pins down about them, and the full table, is in
[docs/takeover-columns.md](docs/takeover-columns.md). `takeover_possible` /
`takeover_alpha` / `takeover_tao` give the chain's actual takeover rule.

`dereg_rank` mirrors `coinbase/root.rs::get_network_to_prune`. It covers
non-root subnets past `NetworkImmunityPeriod` at the next block, lowest
moving price first, with ties going to the earliest registration.
`dereg_next` is that function's pick.

## Simulation

`simulate.py` steps to the longest `--horizons` entry (28 days by default) in 20-block steps, all subnets and
scenarios as one numpy array, per step doing what
`coinbase/run_coinbase.rs::run_coinbase` does per block:

1. **Shares.** EMA price shares (`get_shares_price_ema`), scaled by
   1 − `MinerBurned` (`scale_price_shares_by_miner_burn`), then the gate
   s/(1 + (θ/s)^h). θ is re-ranked every 360 blocks
   (`maybe_update_emission_gate_bar`).
2. **Injection.** 0.5 τ/block x share. Alpha goes in at the current price,
   capped at root_prop x alpha emission, and the excess TAO makes a chain
   buy. The balancer reweights so that injection does not move the price
   (`balancer.rs::update_weights_for_added_liquidity`; reservoirs outside
   w ∈ [0.01, 0.99]).
3. **Alpha emission**, split by `SubnetEmissionWeights`:
   * burn stays in alpha_out and recycle leaves it;
   * root takes min(V, V0·root_prop) and enters the root pipeline;
   * if no miner earned incentive at the epoch, the miner slot goes to
     validators (`drain_pending`).

   Nominator dividends are shared over the earners' stake. That stake also
   grows by the root take and by the owner cut when the owner hotkey
   validates.
4. **Sellers.** Root dividends that reached a basket (scenario) and gamma
   shares are sold with the pool fee. Miner incentive is sold at each
   epoch, but only the share staked on the miners' own hotkeys
   (`--miner-sell`).
5. **Moving prices.** The slow EMA uses
   α = `SubnetMovingAlpha`·b/(b + `EMAPriceHalvingBlocks`)
   (`update_moving_price`). The fast EMA (half-life 600 blocks) anchors the
   basket price checks.

**Root dividends** accrue until the subnet's epoch. The validator's take is
then staked, and the rest is queued per validator. The flush deposits one
validator's whole queue per block, round-robin. A deposit is refused while
its credits are more than 2 % off their fast EMA, or while the basket holds
out-of-band subnets worth more than 0.1 % of its NAV
(`staking/basket_flush.rs::ensure_basket_dividend_price_impact`). Each
basket's holdings are read from the escrow account's stake. Details and
sources: [docs/root-dividends.md](docs/root-dividends.md).

Validators stay active ("nobody trades" is not "no validators"), and
dividends keep going to the stake that earned them.

| scenario | used for |
| --- | --- |
| root sells | `price_drop_*`, `yield_per_*`, `net_yield_per_4week` |
| root and miners sell | `est_yield_per_4week`, `yield_4wpct` |
| nobody sells | `*_no_root_sell` |

**Backtest** (`scripts/backtest.py`): over 9622940 → 9630140, simulated
chain buys matched the growth of `SubnetProtocolAlpha` to +0.35 % in total,
despite real trading. A 1-block step and a 20-block step agree to 0.01 %.

## Accuracy against the native runtime

The native backend (`dtaostats_native`) runs the v497 runtime itself on
empty blocks. Both forecasts start at block 9631100. Each cell gives the
median of native / this backend, its p10-p90, and the number of subnets
within 5 %:

| key | before (0c19b22) | now |
| --- | --- | --- |
| `price_drop_one_day` | 0.842 (0.80-1.05), 32/128 | 1.030 (0.98-1.06), 87/128 |
| `price_drop_one_week` | 0.991 (0.97-1.00), 118/128 | 0.989 (0.97-1.00), 118/128 |
| `price_drop_four_weeks` | 0.948 (0.92-1.02), 57/128 | 0.947 (0.92-1.02), 57/128 |
| `yield_per_4week` | 0.990 (0.86-1.00), 100/128 | 1.000 (0.99-1.00), 120/128 |
| `net_yield_per_4week` | 1.004 (0.92-1.08), 92/128 | 1.007 (0.90-1.10), 85/128 |
| `est_yield_per_4week` | 1.008 (0.69-1.39), 41/128 | 1.001 (0.96-1.11), 98/128 |

Method, causes and the remaining gaps are in
[docs/native-comparison.md](docs/native-comparison.md). Two gaps remain: the
4-week drop is ~5 % higher here, and on null-consensus subnets the native
yields include sole-member credits.

## Accuracy against dtaostats.io

At the same block (9630140), these agree exactly or to ≤ 1e-6 relative:
pool state, `liq_price`, `alpha_protocol`, `tao_dereg_excess` (on old-rule
subnets) and the takeover block (≤ 7e-10). The columns that differ, and
why, are in README "Differences from today's dtaostats". The per-key table,
with sources, is in
[docs/dtaostats-io-comparison.md](docs/dtaostats-io-comparison.md). The
yields differ by design: ours match what the chain paid nominators (ours /
paid dividends = 1.003, median), and `--yield-base all-staked` reproduces
the old definition (median 0.9996).

## Runtime upgrade 497 → 498

Finney set the spec-498 code in block 9638795 (`System.LastRuntimeUpgrade`
reads 498 from 9638796, the first block it ran). This section is based only
on `git diff v497 v498` of opentensor/subtensor (`pallets/`, `precompiles/`,
`runtime/src/`) and on our own code.

| change in 498 | where | do we read it? | effect on our numbers |
| --- | --- | --- | --- |
| gamma held at no hotkey; `deposit_gamma`, `withdraw_gamma`, `transfer_gamma` | new `GammaBalances` map, `subnets/gamma.rs` | no | none. It only moves gamma between holders. Gamma minting, `SubnetGammaEmission`, `SubnetGammaPrice`, `PendingGammaEmission` and `UnconvertedGammaEmission` are unchanged |
| `move_gamma` and hotkey swaps keep the stricter daily spend cap | `subnets/gamma.rs` | no | none (deposit caps) |
| coldkey swaps move gamma balances and count them as funds | `swap/swap_coldkey.rs` | no | none |
| hotkey swaps drop the old hotkey's pending weight commits instead of moving them | `swap/swap_hotkey.rs` (`WeightCommits`) | no | none on the coinbase. A swapped validator must commit again; weight setting is outside the model |
| dissolving a subnet clears its `GammaBalances` | `subnets/dissolution.rs` | no | none |
| runtime APIs `get_subnet_emission_weights_v2` (adds gamma shares) and `get_gamma_balances`; v1 deprecated | `rpc_info/`, `runtime/src/lib.rs` | no: we read `SubnetEmissionWeights` and `SubnetGammaEmission` storage | none |
| gamma precompile; the subnet precompile can set `SubnetGammaEnabled` and the emission weights v2 | `precompiles/` | no | none. A new way to call admin functions that v497 already had; we read the resulting storage every block |
| admin-utils docs: burn + recycle ≤ 33 %, gamma shares in the sum | comments only | – | none; `emission_weights.rs` already enforces this in v497 |
| proxy filters, EVM origin, hashed auth, benchmarks, `spec_version` | `runtime/src/` | no | none |

The diff is empty for `coinbase/` (emission shares, the gate, chain
buys), `epoch/`, `staking/` (takes, moving and gamma prices, root claims,
baskets), `subnets/emission_weights.rs`, `subnets/registration.rs`,
`subnets/subnet.rs`, `migrations/`, `pallets/swap` and
`pallets/alpha-assets`. In `subnets/gamma.rs` only the deposit, transfer
and swap code changed. The emission path (`allot_gamma_emission`,
`mint_gamma_emission_share`, `buy_and_burn_alpha`,
`gamma_emission_price_limits`) is identical.

What we checked:
* **Storage.** `scripts/storage_schema.py --block 9638794 --compare 9638800`
  resolves each item in the runtime metadata. All 70 items we read have
  the same hashers, modifier, default and type; the only new item is
  `GammaBalances`. The spec-498 fixture joins the spec-497 one in
  `tests/test_storage_schema.py`.
* **Coinbase.** `scripts/replay_check.py` ran on 26 block pairs that the
  498 runtime executed, from 9638796 to 9645945: 7 gate-bar refreshes, 17
  pairs with epochs (22 subnet epochs), and 10 gamma sources and targets
  in every pair. Worst errors: 1.0 rao TAO in, 1.0 rao chain buy, 3.45 rao
  alpha in, and 1.34 rao on the gamma subnets. The gate bar matches to
  2.2e-16. On the four spec-497 pairs: 1.0, 0.99 and 2.8 rao.
* **Live run.** On a 498 block the backend logs no warning, and the JSON
  says `"spec_version": 498`. The same holds in the Docker image in
  `--loop` (3 RPC calls per block after the first), and the container
  reports healthy.

What we changed: `TESTED_SPEC_VERSION` is now 498, and 497 is accepted
too (`cli.TESTED_SPEC_VERSIONS`), along with the docstrings, the schema
fixture, and five 498 replay fixtures. The model itself did not change.

The replay check did find one older gap, unrelated to 498. It is in the
replay predictor, not in the JSON. `chain.next_block_emission` capped alpha
injection with the stored `RootProp`. The coinbase writes that value before
the block's extrinsics, and `get_subnet_terms` recomputes it from the
current root stake and alpha issuance. On 9641880 and 9642334 root stake
had moved by about 3.5e-5, and on 9644322 sn120's alpha issuance had
moved, so the predictions were off by up to 510 rao TAO and 9,867 rao
alpha. The predictor now recomputes the value, as the forecast and the
metrics already did. Fixture 9641879 guards this.

## Choices

Where the chain does not settle the answer, the default comes first and the
alternative is an option (README, "Choices"). The values used are written to
`meta.choices`.

1. **Root selling** (`--root-sell`, default 1): the fraction of root
   dividends reaching the baskets that is claimed and sold in the headline
   columns. The `_no_root_sell` columns use 0.
2. **Miner selling** (`--miner-sell`, default `own-hotkey`): in the
   miners-sell columns, miners sell the incentive that lands on their own
   hotkey. Incentive autostaked to another hotkey, or added to a validating
   miner's own stake, is kept. `all` sells everything, as the original page
   assumed.
3. **alpha_held** (`--alpha-held`, default `with-pending`); `staked-only`
   reproduces the original.
4. **alpha_burned** (`--alpha-burned`, default `conservation` = alpha_out −
   held). `counter` uses `AlphaAssets.AlphaBurned`, which is 1.4k-5.9k α
   higher on subnets registered before block 8.4M: their counters start from
   a reconstructed history (`migrate_backfill_historical_alpha_burned`).
5. **Yield denominator** (`--yield-base`, default `dividend-stake`, net of
   take). It matches the chain's last-epoch nominator dividends to 0.3 %
   (median). `all-staked` divides the slot by all staked alpha without take,
   as the original did, and reproduces its `yield_per_day` (median 0.9996).
6. **Takeover budget** (`--takeover-tao`, default 3000 τ).

## Open questions for the owners

1. Which root-sell default: all, none, or a measured claim rate?
2. What do `F` and `gain` compute?
3. Should alpha_burned show conservation or the chain counter?
