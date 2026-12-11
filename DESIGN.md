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
subnet's epoch.

**One cycle per block.** Each block is read, its metrics computed and its
forecast simulated before anything is written, so every file holds one
block (`meta.forecast_block` = `block`). Measured in `--loop` against a
subtensor node reached through an ssh tunnel, on one core:

| | first output after start | each later block | forecast in that block's files |
| --- | --- | --- | --- |
| before (debaebe) | 12.0 s (read 4.5 s, forecast 7.4 s) | 0.86 s | the previous block's (a worker simulated it in 7 s) |
| **now** | **6.2 s** (read 4.9 s, forecast 1.3 s) | **2.05-2.34 s** (read 0.6-0.8 s, metrics + forecast 1.2-1.45 s) | **its own** |

The forecast got 5x faster because of the step schedule ("Step size" below),
and one einsum became a matmul. It runs in a thread (`cli.Forecaster`), so
the websocket keeps being served. Nothing is written for a block whose
document is incomplete (`output.check_complete`), and the previous files
stay. `--forecast-every N` trades consistency for CPU: it simulates every Nth
block only, and the files say which block (`meta.forecast_block`).

**Network.** The default node is `ws://127.0.0.1:9944`, and the compose
file uses the host network. The backend opens exactly one connection, a
websocket to that URL. The code has no other URL, no public fallback, no DNS
lookups for other names and no telemetry; `tests/test_complete.py` checks
the code and the compose file for other hosts. The healthcheck reads a local
file. Logs show node URLs as scheme://host:port only.

Measured on the image:
* **`docker compose up -d` with no settings**, the node forwarded to the
  host's 127.0.0.1:9944. strace attached to the container's process before
  its first connection and recorded `connect()` for about 16 blocks. There
  was one call, to 127.0.0.1:9944, and nothing else, DNS included. The
  container was healthy, with the first files 8.8 s after start and
  2.3-2.5 s per block.
* **`scripts/lockdown_check.sh`** (`DTAOSTATS_URL` set to the public archive
  for this test only, its IP pinned in /etc/hosts). The firewall let out
  only that IP:443. tcpdump started before the backend, and over 12 blocks
  it recorded one TCP SYN, to that address, and 0 UDP packets. The DROP
  counter stayed at 0. The other packets were ARP and the kernel's IPv6
  router solicitations. First files after 13.5 s (10.4 s read over the
  internet), then 2.7-3.2 s per block (read 1.1-1.3 s).
The storage layout is declared in `storage.py` and checked against the
spec-497 and spec-498 metadata (`tests/test_storage_schema.py`). `rpc.py` reconnects once
per dropped connection (`tests/test_rpc.py`).

**Dependencies.**
* websockets: JSON-RPC with pipelined requests.
* numpy: 128 subnets x 3 scenarios x 2,160 steps, with a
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

`simulate.py` steps to the longest `--horizons` entry (28 days by default)
with all subnets and scenarios in one numpy array. The steps are 10 blocks
to day 1, 60 to day 7 and 210 to day 28 ("Step size"). Each step does what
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
   epoch, all of it by default, wherever it is staked (`--miner-sell`).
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

### Step size

A step of k blocks applies k blocks of emission at the step's starting
prices, then sells and updates the EMAs in closed form. The 1-day numbers
are the most sensitive to this. Root dividends flush from the queues within
hours, and the basket admission check (±2 % against a 600-block EMA) is a
threshold, so a coarse step moves the selling in time. Later horizons
average this out. So `simulate.step_schedule` gives every horizon the same
number of steps as the first one has: `--step` 10 makes 720 steps to day 1,
then 720 steps of 60 blocks to day 7, then 720 steps of 210 blocks to
day 28. Steps are capped at `--max-step` 360 and end exactly on each
horizon. That is 2,160 steps instead of the 20,160 of a uniform 10-block
step.

Accuracy is measured against a 1-block step (201,600 steps, ~2 min). Each
cell gives the p90 / max absolute error over all 128 subnets, in percentage
points of the key (all are %). The time is the forecast on one core of this
box.

Block 9630140 (spec 497):

