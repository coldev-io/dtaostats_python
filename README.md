# dtaostats backend (Python) — scenario variant

Writes `dtaostats.json` and `dtaostats.csv`, the two files dtaostats.io serves, for every
finalized block of a subtensor node, modelling the live runtime (spec 498, subtensor tag
`v498`) in the runtime's own integer arithmetic, and forecasts prices under several selling
scenarios at once.

This variant trades one pinned dependency (numpy) for a richer, faster forecast:

- **Scenarios as settings.** Who sells what is the one thing the chain does not decide, so
  it is a list: `SCENARIOS=root:1;est:1:1;hold:0;all:1:1:1` gives, per subnet and horizon, the
  price drop when root sells its dividends (`root`), when miners sell too (`est`), when nobody
  sells (`hold`), and when stakers sell their dividends as well (`all`). Any shares from 0 to
  1, any names. Today's columns read `DROP_SCENARIO` and `EST_SCENARIO`; every scenario also
  gets its own JSON object and CSV columns. Sales at the epoch, when the chain pays, or every
  block (`SELL_TIMING=block`, the old site's assumption).
- **Vectorized.** All scenarios and all subnets are one numpy array, stepped block by block:
  four 28-day scenarios take about 33 s on one core, against ≈55 s per scenario in pure Python.
- **Parallel.** `WORKERS` processes share the scenarios.
- **Exact current state.** `python -m dtaostats --check` replays real blocks from their
  parent's state and compares every value with the chain: 0 mismatches (see below). The
  vectorized forecast follows the exact block model to 1e-10 over 360 blocks.

The output's first 29 CSV columns and 15 JSON keys, the checks and the block model are the
same as in the other variants.

## Run

```sh
docker compose up -d          # builds once (python:3.12-slim + numpy), then every block
docker compose logs -f        # one line per block
```

The first `up` builds the image from the `Dockerfile`: the official `python:3.12-slim`
(pinned by digest) plus numpy 2.5.5 from a hash-pinned wheel; nothing is compiled. After
that the container needs no internet, only the node. It uses host networking and reads
`ws://127.0.0.1:9944`; another node: `NODE_URL=ws://10.0.0.5:9944 docker compose up -d`. The
process starts as root only to switch to the owner of the data folder, the root filesystem
is read-only, and a healthcheck fails when `dtaostats.json` is older than 5 minutes.

Without Docker (Python 3.10+):

```sh
pip install --require-hashes -r requirements.txt   # numpy, the one dependency
python -m dtaostats                       # loop: every finalized block
python -m dtaostats --once                # the finalized head with its forecast, then exit
python -m dtaostats --once --scenarios "root:1;half:0.5;hold:0" --drop-scenario root --est-scenario half
python -m dtaostats --check               # verify the model on the finalized head
python -m dtaostats --compare --node wss://archive.chain.opentensor.ai:443   # vs dtaostats.io
```

`--compare` and the public endpoints are development tools; the service talks only to
`NODE_URL`. The public entrypoint keeps recent state only and answers HTTP 429 when busy:
use `wss://archive.chain.opentensor.ai:443` for past blocks. Requests are retried with a
growing pause (a 429's `Retry-After` when given) and the loop backs off while the node is
unreachable, keeping the last good files.

## Settings

| Variable | Flag | Default | Meaning |
|---|---|---|---|
| `NODE_URL` | `--node` | `ws://127.0.0.1:9944` | subtensor JSON-RPC: `ws(s)://` or `http(s)://` |
| `OUT_DIR` | `--out` | `./data` (`/data` in Docker) | where the files go |
| `HORIZON_DAYS` | `--horizons` | `1,7,28` | forecast horizons in days (1-365) |
| `SCENARIOS` | `--scenarios` | `root:1;est:1:1;hold:0;all:1:1:1` | `name:root[:miner[:staker]]`, the shares of root dividends, miner incentive and staker dividends sold |
| `DROP_SCENARIO` | `--drop-scenario` | `root` | scenario of `price_drop_*` and `net_yield_per_4week%` |
| `EST_SCENARIO` | `--est-scenario` | `est` | scenario of `est_yield_per_4week%` and `yield_4wpct` |
| `SELL_TIMING` | `--sell-timing` | `epoch` | `epoch`: sold when the chain pays; `block`: root's alpha sold as it accrues each block |
| `FORECAST_STEP` | `--step` | `1` | blocks per forecast step (1 = every block) |
| `WORKERS` | `--workers` | `2` | forecast processes; the scenarios are split between them |
| `KEEP_BLOCKS` | `--keep` | `0` | also keep each block's JSON as `blocks/<block>.json`, the newest N |
| `ALPHA_OUT` | `--alpha-out` | `chain` | `site` adds dtaostats.io's alpha_out constant back |
| `CATCH_UP_BLOCKS` | `--catch-up` | `20` | write missed blocks up to this many, else jump |
| `POLL_SECONDS` | `--poll` | `2` | finalized-head poll interval |
| `LOG_LEVEL` | `--log-level` | `INFO` | |
| | `--no-forecast` | off | current-state columns only |

A bad value (a share outside 0-1, an unknown `DROP_SCENARIO`, …) stops the start with one
line naming it.

## Output

`dtaostats.csv` starts with today's 29 columns in today's order and formats, rows sorted by
price. New columns follow: `trading_price`, `moving_price`, `alpha_staked`,
`registered_at_block`, `dereg`, this block's emission terms, the subnet's split,
`alpha_burned_counter`, `est_price_drop_<N>d%`, and per scenario
`price_drop_<scenario>_<N>d%` and `net_yield_per_4week_<scenario>%`. Horizons other than 1,
7 and 28 add `price_drop_<N>d%` and `yield_per_<N>d%`.

`dtaostats.json` keeps `time`, `block` and one `snN` object per subnet with today's 15 keys
first, then the new fields, among them:

```json
"scenarios": {
  "root": {"price_drop_pct": {"1": 1.427, "7": 9.255, "28": 29.342}, "net_yield_4week": -19.90},
  "est":  {"price_drop_pct": {"1": 3.478, "7": 20.885, "28": 46.206}, "net_yield_4week": -39.02},
  "hold": {"price_drop_pct": {"1": 0.0, "7": 0.0, "28": 0.0}, "net_yield_4week": 13.36},
  "all":  {"price_drop_pct": {"1": 4.126, "7": 23.658, "28": 52.412}, "net_yield_4week": -46.06}
}
```

`meta.forecast` lists each scenario's shares and the TAO it sold over the run
(`sold_tao.root/miner/staker`), the forecast's `from_block`, age and run time. Until the first
forecast finishes (≈30 s after start) the forecast cells are empty / `null`; the last one is
kept in `state/forecast.json` for restarts. Files are written to a temp name and renamed.

Fields the Part 1 frontend reads (it fills extra columns when they are present), with
these exact names:

| Field | Where | Meaning |
|---|---|---|
| `moving_price` | `snN` | `SubnetMovingPrice`, the EMA that sets emission shares and the prune order |
| `registered_at` | `snN` | registration block as the site shows it, max(`NetworkRegisteredAt`, 4,920,350); the raw block is `registered_at_block` |
| `dereg` | `snN` | `"now"` for the subnet `get_network_to_prune` returns; for an immune subnet whose moving price is already below that one's, the hours until its immunity ends (`"9.3H"`, `"16H"`); else `""` |
| `emission` | top level | TAO emitted per block (0.5 since the halving) |
| `root_selling` | top level | TAO value per block of root's alpha (Σ root alpha × price), 0 while the chain recycles it; 0.132 at 9,651,270, as the site's footer |
| `burned` | top level | TAO value per block of alpha burned or recycled: burn and recycle slots, miner slot × `MinerBurned`, gamma shares; 0.079 at 9,651,270 (site: 0.078, from its own burn figures) |
| `locked_increase` | top level | Σ `tao_locked` after the next block's hook (no trades) minus now; 0.177 at 9,651,270 (site: 0.124, formula not published) |

`totals` also has `tao_in_total` and `tao_locked_total` (1,881,856.9 and 916,582.5 at
9,651,270, the site's footer to the last digit).

## Verify against the chain

`--check B` reads the state at B-1, applies B's block hook with `dtaostats/exact.py` (a
bit-for-bit port of the v498 coinbase, swap and moving-price code in `substrate_fixed`,
`Perquintill` and safe-bigmath arithmetic) and compares with what the chain stored at B: the
emission counters, the five pending emissions, the three moving prices, `RootProp`, the
balancer weight and reservoirs, the epoch schedule, `UnconvertedGammaEmission` and
`EmissionGateBar` on every subnet, an epoch's gamma conversion (sale within the 2% floor,
buy and burn on the target within its ceiling, the TAO/USD feed) included,
and the pool reserves, protocol alpha and burn counter on every subnet no transaction traded
in that block. Every compared value is an integer (rao or fixed-point bits).

| Block | Values | Mismatches | Notes |
|---|---|---|---|
| 9,651,441 / 9,651,440 / 9,650,000 / 9,649,000 / 9,646,000 | 3,166-3,196 each | 0 | 43-45 chain buys each |
| 9,651,240 / 9,648,000 | 3,196 / 3,172 | 0 | gate bar refresh |
| 9,651,271 / 9,647,000 / 9,645,555 / 9,644,444 / 9,643,333 | 3,161-3,191 | 0 | epochs on sn131, 27, 32, 63, 94 |
| 9,650,984 / 9,650,936 / 9,651,048 / 9,651,266 / 9,651,256 | 3,171-3,196 | 0 | epochs with gamma conversion: sn3→51, sn51→75, sn76→28 and 53, sn81→51, sn91→51 |
| 9,632,160 (spec 497) | 3,142 | 0 | gate bar refresh |
| **18 blocks** | **57,250** | **0** | |

The vectorized forecast is checked against `exact.py` (`tests/test_forecast.py`): over 360
blocks pool prices agree to 1e-9 relative and moving prices exactly (the chain's I96F32 floor
of each block's EMA update is reproduced). Against the pure-Python forecast of the champion
variant it agrees to 2.5e-13 over 28 days.

## How the numbers are worked out

T = `SubnetTAO`, A = `SubnetAlphaIn`, O = `SubnetAlphaOut`, P = `SubnetProtocolAlpha`,
S = `TotalAlphaStaked`, H = S + P, q = the balancer's TAO weight.

| Column | Formula |
|---|---|
| `price`, `trading_price` | T / A; (1 - q) / q · T / A |
| `alpha_held`, `alpha_protocol`, `alpha_burned` | H, P, O - H |
| `tao_locked`, `low_price` | T·A / (A + H - P), then / (A + H - P) |
| `eq_price` | T·A / ((A + H) / 2)² |
| `liq_price` | T / H, or T / (A + H) after `TaoInRefundDeploymentBlock` |
| `tao_dereg_excess` | TAO a buyer takes by buying alpha until the price meets the liquidation value, on the balancer pool |
| `root_prop` | R·w / (R·w + A + O), the chain's `root_proportion` |
| `yield_per_day%` | 100 · 7200 · alpha emission · (V - min(V, 0.4100023 · root_prop)) / S, V = the subnet's validator slot |
| `price_drop_*` | 100 (1 - p_h / p_0), `DROP_SCENARIO` |
| `net_yield_per_4week%`, `est_yield_per_4week%` | ((1 + y28)(1 - d28) - 1) · 100 for `DROP_SCENARIO` / `EST_SCENARIO` |
| `miner_burn`, `burnpct` | 100 · `MinerBurned`, 0.41 · `MinerBurned` |
| `registered_at` | max(`NetworkRegisteredAt`, 4,920,350), as on the site |

## The forecast

All scenarios × all subnets are stepped together, block by block, under the spec-498 rules
in floating point (the order of `block_step`): TAO emission with halvings; EMA-price shares ×
(1 - MinerBurned) through the emission gate, the bar re-ranked every 360 blocks; injection
capped at RootProp × alpha emission with the rest buying alpha (chain buys, balancer pool);
the subnet's own emission split; root's cut, or recycled while the sum of moving prices is at
most 1; at each epoch the withheld miner share burned or recycled, gamma shares converted
within their 2% limits, and the scenario's sales — root's alpha fee-free (a root claim is),
miners' and stakers' alpha with the swap fee; then the slow EMA (floored like the chain's
I96F32), the fast EMA and the gamma price.

A scenario changes prices, and prices feed back: lower moving prices lower a subnet's
emission share, and can push the sum of moving prices to 1, where the chain stops paying
root and recycles its share. Each scenario follows its own path: from block 9,651,530 root
sold 18,791 TAO over 28 days in `root`, but only 6,575 TAO in `est`, where the miners'
sales brought the sum of moving prices to 1 within days (sn86 above: `hold` keeps its price,
it has no chain buys).

Assumptions: nobody trades except the scenario's sellers; the TAO/USD oracle keeps feeding
(gamma needs it); each epoch withholds the last epoch's `MinerBurned`, i.e. validators keep
their weights.

## Every difference from dtaostats.io

Same definition, same numbers on all 132 rows in the same order (`--compare`,
`tests/test_site.py` on dtaostats.io's own files of block 9,651,270): `registered_at`,
`price`, `tao_in`, `alpha_in`, `alpha_protocol`, `trading_price` exactly; `low_price`,
`eq_price`, `alpha_held`, `alpha_in/alpha_held`, `tao_locked`, `liq_price` to ≤ 4e-15; the two
`%` ratios as identical text; `tao_dereg_excess` to 2.6e-7. Deliberate differences:

| Column | dtaostats.io | here | Why |
|---|---|---|---|
| `alpha_out` (and `alpha_burned`, `root_prop`, yields) | `SubnetAlphaOut` + 17,473 (netuids 1-64), 4,950 (65), 2,003 (66) | `SubnetAlphaOut` | the chain made that correction itself (`migrate_fix_rao_alpha_out_accounting`); `ALPHA_OUT=site` restores the site's figure, and then these columns match to ≤ 8e-13 |
| `yield_*` | flat 0.41 × (1 - root_prop) | the subnet's validator slot less root's cut | 38 subnets set their own split; the other 94 agree to 5.6e-6 (0.41 vs 0.4100023) |
| `miner_burn`, `burnpct` | a burn share floored to 1/65535, different on six subnets | `MinerBurned`, which the emission shares use | the chain's own figure |
| price drops, net and est yields | the old script's model, root sold every block | the spec-498 rules; the scenarios above, sold at the epoch (`SELL_TIMING=block` for every block) | the owners asked for the live release |

## Resources per block

| | |
|---|---|
| node | per block one `state_queryStorageAt` (≈6,200 keys, 0.57 MB answer) and the finalized-head poll (`chain_getFinalizedHead`, `chain_getHeader`); netuid list at start, on a subnet count change and every 100 blocks; runtime version every 100 blocks |
| time | read 0.6 s over the internet; compute 0.03 s |
| forecast | four 28-day scenarios ≈33 s on one core; with `WORKERS=2` (two scenarios each) ≈27 s wall, a new forecast every two or three blocks. The cost per step is mostly numpy's per-call overhead, so a worker's time grows slowly with its scenarios: more workers pay off for longer scenario lists |
| memory | ≈35 MB resident per process (the loop and each worker) |
| disk | `dtaostats.json` ≈335 KB with four scenarios, `dtaostats.csv` ≈100 KB |

## Tests

```sh
pip install --require-hashes -r requirements.txt
python -m unittest discover -s tests -t .      # offline, about 16 s
```

41 tests against recorded chain state and a stand-in node (`tests/fakenode.py`, HTTP and
WebSocket): the storage hashing and SCALE decoding, the fixed-point and big-number
arithmetic, the block replay against the chain (three recorded pairs, one with a gamma conversion), the comparison with
dtaostats.io's files of block 9,651,270, the vectorized forecast against the exact model,
scenario arrays against scenarios run alone, scenario ordering (more selling, lower prices),
sell timing, the settings, the file formats, the loop, `--once` and `--check` end to end.

## Known limits

- Yuma is not run: an epoch's dividends, burns and the root basket queue are not modelled,
  so `--check` compares an epoch subnet's counters, schedule and prices but not its pool
  reserves. Its gamma conversion is modelled and checked; the gamma deposit credit is
  assumed to succeed.
- The forecast's epochs ignore the per-block epoch cap.
- Needs numpy, installed when the image is built.
