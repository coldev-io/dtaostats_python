# dtaostats backend (Python)

Writes `dtaostats.json` and `dtaostats.csv`, the two files dtaostats.io serves, for every
finalized block of a subtensor node. It loops by itself, one JSON per block, and models
the live runtime (spec 498, subtensor tag `v498`) in the runtime's own integer arithmetic.

- **Exact.** `python -m dtaostats --check` replays real blocks from their parent's state and
  compares every value with what the chain stored. On 18 blocks: 57,250 integers
  (rao and fixed-point bits), **0 mismatches** (see [Verify](#verify-against-the-chain)).
- **Same numbers as dtaostats.io** where the definitions are unchanged: same 132 rows in the
  same order, prices and pool columns to float rounding (≤ 4e-15 relative), and every
  difference listed with its reason (see [Differences](#every-difference-from-dtaostatsio)).
- **Standard library only.** No packages: `docker compose up -d` runs the code on the
  official `python:3.12-slim` image, no build step.
- **Light on the node.** One `state_queryStorageAt` per block (≈6,200 keys, 0.57 MB), plus
  the finalized-head poll. Nothing scales with hotkeys or UIDs.
- **Forecast horizons are settings** (`HORIZON_DAYS=1,7,28` by default), simulated block by
  block with the chain's rules (emission gate, injection cap, chain buys, gamma, balancer
  pools) in two worker processes.

## Run

```sh
docker compose up -d          # ./data/dtaostats.json and ./data/dtaostats.csv, every block
docker compose logs -f        # one line per block
```

The container uses host networking and reads `ws://127.0.0.1:9944`, the node on the same
machine (a subtensor node listens there by default). Another node:
`NODE_URL=ws://10.0.0.5:9944 docker compose up -d`. The process starts as root only to
switch to the owner of the data folder (`DATA_DIR`, default `./data`), then runs as that
user; the root filesystem is read-only. A healthcheck fails when `dtaostats.json` is older
than 5 minutes.

Without Docker (Python 3.10+, nothing to install):

```sh
python -m dtaostats                       # loop: every finalized block
python -m dtaostats --once                # the finalized head, with its forecast, then exit
python -m dtaostats --block 9651270 --node wss://archive.chain.opentensor.ai:443
python -m dtaostats --check               # verify the model on the finalized head
python -m dtaostats --check 9651271 9651240 --node wss://archive.chain.opentensor.ai:443
python -m dtaostats --compare --node wss://archive.chain.opentensor.ai:443   # vs dtaostats.io
```

`--compare` and the public endpoints are development tools; the service itself talks only
to `NODE_URL`. The public entrypoint keeps recent state only and answers HTTP 429 when busy:
use `wss://archive.chain.opentensor.ai:443` for past blocks. Every request is retried with
a growing pause (the `Retry-After` of a 429 when given), and the loop backs off up to 60 s
while the node is unreachable, keeping the last good files.

## Settings

Each is an environment variable (compose passes them through) and a flag.

| Variable | Flag | Default | Meaning |
|---|---|---|---|
| `NODE_URL` | `--node` | `ws://127.0.0.1:9944` | subtensor JSON-RPC: `ws://`, `wss://`, `http://` or `https://` |
| `OUT_DIR` | `--out` | `./data` (`/data` in Docker) | where the files go |
| `HORIZON_DAYS` | `--horizons` | `1,7,28` | forecast horizons in days (1-365) |
| `FORECAST_STEP` | `--step` | `1` | blocks per forecast step; `1` = every block, `20` = the old site's cadence (≈20x faster) |
| `ROOT_SELL` | `--root-sell` | `1.0` | share of root's dividend alpha sold when the epoch pays it (0-1) |
| `WORKERS` | `--workers` | `2` | forecast processes (the two scenarios side by side, or one after the other) |
| `KEEP_BLOCKS` | `--keep` | `0` | also keep each block's JSON as `blocks/<block>.json`, the newest N |
| `ALPHA_OUT` | `--alpha-out` | `chain` | `site` adds dtaostats.io's alpha_out constant back (see Differences) |
| `CATCH_UP_BLOCKS` | `--catch-up` | `20` | after a stall, write every missed block up to this many, else jump to the head |
| `POLL_SECONDS` | `--poll` | `2` | finalized-head poll interval |
| `LOG_LEVEL` | `--log-level` | `INFO` | |
| | `--no-forecast` | off | current-state columns only |

A bad value stops the start with one line naming it.

## Output

`dtaostats.csv` starts with today's 29 columns in today's order and formats (full-precision
numbers, 4 decimals for the `%` columns and `miner_burn`, rows sorted by price), followed by
new columns: `trading_price`, `moving_price`, `alpha_staked`, `registered_at_block`, `dereg`,
this block's emission terms (`emission_share`, `tao_emission`, `tao_injected`,
`alpha_injected`, `chain_buy_tao`, `alpha_emission`, `root_alpha`, `staker_alpha`,
`miner_alpha`, `root_share`), the subnet's split (`validator_slot`, `owner_slot`,
`miner_slot`), `alpha_burned_counter`, and `est_price_drop_<N>d%` per horizon. With other
`HORIZON_DAYS`, horizons other than 1, 7 and 28 add `price_drop_<N>d%` and
`yield_per_<N>d%`; the legacy drop columns keep their names and stay empty when their horizon
is not set. The 4-week columns always use a 28-day run.

`dtaostats.json` keeps `time` (write time), `block` and one `snN` object per subnet with
today's 15 keys first, in today's order. Each object then adds the CSV's new fields plus
`price_drop_pct`, `est_price_drop_pct` and `yield_pct` keyed by days, `emission_weights`
(burn, recycle, owner, validator, miner, gamma shares), `fast_moving_price`,
`immune_until`, `tempo`, `emitting`. Two objects follow the subnets: `totals` (block
emission, chain buys, injection, root's alpha in TAO, sum of moving prices and whether root
sells, the emission gate bar, `dereg_next`) and `meta` (block hash and time, spec version,
settings, forecast `from_block`/`age_blocks`/`run_s`, RPC usage, read and compute seconds).

Fields the Part 1 frontend reads (it fills extra columns when they are present), with
these exact names:

| Field | Where | Meaning |
|---|---|---|
| `moving_price` | `snN` | `SubnetMovingPrice`, the EMA that sets emission shares and the prune order |
| `registered_at` | `snN` | registration block as the site shows it, max(`NetworkRegisteredAt`, 4,920,350); the raw block is `registered_at_block` |
| `dereg` | `snN` | `"now"` for the subnet `get_network_to_prune` returns; for an immune subnet whose moving price is already below that one's, the hours until its immunity ends (`"9.3H"`, `"16H"`); else `""` |
| `emission` | top level | TAO emitted per block (0.5 since the halving) |
| `root_selling` | top level | TAO value per block of root's alpha (Σ root alpha × price); 0 while the sum of moving prices is ≤ 1 and the chain recycles it. 0.132 at 9,651,270, as the site's footer |
| `burned` | top level | TAO value per block of alpha burned or recycled: burn and recycle slots, the miner slot × `MinerBurned`, and gamma shares (bought and burned at their target). 0.079 at 9,651,270; the site's footer shows 0.078 from its own burn figures |
| `locked_increase` | top level | Σ `tao_locked` after the next block's hook (no trades) minus Σ `tao_locked` now. 0.177 at 9,651,270; the site's footer shows 0.124 from a formula that is not published |

`totals` also has `tao_in_total` and `tao_locked_total` (1,881,856.9 and 916,582.5 at
9,651,270, the site's footer to the last digit).

Before the first forecast finishes (about a minute after start) the drop and 4-week-net
cells are empty in the CSV and `null` in the JSON; afterwards every block shows the newest
finished forecast (`meta.forecast.from_block`, usually 4-5 blocks old). The last forecast is
kept in `state/forecast.json`, so a restart shows it at once. Files are written to a temp
name and renamed: readers never see half a file.

## Verify against the chain

`--check B` reads the state at B-1, applies B's block hook with `dtaostats/exact.py`, and
compares with the state the chain stored at B. `exact.py` is a port of the v498 source, in
the runtime's integer types bit for bit: `substrate_fixed` (U64F64, U96F32, I96F32, I32F32,
including its `log2`/`ln`/`exp`), `Perquintill`, and safe-bigmath's `pow_ratio_scaled`:

- `get_block_emission_for_issuance` (halvings), `get_subnets_to_emit_to`;
- `get_shares`: EMA-price shares, the `(1 - MinerBurned)` reweighting, the emission gate bar
  (re-ranked every 360 blocks, rank `EmissionBarRank`), the Hill gate `1/(1+(θ/s)^h)`,
  emission-disabled subnets;
- `get_subnet_terms`: injection capped at `RootProp × alpha emission`, excess TAO;
- `inject_and_maybe_swap`: the chain buy through the balancer swap, `adjust_protocol_liquidity`
  (weights and reservoirs);
- `emit_to_subnets`: the subnet's emission weights, root's cut off the validator slot, gamma
  shares, the root-sell flag;
- `drain_pending`: the epoch schedule with `MaxEpochsPerBlock`;
- `allot_gamma_emission`, `mint_gamma_emission_share`: an epoch's gamma conversion, the sale
  within the 2% floor (with the fee alpha sold for the block author), the buy and burn on the
  target within its 2% ceiling, the TAO/USD feed's age and the minimum gamma, all or nothing;
- `update_moving_price` (slow EMA, stored as I96F32), fast EMA, gamma price, `RootProp`.

Compared exactly on every subnet: `SubnetTaoInEmission`, `SubnetAlphaInEmission`,
`SubnetAlphaOutEmission`, `SubnetExcessTao`, the five pending emissions, `SubnetMovingPrice`,
`SubnetFastMovingPrice`, `SubnetGammaPrice`, `RootProp`, `SwapBalancer`, both reservoirs,
`LastEpochBlock`, `BlocksSinceLastStep`, `PendingEpochAt`, `UnconvertedGammaEmission`, and
`EmissionGateBar`. On subnets
no transaction traded in that block (`SubnetVolume` grew only by the chain buy) and with no
epoch payout, also `SubnetTAO`, `SubnetAlphaIn`, `SubnetAlphaOut`, `SubnetProtocolAlpha` and
`AlphaAssets.AlphaBurned`.

Results (archive node, 4 Dec 2026):

| Block | Spec | Values | Mismatches | Notes |
|---|---|---|---|---|
| 9,651,441 / 9,651,440 / 9,650,000 / 9,649,000 / 9,646,000 | 498 | 3,166-3,196 each | 0 | 43-45 chain buys each |
| 9,651,240 / 9,648,000 | 498 | 3,196 / 3,172 | 0 | gate bar refresh, epoch on sn107 |
| 9,651,271 / 9,647,000 / 9,645,555 / 9,644,444 / 9,643,333 | 498 | 3,161-3,191 | 0 | epochs on sn131, 27, 32, 63, 94 |
| 9,650,984 / 9,650,936 / 9,651,048 / 9,651,266 / 9,651,256 | 498 | 3,171-3,196 | 0 | epochs with gamma conversion: sn3→51, sn51→75, sn76→28 and 53, sn81→51, sn91→51 |
| 9,632,160 | 497 | 3,142 | 0 | gate bar refresh (the previous runtime) |
| **18 blocks** | | **57,250** | **0** | |

The model takes 15-30 ms per block. The forecast's float model is in turn checked against
`exact.py` (`tests/test_forecast.py`): over 360 blocks the pool prices agree to 1e-9
relative and the moving prices exactly, because the I96F32 floor of each block's EMA update is
reproduced (it is a real drift: about 1% of a moving price over four weeks).

## How the numbers are worked out

T = `SubnetTAO`, A = `SubnetAlphaIn`, O = `SubnetAlphaOut`, P = `SubnetProtocolAlpha`,
S = `TotalAlphaStaked`, H = S + P, q = the balancer's TAO weight (`SwapBalancer`); TAO and
alpha in units (rao / 1e9).

| Column | Formula |
|---|---|
| `price` | T / A |
| `trading_price` (JSON) | (1 - q) / q · T / A, the pool's spot price |
| `alpha_held`, `alpha_protocol` | H, P |
| `alpha_burned`, `alpha_burned%` | O - H, 100 (O - H) / O |
| `tao_locked`, `low_price` | T·A / (A + H - P), then / (A + H - P): the pool after every staker sold |
| `eq_price` | T·A / ((A + H) / 2)² |
| `liq_price` | T / H, or T / (A + H) for subnets registered after `TaoInRefundDeploymentBlock` |
| `tao_dereg_excess` | TAO a buyer could take by buying alpha until the pool price equals the liquidation value T'/(H + a), on the balancer pool |
| `root_prop` | R·w / (R·w + A + O), R = root's `SubnetTAO`, w = `TaoWeight` (the chain's `root_proportion`) |
| `yield_per_day%` | 100 · 7200 · alpha emission · (V - min(V, 0.4100023 · root_prop)) / S, V = the subnet's validator slot: what stakers receive, after root's cut; week, 4 weeks, year = 7, 28, 365.25 × |
| `price_drop_*` | 100 (1 - p_h / p_0) of the pool price in the root-selling forecast (negative = rises) |
| `net_yield_per_4week%` | ((1 + y28) (1 - d28) - 1) · 100 |
| `est_yield_per_4week%`, JSON `yield_4wpct` | the same with the drop of the scenario where miners sell too |
| `miner_burn`, JSON `burnpct` | 100 · `MinerBurned`; 0.41 · `MinerBurned` |
| `registered_at` | max(`NetworkRegisteredAt`, 4,920,350), as on the site; the raw block is `registered_at_block` |
| `dereg` | `get_network_to_prune`: lowest `SubnetMovingPrice` past `NetworkImmunityPeriod`, ties to the oldest |