| step:max-step | forecast | drop 1d | drop 7d | drop 28d | yield 28d | net yield 28d | est yield 28d |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 20 fixed (before) | 5.59 s | 0.086 / 0.66 | 0.007 / 0.43 | 0.014 / 0.22 | 0.000 / 0.01 | 0.014 / 0.26 | 0.019 / 0.05 |
| 20:360 | 0.66 s | 0.086 / 0.66 | 0.034 / 0.69 | 0.035 / 0.38 | 0.001 / 0.02 | 0.038 / 0.44 | 0.064 / 0.17 |
| **10:360 (default)** | **1.21 s** | 0.058 / 0.44 | 0.017 / 0.55 | 0.022 / 0.29 | 0.001 / 0.01 | 0.023 / 0.34 | 0.044 / 0.12 |
| 5:360 | 2.44 s | 0.031 / 0.26 | 0.008 / 0.45 | 0.015 / 0.24 | 0.000 / 0.01 | 0.016 / 0.28 | 0.034 / 0.07 |

Block 9650386 (spec 498):

| step:max-step | forecast | drop 1d | drop 7d | drop 28d | yield 28d | net yield 28d | est yield 28d |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 20 fixed (before) | 5.85 s | 0.029 / 0.28 | 0.022 / 0.30 | 0.018 / 0.15 | 0.000 / 0.04 | 0.018 / 0.18 | 0.033 / 0.09 |
| 20:360 | 0.70 s | 0.029 / 0.28 | 0.067 / 0.63 | 0.043 / 0.30 | 0.001 / 0.09 | 0.048 / 0.35 | 0.084 / 0.21 |
| **10:360 (default)** | **1.31 s** | 0.014 / 0.14 | 0.051 / 0.58 | 0.034 / 0.27 | 0.001 / 0.08 | 0.035 / 0.32 | 0.085 / 0.20 |
| 5:360 | 2.52 s | 0.003 / 0.04 | 0.032 / 0.36 | 0.023 / 0.20 | 0.000 / 0.05 | 0.024 / 0.23 | 0.052 / 0.12 |

The default is more accurate than the old fixed 20-block step on the 1-day
drop and about as accurate on the rest, at 4.5x less time. The largest
errors fall on the subnets that drop most: a 28-day drop of 82.8 % is off by
0.29 points, which is 0.35 % relative. These errors are an order of
magnitude below the model's distance from the native runtime (next
section). With the no-root-sell scenario, every step size agrees to
≤ 0.01 points. The remaining error comes from the timing of root selling.
The `_no_root_sell` columns, and a fixed step (`--max-step 0`), reproduce
the old outputs exactly, as checked when the schedule was introduced.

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

These were measured with the old fixed 20-block step. The step schedule
moves single values by at most 0.6 points (above), which these medians do
not resolve. Method, causes and the remaining gaps are in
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

## Changing the chain logic

Each rule of the chain is one function or one numbered step, and its
docstring names the subtensor code it mirrors. A change in a rule means
editing that place and proving it with the check in the last column.

| rule (subtensor) | our code | proved by |
| --- | --- | --- |
| storage items, hashers, types | `storage.py` (`GLOBALS`, `SUBNET_MAPS`, `DOUBLE_MAPS`) | `scripts/storage_schema.py --compare A B`, `tests/test_storage_schema.py` |
| decoded state → per-subnet arrays, emission weights split, baskets | `model.py::build` | `tests/test_golden.py` (state metrics = dtaostats.io) |
| block emission, halvings (`block_emission.rs`) | `chain.py::block_emission_for_issuance` | replay check |
| emission shares, miner-burn scaling, Hill gate, gate bar (`subnet_emissions.rs`) | `chain.py::price_shares`, `scale_by_miner_burn`, `apply_emission_gate`, `emission_gate_bar` | replay check (TAO in, gate bar) |
| injection, alpha cap, chain buys (`run_coinbase.rs::get_subnet_terms`) | `chain.py::subnet_terms`, `root_proportion` | replay check (alpha in, excess TAO) |
| balancer pool (`swap/balancer.rs`) | `chain.py::balancer_price`, `tao_out_for_alpha`, `alpha_out_for_tao`, `weight_after_liquidity` | `tests/test_chain_math.py` |
| root share of the validator slot (`emission_weights.rs`) | `chain.py::root_emission_share` | `tests/test_golden.py` (recorded dividends) |
| basket flush checks (`basket_flush.rs`) | `chain.py::basket_admits` | `tests/test_chain_math.py` |
| moving and fast EMAs (`stake_utils.rs`) | `chain.py::update_moving_price`, `update_fast_price` | `tests/test_chain_math.py` |
| gamma conversion (`gamma.rs`) | `simulate.py::_gamma`, `_gamma_routes` | replay check (gamma subnets) |
| order within a block, epochs, sellers | `simulate.run`, steps 1-5 | `scripts/backtest.py`, golden file |
| dereg order (`root.rs::get_network_to_prune`) | `model.py::dereg_order` | `tests/test_golden.py` |

