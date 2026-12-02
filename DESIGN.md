# Design

dtaostats reads one block's worth of subtensor storage, computes the
dtaostats.io metrics from it, runs a 28-day "nobody trades" forward
simulation of the coinbase, and writes `dtaostats.json` / `dtaostats.csv`.
All chain logic mirrors subtensor **v497** (the Finney runtime at the time of
writing); paths below are relative to that tag's `pallets/`.

```
rpc.py      websocket JSON-RPC client, counts calls and bytes
scale.py    storage key hashing (twox, blake2) and the SCALE decoders we need
storage.py  which storage items are read, and how (one block hash, bulk queries)
model.py    decoded state -> numpy column arrays for every started subnet
chain.py    float mirrors of the coinbase / emission / balancer formulas
simulate.py vectorised forward simulation (all subnets x all scenarios at once)
metrics.py  per-subnet metrics + summary numbers
output.py   JSON/CSV rendering, atomic writes
cli.py      one-shot, daemon loop, offline replay
```

## Node usage

Every run reads at a single block hash (default: the latest finalized head):

| step | calls |
| --- | --- |
| head + header + runtime version | 3 |
| enumerate `NetworksAdded` and four double maps (`state_getKeysPaged`, 1000/page) | 23 |
| all 14 globals + 43 per-subnet items for every subnet, built keys (`state_queryStorageAt`, 1000 keys/call) | 7 |
| double-map values, then `TotalHotkeyAlpha` + `Delegates` of the dividend earners | 26-30 |

That is **55-65 RPC calls, ~9 MB, ~4 s** on the public entrypoint, then
**~4.5 s CPU** for metrics and simulation: ~9 s per refresh at 132 subnets.
The daemon refreshes every 5 blocks (1 minute) by default. Per-subnet maps are
read by building the key for each netuid instead of enumerating, so their cost
does not depend on how many accounts are on the chain; only the account-keyed
maps that we really need are enumerated. At most 4 requests are in flight,
so the load on a shared endpoint stays modest. Every run logs its RPC count,
bytes and timings, and `-v` adds a per-method breakdown.

No runtime API calls and no metadata download: the storage layout (hashers,
types, defaults) is declared in `storage.py` and checked against the
spec-497 metadata in `tests/test_storage_schema.py`. A different
`specVersion` triggers a warning in the log.

## Dependencies

* **websockets**: the node speaks JSON-RPC over websockets. Pipelining
  several requests on one connection is what keeps a run at ~3 s.
* **numpy**: the simulation steps 128 subnets x 3 scenarios x 10,080 steps;
  in pure Python that takes minutes, vectorised it takes ~4 s.

We do not use substrate-interface, async-substrate-interface or bittensor.
They pull in dozens of packages (plus a Rust SCALE codec) and decode the
metadata on every connect, and we only need ~60 storage items with simple
types. The xxhash storage hasher is ~40 lines of pure Python, blake2 comes
with `hashlib`.

## The four chain features

The owners named four things the backend must follow. What each is in v497
and where it enters:

* **Chain buys.** When a subnet's TAO emission would inject more TAO than its
  alpha side may match (alpha injection is capped at root_prop · alpha
  emission), the excess TAO buys alpha from the pool and the chain keeps it as
  protocol alpha (`coinbase/run_coinbase.rs::get_subnet_terms`,
  `inject_and_maybe_swap`; `SubnetExcessTao`, `SubnetProtocolAlpha`). This is
  `chain.py::subnet_terms` and simulation step 2. It shows in `chain_buy_tao`,
  `alpha_protocol`, `chain_buy_per_block` and every drop and yield. A backtest
  is in Simulation.
* **eTAO.** This is the per-subnet emission weight vector
  `[burn, recycle, owner, validator, miner]` (`SubnetEmissionWeights`,
  `subnets/emission_weights.rs`, runtime v480/v481; the subtensor docs call
  it "Etao"). Root is paid its baseline share off the top of the validator
  slot, min(V, V0 · root_prop) with V0 = (1 − 18 %)/2
  (`get_root_emission_share`); alpha validators share the rest of the slot.
  It enters through `model.py` (`split`), `chain.py::root_emission_share`,
  simulation step 3 and the yield denominator. It shows in the `*_share`
  keys, `root_share`, `burnpct` and the yields.