Rows: started non-root subnets (`FirstEmissionBlockNumber` set), sorted by price.

## The forecast

`dtaostats/forecast.py` steps all subnets together, block by block, in the order of the
block hook (each step is the chain's rule in floating point; `exact.py` is the integer
reference it is tested against):

1. TAO emission from total issuance; shares from the moving prices, × (1 - MinerBurned),
   through the emission gate with the bar re-ranked every 360 blocks; disabled subnets' share
   to the rest. Shares therefore move every block as the moving prices follow the pools.
2. Injection capped at RootProp × alpha emission; the rest of the TAO buys alpha (chain buy,
   balancer swap); the balancer weight moves so the injection keeps the price.
3. Alpha emission split by the subnet's own emission weights (burn, recycle, owner,
   validator, miner, gamma); root's cut off the validator slot, or recycled while the sum of
   moving prices is at most 1 (it is 1.099 today, and selling pushes it towards 1).
4. Each subnet's epoch (`Tempo`, `LastEpochBlock`): the withheld miner share (`MinerBurned`)
   burned or recycled (`RecycleOrBurn`); gamma shares sold into the subnet's pool within the
   2% floor, the TAO buying the target's alpha within its 2% ceiling, that alpha burned; root's
   alpha sold (`ROOT_SELL`, fee-free as a root claim is); in the `est` scenario the miners'
   alpha sold too, with the swap fee.
