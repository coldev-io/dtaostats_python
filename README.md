# dtaostats: Python backend (coldev Part 2)

Reads a subtensor node and writes `dtaostats.json` and `dtaostats.csv` after every finalized
block: each subnet's current figures and a **no-trading forecast** for 1 day, 1 week and
4 weeks (configurable). The forecast is the chain's own `block_step` (runtime spec 498)
run forward in numpy, so chain buys, liquidity injection into the weighted pools, the
emission gate, gamma conversion and root dividends all behave as on chain.

- **Install:** `docker compose up -d`. Image: `python:3.12-slim` plus numpy, nothing else.
- **Node load per block:** 4 requests, 0.5 MB: a head check, the header, the subnet list and
  one batched `state_queryStorageAt` of ~5,500 values.
- **Speed:** both files are written about 1.4 s after the program sees a finalized block
  (table below).
- **Accuracy:** over 100 mainnet blocks, the modelled block N+1 matches the emission, payout
  and price values the chain stores, to the rao or bit-exact, on every subnet
  (`python -m dtaostats verify`, table below).

## Run

```sh
docker compose up -d          # node expected at ws://127.0.0.1:9944 (host networking)
ls out/                       # dtaostats.json  dtaostats.csv, rewritten every finalized block
docker compose logs -f        # one line per block
```

The program loops by itself, writes JSON and CSV together, and never leaves a partial file.
If the node stops answering it keeps the last pair and waits.

| Setting (environment) | Default | Meaning |
|---|---|---|
| `DTAOSTATS_NODE` | `ws://127.0.0.1:9944` | node URL (`ws://`, `http://` or `https://`); any full node works, an archive node is only needed for `--at` on old blocks |
| `DTAOSTATS_HORIZONS` | `1d,1w,4w` | forecast horizons: `b` blocks, `h` hours, `d` days, `w` weeks, or a plain block count |
| `DTAOSTATS_STEP` | `0` (automatic) | forecast step in blocks after the first block (see Accuracy) |
| `DTAOSTATS_OUT` | `/out` in the container (`./out` on the host) | output directory |
| `DTAOSTATS_LOG_LEVEL` | `INFO` | `DEBUG` adds per-step detail |
| `DTAOSTATS_UID`, `DTAOSTATS_GID` | `0` | user the container runs as (it holds no capabilities either way); `./out` must be writable by it |

Without Docker: `pip install numpy==2.5.5 && python -m dtaostats --node ws://127.0.0.1:9944 run`.

Other commands:

```sh
python -m dtaostats once [--at BLOCK] [--stdout]   # one pair (or the JSON on stdout), then exit
python -m dtaostats verify [--blocks N] [--at B]   # model each block from the one before; compare
python -m dtaostats health                         # exit 0 if the JSON is under 2 minutes old
python -m unittest discover -s tests               # offline tests on recorded mainnet blocks
```

**Build and runtime network.** Building pulls `python:3.12-slim` from Docker Hub
(`registry-1.docker.io`, `auth.docker.io`, `production.cloudflare.docker.com`) and numpy from
PyPI (`pypi.org`, `files.pythonhosted.org`). At runtime the only connection is the node. To
check, run the image with no network at all against recorded node answers (the command is
at the top of `tests/replay_server.py`).

## Output

`dtaostats.json` is keyed `sn<netuid>`, plus `time`, `block` and `meta`. Each subnet starts
with today's 15 fields in today's order; the CSV starts with today's 29 columns in their order.
New fields follow in both. Amounts are in TAO and alpha; prices are TAO per alpha.