* **Gamma tokens.** A subnet can direct up to 10 % of its alpha emission to
  each whitelisted target (`SubnetGammaEmission`). That alpha is sold on the
  source pool and the TAO buys and burns the target's alpha
  (`gamma.rs::mint_gamma_emission_share`). This is `simulate.py::_gamma`. It
  shows in `gamma_share`, `gamma_targets` and the drops of sources and targets.
* **Emission gate.** A Hill function of each subnet's price share against a
  bar that is refreshed every 360 blocks (`subnet_emissions.rs`,
  `EmissionGateBar`). This is `chain.py::apply_emission_gate` and simulation
  step 1. It shows in `tao_emission` and `meta.emission_gate_bar`. The test
  suite checks the shares against the TAO the chain emitted in the fixture
  block (≤ 1e-6 τ).

## Metrics

Units: TAO and alpha (not rao). x = `SubnetAlphaIn`, y = `SubnetTAO`,
w = the balancer TAO weight (`Swap.SwapBalancer`, Perquintill), w1 = 1 - w.
The pool is a Balancer weighted pool (`swap/src/pallet/balancer.rs`):
spot = (w1/w2)·y/x; selling dx alpha returns y·(1 - (x/(x+dx))^(w1/w2)).
Today every pool has w = 0.5, which reduces to constant product, but all
formulas use w.

Every key, with its unit, source and whether it is in the default JSON, is
in [SCHEMA.md](SCHEMA.md). This section covers what needs more explanation.

*alpha_held* counts alpha that is already in `SubnetAlphaOut` but not yet
staked: pending epoch emissions (`Pending{Server,Validator}Emission`,
`PendingRootAlphaDivs`, `PendingOwnerCut`, `PendingGammaEmission`), root
dividends queued for validator baskets (`PendingBasketDeposits`) and
unconverted gamma shares. It belongs to someone and will be staked at the
next epoch; without it `alpha_burned` would swing by up to one epoch of
emission on every tempo.

*Protocol alpha* (bought back by chain buys) is part of alpha_held, as in the
original, but is never sold, so it is excluded from the dump in
`tao_locked` / `low_price`; it does share in a dissolution.

### CSV columns of the original

`registered_at`, `eq_price`, `alpha_protocol`, the ratios (`low_price/price%`,
`alpha_burned%`, `liq_price/price%`) and `w2` are reproduced. Yields and
drops:

| column | formula |
| --- | --- |
| `eq_price` | spot at the pool state where spot = liquidation price: x_eq = w1·(x + held), y_eq = y·(x/x_eq)^(w1/w2) |
| `yield_per_day/week/4week%` | growth of a nominator's alpha stake in the simulation after 1/7/28 days (compounding, with the subnet's emission changing as prices move) |
| `yield_per_year%` | linear: per-block nominator dividend · 7200 · 365.25 / dividend stake |
| `price_drop_one_day/one_week/four_weeks%` | 1 - simulated spot / spot now, root dividends claimed and sold (see Simulation) |
| `net_yield_per_4week%` | (1 + 4w yield) · (1 - 4w drop) - 1 |
| `est_yield_per_4week%` | same, in a run where miners also sell all their incentive |
| `miner_burn` | 100 · `MinerBurned` |

The *per-block nominator dividend* is alpha emission · (V - root share) ·
(1 - validator take), divided over the alpha staked on the hotkeys that earned
dividends at the last epoch (`AlphaDividendsPerSubnet` > 0, summed
`TotalHotkeyAlpha`). V is the subnet's validator share
(`SubnetEmissionWeights`, default 41 %), the root share is
min(V, V0·root_prop) with V0 = (1 - 18 %)/2
(`subnets/emission_weights.rs::get_root_emission_share`), and the take is the
dividend-weighted `Delegates` take of those hotkeys
(`run_coinbase.rs::distribute_dividends_and_incentives`). Check against the
chain: the last epoch's recorded dividends, grossed up by the takes, equal
tempo · alpha emission · (V - root share) to within 1e-5 on the median
subnet.

