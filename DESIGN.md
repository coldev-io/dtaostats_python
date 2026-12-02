# Design

dtaostats reads one block's worth of subtensor storage, computes the
dtaostats.io metrics from it, runs a 28-day "nobody trades" forward
simulation of the coinbase, and writes `dtaostats.json` / `dtaostats.csv`.
All chain logic mirrors subtensor **v497** (the Finney runtime at the time of
writing); paths below are relative to that tag's `pallets/`. Longer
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

| read | cold (one-shot, first daemon block) | each later block (`--loop`) |
| --- | --- | --- |
| head, header, runtime version | 3 calls | 3 calls |
| 14 globals and 45 per-subnet items (`state_queryStorageAt`, 1000 keys/call) | 7 calls | 7 calls, registration data cached |
| basket queue, unconverted gamma (enumerated) | every run | every run |
| last epoch's dividends, earners' stake (`TotalHotkeyAlpha`) | whole maps | only subnets whose `LastEpochBlock` moved |
| takes, baskets (escrow `AlphaV2`), miners' `Keys` / `Owner` / `AutoStakeDestination` | every run | every hour |
| **total, public archive endpoint** | **160 calls, 18.8 MB, ~10 s** | **21-25 calls, 2.8 MB, 2.0-2.7 s** |

The daemon keeps the cache (`storage.StateCache`). A cached read 10 blocks
after a cold read matched a fresh cold read at that block (median
difference 0). The daemon processes every finalized block in order
(`--every 1`). The block metrics take 0.01 s. The ~7 s forecast runs in a
worker process (`cli.Forecaster`), and each block uses the latest finished
forecast, which is one block old in practice (`meta.forecast_block`). Each
run logs the endpoint, block and spec, then its RPC count, bytes and
timings. The storage layout is declared in `storage.py` and checked against
the spec-497 metadata (`tests/test_storage_schema.py`), so no metadata is
downloaded. `rpc.py` reconnects once per dropped connection, and its
back-off sleeps run outside the in-flight semaphore (`tests/test_rpc.py`).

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

Same block, 9630140, both outputs computed from it (fixture
`tests/fixtures/dtaostats_io_9630140.json`; `tests/test_golden.py` checks
the rows). 128 subnets.

| key | agreement | why it differs |
| --- | --- | --- |
| `price`, `trading_price`, `tao_in`, `alpha_in`, `alpha_protocol` | exact | |
| `liq_price` | ≤ 4e-15 relative | |
| `tao_dereg_excess` | ≤ 0.01 τ on the 104 subnets with the old dissolution rule | under the alpha_in-diluted rule, buying always lowers the payout per alpha, so we report 0 |
| `alpha_out` | exact on 63 | the original adds a fixed amount per netuid (17,473 α on 1-64). We report `SubnetAlphaOut` as stored; the chain applied its own per-netuid fix (`migrate_fix_rao_alpha_out_accounting.rs`, lines 106-125) |
| `alpha_burned` | median 1.3 % | follows from `alpha_out`, plus pending alpha counted as held |
| `root_prop` | median 5e-4 | ours is the chain's `RootProp`; the original derives it from its offset alpha_out |
| `alpha_held`, `alpha_ratio` | median 8e-5; exact with `--alpha-held staked-only` | pending alpha |
| `tao_locked`, `low_price`, `eq_price` | median 4e-5 to 8e-5 | pending alpha |
| takeover block | ≤ 7e-10 | `F`, `gain*` not reproduced |
| `miner_burn` | equal on 123 | we use the `MinerBurned` that drives emission |
| `burnpct` | equal on 68 | the original uses a fixed 41 % miner share |
| `yield_per_day%` | median 6.2 % lower; `--yield-base all-staked` median 0.9996, 92/128 within 1 % | validator take and dividend-earning stake as base (chain-realised: ours / paid dividends = 1.003 median) |
| `price_drop_*`, `*_yield_*` | median 31 % (4w drop) | the old simulation predates miner-burn scaling, the gate, the V0·rp root share, gamma and chain buys |
| root selling, burned | 0.1170 vs 0.117, 0.073 vs 0.085 τ/block | fixed 41 % miner share in the original |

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