**The replay check.** `chain.next_block_emission` runs one coinbase from
the state at block B with the same functions the forecast uses. It is
compared, per subnet and in rao, with what the chain recorded at B+1.
`scripts/replay_check.py B1 B2 …` does this against an archive node and
exits 1 when an error exceeds the test bounds (1.5 rao TAO, 3.5 rao alpha).
`--save tests/fixtures/replay` keeps the pairs as offline fixtures for
`tests/test_replay.py`. So after a runtime upgrade:

1. diff the new tag against the tested one for the pallets listed above;
2. run `storage_schema.py --compare` across the upgrade block;
3. change the functions concerned;
4. replay blocks that the new runtime executed (with epochs and a gate-bar
   refresh among them), save a few as fixtures, and regenerate the golden
   file if the outputs moved on purpose;
5. bump `cli.TESTED_SPEC_VERSION`.

That is how 497 → 498 was done (previous section, about 40 minutes).

## Choices

Where the chain does not settle the answer, the default comes first and the
alternative is an option (README, "Choices"). The values used are written to
`meta.choices`.

1. **Root selling** (`--root-sell`, default 1): the fraction of root
   dividends reaching the baskets that is claimed and sold in the headline
   columns. The `_no_root_sell` columns use 0.
2. **Miner selling** (`--miner-sell`, default `all`): in the miners-sell
   columns (`est_yield_per_4week`, `yield_4wpct`) miners sell all the
   incentive an epoch pays them, as the original page assumed. `own-hotkey`
   sells only what lands on the miners' own hotkeys and keeps incentive
   autostaked to another hotkey. That was the default before this change; on
   subnets whose miners autostake everything elsewhere (sn58, sn120) the
   "miners sell" scenario then sold nothing: sn58 at block 9693197 showed
   +20.9 % instead of −33.3 %.
3. **Basket checks** (`--basket-check`, default `chain`): a root dividend
   reaches a validator's basket only when `basket_flush.rs` admits it (credits
   within 2 % of the fast EMA, out-of-band holdings under 0.1 % of NAV). While
   a subnet falls faster than its fast EMA, the baskets that own it keep their
   queues; they empty when the EMA catches up. At block 9693197 with miners
   selling, 77 % of flush visits are admitted on average, the queued alpha
   peaks at 2.3x its start, and every queue is empty by day 28. `off` flushes
   every queue on its visit; it changes `yield_4wpct` by less than 0.05 pp
   there, but releases the queues of block 0 on day 1.
4. **alpha_held** (`--alpha-held`, default `with-pending`); `staked-only`
   reproduces the original.
5. **alpha_burned** (`--alpha-burned`, default `conservation` = alpha_out −
   held). `counter` uses `AlphaAssets.AlphaBurned`, which is 1.4k-5.9k α
   higher on subnets registered before block 8.4M: their counters start from
   a reconstructed history (`migrate_backfill_historical_alpha_burned`).
6. **Yield denominator** (`--yield-base`, default `dividend-stake`, net of
   take). It matches the chain's last-epoch nominator dividends to 0.3 %
   (median). `all-staked` divides the slot by all staked alpha without take,
   as the original did, and reproduces its `yield_per_day` (median 0.9996).
7. **Takeover budget** (`--takeover-tao`, default 3000 τ).

## Open questions for the owners

1. What do `F` and `gain` compute?
2. Should alpha_burned show conservation or the chain counter?

(Root selling: the owners said it should be included, so the default stays
"all claimed and sold", with `_no_root_sell` alongside.)