### Takeover columns of the original CSV

The original CSV ends with a block of columns that have no description
anywhere on the site: `TH`, `TH0f`, `w2`, `X1`, `X2`, `stakef`, `phi`,
`adebt`, `abought`, `underwater`, `F`, `gain`, `gain100` … `gain140000`.
They were reverse-engineered from its 128 rows at block 9630140
(`tests/fixtures/dtaostats_io_9630140.csv`). All of them turn out to depend
only on the pool (alpha_in x, tao_in y, weight w) and a TAO budget TH; the
`gain<N>` columns are the same computation for TH = N, and `gain` = `gain3000`.

With t = TH/y, φ = min(5 %, t), s = t - φ and a = (1 - φ)^(1/w), which is
the inverse price factor of buying a fraction φ of the pool's alpha in a
balancer pool:

| column | formula | max error vs original |
| --- | --- | --- |
| `TH` | budget, 3000 τ (`--takeover-tao`) | exact |
| `TH0f` | t = TH / tao_in | exact |
| `w2` | balancer TAO weight | exact |
| `phi` | φ = min(0.05, t) | 1e-14 |
| `stakef` | s = t - φ | exact |
| `adebt` | φ · alpha_in | 1e-14 |
| `X1` | a / (a + s) | 3e-15 |
| `X2` | (1 + s) / (a + s) | 2e-16 |
| `abought` | alpha_in · (1 - (1-φ)^(1/(1-w))) · (X1/(1+s))^(1/(2(1-w))); at w = 0.5 this is alpha_in · X1 · (1 - 1/X2) | 7e-10 (exact at w = 0.5) |
| `underwater` | abought < adebt | 128/128 |

(Pools deviate from w = 0.5 by at most 2e-7, so how w enters the exponents
of `abought` cannot be told apart beyond 1e-9.)

`F` and `gain` are **not** reproduced. What the data does pin down:

* gain = tao_in · (1 - F) exactly (so gain is TAO, F a TAO ratio);
* for t ≤ 5 % (s = 0): F = 1 + t and gain = -TH, the whole budget is lost;
* for s > 0, F is one universal function of s: all 703 (subnet, budget)
  points collapse onto one curve. F tends to (1-φ)² for large s and has a shallow minimum
  of ~0.9017 near s ≈ 50;
* F ≈ X1·(1 + t) - D(s) where X1·(1+t) is a pro-rata share of the TAO pot
  y + TH; D is small (≤ 0.019), D(a+s) grows like φ(1-φ)a·ln((a+s)/a) for
  large s, which points at a continuous (integrated) process.

The best closed form found has a maximum error of 7e-5 in F (up to ~13 τ
of gain on the deepest pools), which is a fit, not their formula, so it is
not emitted. `takeover_possible` / `takeover_alpha` / `takeover_tao` give the
chain's actual takeover rule next to these columns.

### Added keys

Per-subnet and top-level additions are listed in [SCHEMA.md](SCHEMA.md).
`dereg_rank` mirrors `coinbase/root.rs::get_network_to_prune`: it covers all
added non-root subnets past `NetworkImmunityPeriod` at the next block, lowest
moving price first (the stable mechanism counts as 1.0), with ties going to the
earliest registration. `dereg_next` is that function's pick and can be a
subnet that has not started emitting yet. Subnets are listed once
`FirstEmissionBlockNumber` is set, as on dtaostats.io. The default JSON
carries the core keys (37 per subnet, about 140 KB); `--json-extras` adds
the emission and takeover diagnostics.

## Simulation

`simulate.py` steps 28 days forward in steps of 20 blocks, all subnets and
all scenarios as one numpy array, per step doing what
`coinbase/run_coinbase.rs::run_coinbase` does per block:

1. **Shares.** EMA price shares (`subnet_emissions.rs::get_shares_price_ema`)
   over emitting subnets, scaled by 1 - `MinerBurned` and renormalised
   (`scale_price_shares_by_miner_burn`), then the Hill emission gate
   s/(1 + (θ/s)^h) with h = `EmissionGateExponent` (`apply_emission_gate`).
   θ starts at the stored `EmissionGateBar` and is recomputed every 360
   blocks as the `EmissionBarRank`-th largest share (or the
   `EmissionBarQuantile` crossing) (`maybe_update_emission_gate_bar`).
   Subnets with `SubnetEmissionEnabled` = false get zero and the rest is
   renormalised.
2. **Injection.** TAO emission 0.5 τ/block x share. Alpha goes in at the
   current price, capped at root_prop x alpha emission; TAO that cannot be
   matched buys alpha from the pool (a chain buy, no fee) and the bought
   alpha becomes protocol alpha (`get_subnet_terms`, `inject_and_maybe_swap`).
   The balancer reweights so that injection does not move the price;
   liquidity that would push w out of [0.01, 0.99] is parked in the
   reservoirs (`balancer.rs::update_weights_for_added_liquidity`,
   `impls.rs::adjust_protocol_liquidity`).
3. **Alpha emission** per subnet from its alpha issuance (1 α/block, halving
   like TAO), split by `SubnetEmissionWeights`: burn stays in alpha_out,
   recycle leaves it, owner/validator/miner (minus `MinerBurned`) and gamma
   shares are held. Root takes min(V, V0·root_prop) off the validator slot;
   if the sum of EMA prices is ≤ 1 the root part is recycled instead
   (`get_network_root_sell_flag`). Root alpha then goes through the root
   dividend pipeline below.
4. **Sellers.** Root dividends that reached a basket (scenario), miner
   incentive (scenario) and gamma shares are sold into the pools with the
   pool fee. A gamma share's TAO buys and burns the target subnet's alpha
   (`gamma.rs::mint_gamma_emission_share`).
5. **Moving prices.** The slow EMA follows the new spot with
   α = `SubnetMovingAlpha`·b/(b + `EMAPriceHalvingBlocks`), spot clamped at 1
   (`stake_utils.rs::update_moving_price`). It feeds the next shares. The fast
   EMA (`SubnetFastMovingPrice`, half-life 600 blocks) anchors the basket's
   price check.

Validators stay active. Dividends keep going to the stake that earned them
at the last epoch, and validator take stays at its recorded value. Literally
replaying empty blocks would also drop every validator after `ActivityCutoff`
(no `set_weights`), which changes who earns what. "Nobody trades" does not
mean "no validators", and the native backend keeps its validators setting
weights for the same reason.

Scenarios (one run, three rows of the arrays):

| scenario | used for |
| --- | --- |
| root sells | `price_drop_*`, `yield_per_*`, `net_yield_per_4week` |
| root and miners sell | `est_yield_per_4week`, `yield_4wpct` |
| nobody sells | `*_no_root_sell` |

### Root dividends

The original page modelled root dividends as sold every block. In v497 the
chain sells nothing by itself. A root dividend passes through these stages
before anyone can sell it:

1. **Accrual.** Every block the root part of the validator slot is added to
   `PendingRootAlphaDivs` (`run_coinbase.rs::emit_to_subnets`).
2. **Epoch.** At the subnet's epoch (every `Tempo` blocks after
   `LastEpochBlock`, `drain_pending`), the pending amount is split over root
   validators. Each validator's take is staked to the validator itself and
   stays held. The rest is queued in `PendingBasketDeposits`
   (`distribute_dividends_and_incentives`, `enqueue_root_dividend`). The
   simulation reads the take per subnet from the last epoch:
   `RootAlphaDividendsPerSubnet` (after take) against the `Delegates` take,
   about 9 % in the median.