| Group | Fields |
|---|---|
| Pool now | `price` (TAO in ÷ α in, as today), `trading_price` (the weighted pool's real price), `tao_in`, `alpha_in`, `pool_tao_weight`, `moving_price` (slow EMA, sets emission shares), `fast_price` |
| Supply | `alpha_out`, `alpha_held` (staked + protocol), `alpha_protocol` (bought by chain buys), `alpha_burned` (outstanding but in no stake), `alpha_ratio` |
| What-ifs | `low_price` and `tao_locked`: everything staked is sold into the pool; `eq_price`: pool α equals held α; `liq_price`: TAO in ÷ (α in + α held); `tao_dereg_excess`: what stakers get from a dissolution beyond selling everything |
| Emission | `root_prop`, `emission_share%`, `tao_emission_per_day`, `owner_cut%`, `validator_share%`, `miner_share%`, `gamma_share%`, `miner_burn`, `burnpct`, `tempo`, `emitting` |
| Forecast, per horizon `h` | `price_h`, `price_change_h%`, `yield_h%`, `moving_price_h`, `chain_buy_tao_h`, `root_sold_alpha_h`, `root_sold_tao_h`; with `est_`: the miners-sell scenario |
| Today's forecast columns | `yield_per_day/week/4week/year%`, `price_drop_one_day/one_week/four_weeks%`, `net_yield_per_4week%` (main scenario), `est_yield_per_4week%` = JSON `yield_4wpct` (miners sell) |

`meta` holds the block, runtime version, horizons, scenarios, step and timings.

Definitions that changed from today's site:
- **Every price uses the real pool.** Pools are weighted (balancer) pools, not x·y = k.
- **`low_price` and `tao_locked` sell staked α only.** Protocol α is never sold.
- **`burnpct` uses the subnet's real miner weight**, not a fixed 41%.
- **`tao_dereg_excess` follows the dissolution rule** (`remove_stake.rs:733`).
- **Yields count every α that starts earning during the horizon.** That makes them lower than
  today's yields, which divide by today's α held.

## The model

`block_step` (`coinbase/block_step.rs:7`) in the chain's order, one module per rule. All
references are to subtensor `release-498`.

| Step | Module | Chain source |
|---|---|---|
| TAO per subnet: EMA prices × (1 − MinerBurned) → Hill gate (bar = 48th share, every 360 blocks) → emission-enabled | `chain/emission.py` | `subnet_emissions.rs:34, 354-538` |
| `alpha_in = TAO / price`, capped at root proportion × α emission; the rest of the TAO is excess | `chain/emission.py` | `run_coinbase.rs:233` |
| Chain buy with the excess (fee-free), then liquidity that keeps the price (weight moves, reservoirs) | `chain/coinbase.py`, `chain/pool.py` | `run_coinbase.rs:94`; `swap/impls.rs:99`, `balancer.rs` |
| α emission split: burn, recycle, owner, validators minus root, miners, gamma; root α queued or recycled by the root sell flag | `chain/coinbase.py` | `run_coinbase.rs:313-406`, `emission_weights.rs:389` |
| Epoch scheduler: tempo, at most 2 epochs per block, Null consensus first, deferrals | `chain/epoch.py` | `run_coinbase.rs:417-551, 1290` |
| Epoch payout: MinerBurned share burned or recycled; stake credited; root dividends to baskets | `chain/epoch.py` | `run_coinbase.rs:1022`, `deferred_dividends.rs:167` |
| Gamma: allot, sell source α (fee, 2% floor), buy and burn target α (2% ceiling) | `chain/gamma.py` | `subnets/gamma.rs:306-391` |
| Slow EMA (2^-32 grid, as stored), fast EMA, gamma price | `chain/prices.py` | `stake_utils.rs:53-137` |

`chain/state.py` holds the state as numpy arrays over subnets; `snapshot.py` declares every
storage item read; `scale.py` decodes them from the runtime metadata, so no encoding is
hard-coded.

**Changing a chain rule.** Find the rule in the table, edit that module, and run
`python -m dtaostats verify --blocks 50`. A new storage item is one line in `snapshot.py`. If
the runtime drops an item, the program stops at startup and names it.

## Actors

The owner's brief: no trading, but the chain and its actors behave normally. Three things
needed a choice:

| Actor | Main scenario | Why, and the alternative |
|---|---|---|
| Validators | keep their weights: each epoch pays out like the last one (MinerBurned, miner/validator split) | Re-running Yuma needs every subnet's weights and bonds: much more node load, and without trading the outcome barely moves |
| Root stakers | claim and sell their root dividends **as soon as they are paid** (82%; the 18% validator take stays staked). The TAO is restaked on root, as `claim_root` does | Dividends go to baskets (`basket_flush.rs`) and are sold only when stakers call `claim_root`. Selling at once is the upper bound the owner asked for; nobody claiming is the lower bound. The baskets' existing stock is not sold (see Limits) |
| Miners | keep their incentive staked | the `est_` scenario: they sell every epoch's incentive. Their fee is re-sold into the same pool for the block author, so the pool sees the whole sale |
| TAO/USD oracle | keeps feeding the last price, so gamma keeps converting | If it stopped, every gamma conversion would fail after 300 blocks and the gamma α would pile up unconverted |
| Owners, registrations, dissolutions | none | stated as a limit |

## Accuracy

`verify` reads block N, models N+1 with the chain-only model (no actors), and compares
what the chain stored in N+1 before that block's transactions:

| Value stored in N+1 | Within tolerance | Tolerance | Worst difference |
|---|---|---|---|
| `SubnetTaoInEmission` | 13,200 / 13,200 | 1 rao | 1 rao |
| `SubnetAlphaInEmission` | 13,200 / 13,200 | 1 rao | 1 rao |
| `SubnetExcessTao` | 13,200 / 13,200 | 1 rao | 1 rao |
| `SubnetAlphaOutEmission` | 13,200 / 13,200 | exact | 0 |
| `PendingServerEmission`, `PendingValidatorEmission`, `PendingRootAlphaDivs`, `PendingOwnerCut`, `PendingGammaEmission` | 13,200 / 13,200 each | 1 rao | 0 |
| `SubnetMovingPrice` | 13,200 / 13,200 | exact (2^-32 grid) | 0 |
| `SubnetFastMovingPrice` | 13,400 / 13,400 | 1e-12 relative | 1.3e-15 |
| `RootProp` | 13,193 / 13,200 | 2^-32 | 1.3e-7 (7 values) |

Mainnet blocks 9,668,251–9,668,350, 132 emitting subnets (134 for the fast EMA); 1.4 ms of
model time per block. The 1-rao cases are float64 against the chain's fixed point at a
rounding boundary. `RootProp` is written after the block's root-basket flush
(`block_step.rs:30`), which recycles queued root dividends of hotkeys that left root; the
model does not run the flush (see Limits).

Pool reserves at N+1 include users' trades, so they are not compared. The fast EMA is
written from the post-coinbase spot price, so it checks the pool maths (to 1e-15).

Two details are reproduced for exactness:
- The emission gate's ln/exp uses log2(e) with 23 fraction bits, as substrate-fixed does.
- The slow EMA is truncated to the 2^-32 grid every block, as it is stored.

**Forecast step.** After the exact first block the forecast steps 20 blocks at a time for
a day, then 100. This is measured against a forecast stepped one block at a time:

| Step (blocks) | Horizon | Price change error, median / worst subnet (percentage points) | Yield error, worst (pp) | Time, one scenario* |
|---|---|---|---|---|
| 1 (reference) | – | – | – | 179 s |
| auto: 20, then 100 after a day (default) | 1d / 1w / 4w | 0.00007 / 0.028 · 0.0003 / 0.041 · 0.0003 / 0.009 | 0.006 | 3.0 s |
| 50 | 1d / 1w / 4w | 0.0001 / 0.055 · 0.0001 / 0.018 · 0.0001 / 0.006 | 0.003 | 4.3 s |
| 200 | 1d / 1w / 4w | 0.0007 / 0.39 · 0.0006 / 0.10 · 0.0006 / 0.025 | 0.013 | 1.2 s |

\* All four timed in one run on a shared 12-core machine under load (load average ~9); the
default takes 1.1 s per scenario on the same machine when idle. Measured from mainnet block
9,668,253, main scenario. The worst subnet is always one whose price
moves fast (a steep chain-buy curve). `DTAOSTATS_STEP` trades speed for these errors.

## Speed and node load

Every finalized block, 134 subnets, horizons 1d/1w/4w, both scenarios. Measured against the
public node `entrypoint-finney.opentensor.ai`, so reading includes an internet round trip; a
local node answers faster.

| Per block | Idle 12-core machine | Same machine, busy (load ~10) | Logged as |
|---|---|---|---|
| Read the block | 0.16 s | 0.19 s | `read_ms` |
| Forecast, two scenarios in parallel | 1.14 s | 2.6 s | `sim_ms` |
| Figures, JSON and CSV | 0.05 s | 0.06 s | `build_ms` |
| Write both files | 0.01 s | 0.01 s | `write_ms` |
| **Block seen → files written** | **≈ 1.4 s** | **≈ 2.9 s** | |
| Node requests | 4 | 4–5 | `rpc` |
| Data received | 528 KB | 528 KB | `kb` |

The 4 requests are a finalized-head check, the header, the subnet list (`state_getKeysPaged`)
and one batch of `state_queryStorageAt` with every item for every subnet. The program sleeps
until the next block is due and then checks the head once a second, so a late block costs one
extra check per second. The runtime metadata is read once at start and again after a runtime
upgrade. There are no subscriptions and no per-account reads. On one core the two scenarios
run one after the other (about 2.3 s idle).

## Limits

- **No trading, registrations, dissolutions or owner actions.** Already-queued limit orders
  or scheduler calls are not executed.
- **The existing basket stock is not sold.** Root dividends already in baskets or in the flush
  queue at the start would be sold at the first claim. Reading that stock needs the escrow
  share pools; it is left out.
- **Epochs repeat their last outcome.** The case where all incentive is zero (miners' budget
  goes to validators) is not detected.
- **The root-basket flush is not run.** On chain it recycles queued root dividends of
  hotkeys that left root; here they are sold like the rest. This is also why `RootProp`
  differs on 7 of 13,200 values in the accuracy check.