5. Moving prices: slow EMA (with the I96F32 floor of each block), fast EMA, gamma price.

Nobody trades, stakes or unstakes. Two runs per forecast: root selling (drops, net yield) and
root + miners selling (`est_*`, `yield_4wpct`). 28 days with `FORECAST_STEP=1` take about 55 s
per run; the two run side by side (`WORKERS=2`).

Assumptions (each a chain input that only an outside actor provides):

- **Root selling.** On chain, root's alpha goes to the root validators at the epoch (take
  staked, the rest queued to their baskets) and is sold only when stakers `claim_root`.
  `ROOT_SELL=1` sells all of it when the epoch pays it, the old site's assumption (it sold
  every block); `0` shows the chain with no claims.
- **TAO/USD feed.** Gamma conversion needs a fresh oracle price; the forecast assumes the
  oracle keeps feeding.
- **Epoch payouts** keep the last epoch's `MinerBurned`; Yuma itself is not run, validators
  keep their weights.

## Every difference from dtaostats.io

`python -m dtaostats --compare` checks every column against the live files at the live
file's own block; `tests/test_site.py` does the same offline on the recorded block
9,651,270 (dtaostats.io's files of that block are in `tests/fixtures`).

Same definition, same numbers (132 of 132 rows, same order):

| Columns | Max relative difference |
|---|---|
| `registered_at`, `price`, `tao_in`, `alpha_in`, `alpha_protocol`, `trading_price` | 0 |
| `low_price`, `eq_price`, `alpha_held`, `alpha_in/alpha_held`, `tao_locked`, `liq_price` | ≤ 4e-15 (float rounding) |
| `low_price/price%`, `liq_price/price%` | identical text |
| `alpha_out`, `root_prop`, `alpha_burned`, `alpha_burned%` (with `ALPHA_OUT=site`) | ≤ 8e-13 / identical text |
| `tao_dereg_excess` | 2.6e-7 (identical where the weights are exactly 50/50) |

Deliberate differences:

| Column | dtaostats.io | here | Why |
|---|---|---|---|
| `alpha_out` (and `alpha_burned`, `alpha_burned%`, `root_prop`, yields) | `SubnetAlphaOut` + 17,473 on netuids 1-64, + 4,950 on 65, + 2,003 on 66, re-registered subnets included (sn7, sn16 …) | `SubnetAlphaOut` | the constant is a launch-era correction the chain has since made itself (`migrate_fix_rao_alpha_out_accounting`); added again it counts 17,473 α as burned that never was. `ALPHA_OUT=site` restores it. |
| `yield_*` | flat 0.41 validator share × (1 - root_prop) | the subnet's own validator slot less root's cut, `V - min(V, 0.4100023·root_prop)` | 38 subnets set their own split (emission weights); on the 94 with the default split the two agree to 5.6e-6 relative (0.41 vs the chain's 0.4100023) |
| `miner_burn`, `burnpct` | a burn share floored to 1/65535 (from the closed script), different on a few subnets | `MinerBurned`, the value the chain's emission shares use | at 9,651,270 they agree on 126 of 132 rows; the site shows 0, 0, 100, 0, 100, 0% on sn12, 43, 44, 57, 93, 120 where the chain withholds 99.4, 79.0, 0, 100, 2.0, 0.16% |
| `price_drop_*`, `net_yield_per_4week%`, `est_yield_per_4week%`, `yield_4wpct` | the old script's model (written before the emission gate, the injection cap and per-subnet splits) | the spec-498 rules above, root sold at each epoch | the owners asked for the live release; the gate and the injection cap change who gets emission. Median gap at 1 day 0.06 pp; larger for young subnets that the gate cuts as their price falls |
| `time` | write time | write time; the chain's own time is `meta.block_time` | unchanged meaning |

The site's columns `TH` … `gain140000` (a 3,000 TAO takeover scenario) were dropped by the
site itself before 4 Dec 2026 and are not written.

## Resources per block

Measured against the public finney node and on an AMD Ryzen 7 9700X:

| | |
|---|---|
| node calls | `chain_getFinalizedHead` + `chain_getHeader` per poll; per block one `state_queryStorageAt` (≈6,200 keys, 0.57 MB answer); `state_getKeysPaged` (netuid list) at start, when `TotalNetworks` changes and every 100 blocks; `state_getRuntimeVersion` every 100 blocks |
| time | read 0.6 s over the internet (a local node is faster); compute 0.03 s |
| forecast | 55 s per 28-day run per process, 2 processes, a new forecast about every 5 blocks; `FORECAST_STEP=20` takes ≈6 s |
| memory | 29 MB resident for the loop, ≈25 MB per forecast process |
| disk | `dtaostats.json` 255 KB, `dtaostats.csv` 85 KB; with `KEEP_BLOCKS=7200` one day of block JSONs is ≈1.8 GB |
| CPU | ≈2 cores while a forecast runs (the two scenarios), near idle otherwise |

## Tests

```sh
python -m unittest discover -s tests -t .      # offline, about 15 s
```

38 tests, no network: a recorded stand-in node (`tests/fakenode.py`) answers over HTTP and
WebSocket with the node's own recorded answers for blocks 9,651,270-9,651,271. They cover the
storage hashing and SCALE decoding, the fixed-point and big-number arithmetic (safe-bigmath's
own test vectors), the block replay against the chain (three recorded block pairs, one a gate
refresh, one an epoch with a gamma conversion), the comparison with dtaostats.io's files of block 9,651,270, the float forecast
against the exact model, the scenarios, the file formats and horizons, the loop, `--once` and
`--check` end to end, and the settings.

## Code

| File | |
|---|---|
| `dtaostats/rpc.py` | JSON-RPC over HTTP(S) and WebSocket (a small RFC 6455 client), batches, retries |
| `dtaostats/hashing.py`, `scale.py` | storage keys (xxHash64, blake2) and SCALE decoding |
| `dtaostats/chain.py` | what is read, one snapshot per block |
| `dtaostats/fixed.py` | the runtime's number types, transcendental functions, `pow_ratio_scaled` |
| `dtaostats/exact.py` | the v498 block hook, bit for bit |
| `dtaostats/verify.py` | `--check` |
| `dtaostats/forecast.py` | the price forecast |
| `dtaostats/metrics.py` | every column |
| `dtaostats/output.py` | JSON and CSV, atomic writes |
| `dtaostats/compare.py` | `--compare` with dtaostats.io |
| `dtaostats/service.py` | settings, loop, forecast workers, command line |

## Known limits

- Yuma is not run: an epoch's dividends, incentives, burns and the root basket queue are not
  modelled, so `--check` compares an epoch subnet's counters, schedule and prices but not its
  pool reserves, and the forecast withholds the last epoch's `MinerBurned`. The epoch's gamma
  conversion is modelled exactly (sale within the floor, buy and burn within the ceiling,
  the TAO/USD feed) and checked; the gamma deposit credit is assumed to succeed.
- The forecast's epochs ignore the per-block epoch cap (an epoch deferred by one block).
- `tao_dereg_excess` differs from the site's by up to 2.6e-7 relative where the pool weights
  are not exactly 50/50; the site's exact balancer variant was not recovered.