3. **Basket flush.** The flush credits one queued hotkey per block,
   round-robin (`staking/basket_flush.rs::flush_pending_basket_deposits_block`).
   Credits below `RootClaimableThreshold` and credits whose mint fails the
   price checks are re-queued, so the queue is much longer than one round:
   about 1,000 blocks of root dividends at block 9.63M (61 hotkeys). The
   simulation drains the queue first-order, with the time constant that keeps
   its current size steady (queue / inflow, by Little's law), and never
   faster than one round (hotkeys + 1 blocks).
4. **Price check.** A deposit is refused while the origin's spot is more
   than 2 % off its fast EMA (`basket_dividend_reference_value`,
   `ensure_basket_dividend_price_impact`). On a subnet whose price falls
   quickly, the basket stops taking dividends until the EMA catches up, so
   selling pressure limits itself. The simulation applies the check per
   subnet. On chain the 2 % budget is shared by one validator's whole batch,
   and holdings outside the band can stall the batch through a 0.1 % NAV
   budget; that coupling is not modelled.
5. **Claim.** Root stakers claim and sell basket alpha
   (`staking/claim_root.rs`). `--root-sell` is the share of what reaches the
   baskets that is assumed claimed and sold: 1 (the original's meaning) by
   default, 0 for the `_no_root_sell` columns.

Earlier versions of this backend sold every root dividend at accrual, take
included.

### Reconciliation with the native backend

The native backend (`dtaostats_native`) executes the v497 runtime on empty
blocks, with its own root-sell scenario (credits sold as they reach the
baskets). Its forecast was compared with this backend's previous version
from block 9630693. The table re-measures this backend on the same block:

| key | native | this backend, before | this backend, now |
| --- | --- | --- | --- |
| `yield_per_day`, median ratio to native | 1 | 1.000 | 1.000 (unchanged) |
| `price_drop_one_day`, median ratio native / this | | 0.83 (p10 0.79, p90 1.08) | about 0.89 (now/before median 0.932) |
| `price_drop_one_day` sn78 | 22.5 % | 36.0 % | 18.7 % |
| `price_drop_one_day` sn35 | 20.6 % | 26.9 % | 18.1 % |
| `locked_increase_per_block` | −0.0281 τ | −0.0275 τ | −0.0276 τ |

The "before" column reproduces the native backend's published numbers for
this backend exactly (sn78 36.0 %, sn35 26.9 %, −0.0275), so both runs start
from the same state. The native per-subnet output was not available here;
the "now" ratio is derived from the native ratio and this backend's own
change (0.83 / 0.932).

Two effects make up most of the gap:

* **Take.** The take, about 9 %, is never queued. Before, it was sold.
* **Price check.** On fast-falling subnets the basket refuses deposits. This
  explains the large cases (sn78, sn35).

The timing alone (accrual to epoch to queue) changes little over a day,
because a steady queue releases as much as it receives.

The remaining gap, about 10 % in the median, matches the batch coupling of
the price check, which is not modelled. On chain the queue grew from 65 to
112 τ of value between blocks 9622940 and 9630140. That is 6 % of the day's
root dividends that did not get through. On sn78 and sn35 the per-subnet
check is now slightly stricter than the chain's batch-level one.

**Validation.** `scripts/backtest.py` simulates from block A and compares
with the chain at block B. Over the day 9622940 → 9630140 the simulated
chain buys matched the actual growth of `SubnetProtocolAlpha` to +0.35 % in
total (median +0.4 % per subnet, p10/p90 −1.5 %/+3.3 %), despite real trading
in between. A step of 1 block and of 20 blocks give the same result to 0.01 %;
20 is the default.

## Accuracy against dtaostats.io

Same block, 9630140, both outputs computed from it (fixture
`tests/fixtures/dtaostats_io_9630140.json`; `tests/test_golden.py` checks
the exact rows automatically). 128 subnets on both sides.

| key | agreement | why it differs |
| --- | --- | --- |
| `price`, `trading_price`, `tao_in`, `alpha_in` | exact, 128/128 | |
| `liq_price` | exact (≤ 4e-15 relative), 128/128 | |
| `tao_dereg_excess` | equal (≤ 0.01 τ) on all 104 subnets with the old dissolution rule; 0 = 0 on 19 of the 24 others | for subnets with the alpha_in-diluted dissolution we report 0: buying then always lowers the payout per alpha. The original shows small positive values on 5 of them (sn7, 40, 86, 103, 130) |
| `alpha_protocol` | exact | |
| `alpha_out` | exact on 63 subnets | the original's value is higher by a fixed amount per netuid (17,473 α on netuids 1-64, 4,950 on 65, 2,003 on 66). We report `SubnetAlphaOut` as stored. The chain applied its own correction for the RAO-launch accounting issue in `migrate_fix_rao_alpha_out_accounting.rs` (doc comment lines 10-16; per-netuid amounts, applied at lines 106-125 only where `NetworkRegisteredAt` matches the affected generation; `HasMigrationRun` is set). The original's offset also appears on 13 netuids whose current subnet was registered after that issue (e.g. sn7, 9 days old) |
| `alpha_burned` | median 1.3 % | follows from `alpha_out`, plus the pending alpha we count as held |
| `root_prop` | exact on 45, median 5e-4 | the original computes it from its offset alpha_out; ours is the chain's `RootProp` (recomputed to 2e-9) |
| `alpha_held`, `alpha_ratio` | median 8e-5; exact with `--alpha-held staked-only` | pending alpha (up to one epoch of emission; 4.6 % on the 2-day-old sn78) |
| `tao_locked`, `low_price`, `eq_price` | median 4e-5 to 8e-5 | same formula, differ only through the pending alpha |
| `TH` … `underwater` (takeover block) | exact on the original's inputs (≤ 7e-10); `X1` on our own state ≤ 1e-9 | `F`, `gain*` not reproduced (see Takeover columns) |
| `miner_burn` | equal on 123 subnets | 5 subnets differ (e.g. sn44: original 100 %, chain `MinerBurned` 0); we use the value that drives emission |
| `burnpct` | equal on 68 subnets (default split) | the original uses a fixed 41 % miner share; we use the subnet's split and include burn/recycle shares |
| `yield_per_day%` | median 9.5 % lower | per-subnet split, root share min(V, V0·rp), validator take (median 9 %), and dividend-earning stake as denominator instead of fixed 41 %·(1 - rp) over all alpha held |
| `price_drop_*`, `net_yield_*`, `est_yield_*` | median 31 % (4w drop) | the old simulation predates miner-burn scaling, the emission gate (subnets below the bar get almost no TAO, so nothing offsets their sell pressure), the V0·rp root share, per-subnet splits, gamma and chain buys |
| summary: root selling | 0.1170 vs 0.117 τ/block | |
| summary: burned | 0.073 vs 0.085 τ/block | fixed 41 % miner share in the original |

## Choices

Where the chain does not decide the answer, the default is listed first and
the alternative is an option (README, "Choices"); the values used are written
to `meta.choices`.

1. **Root selling** (`--root-sell`, default 1): the fraction of root
   dividends reaching the baskets (after take, queue and price check; see
   Root dividends) that is assumed claimed and sold in the headline drop and
   yield columns. 1 keeps the original page's meaning; the `_no_root_sell`
   columns always use 0.
2. **alpha_held** (`--alpha-held`, default `with-pending`): include alpha
   already emitted but not yet staked; `staked-only` reproduces the
   original's alpha_held exactly.
3. **alpha_burned** (`--alpha-burned`, default `conservation`): alpha_out -
   held. `counter` uses `AlphaAssets.AlphaBurned`, which equals conservation
   to < 0.01 α on every subnet registered after block 9.0M but is 1.4k-5.9k α
   higher on subnets registered before 8.4M, whose counters start from a
   reconstructed history (`migrate_backfill_historical_alpha_burned`, block
   8,283,784).
4. **Yield denominator** (`--yield-base`, default `dividend-stake`): the
   stake of hotkeys that earned dividends at the last epoch, net of their
   take, which is what a nominator actually shares with. `held` divides by
   all alpha held without take, as the original did.
5. **Takeover budget** (`--takeover-tao`, default 3000 τ): TH of the takeover
   columns.

## Open questions for the owners

1. Which root-sell assumption should be the default (all, none, or a measured
   claim rate)?
2. What do `F` and `gain` compute? Everything else in that block is
   reproduced; their definition would let us add the last two.
3. Should alpha_burned show conservation or the chain counter?
