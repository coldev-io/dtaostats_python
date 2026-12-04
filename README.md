# dtaostats backend (Python) — minimal variant

Writes `dtaostats.json` and `dtaostats.csv`, the two files dtaostats.io serves, for every
finalized block of a subtensor node, modelling the live runtime (spec 498, subtensor tag
`v498`) in the runtime's own integer arithmetic.

This variant is built for the smallest footprint on the node and the host:

- **One request per block.** The node pushes each finalized header over the WebSocket
  (`chain_subscribeFinalizedHeads`); the block hash is computed from the header itself
  (blake2b-256 of its SCALE encoding), and the runtime version is read from
  `System.LastRuntimeUpgrade` in the same storage query. So a block costs exactly one
  `state_queryStorageAt` (≈6,200 keys, 0.57 MB). No polling.
- **One process, standard library only.** The loop and the forecast (a thread) share one
  ~30 MB Python process. No packages; `docker compose up -d` runs the code on the official
  `python:3.12-slim` image, no build step.
- **Coarser, faster forecast.** 20 blocks per step by default (dtaostats.io's own cadence):
  both 28-day scenarios take about 12 s of one core, so the forecast is at most a block or
  two old.
- **Exact current state.** `python -m dtaostats --check` replays real blocks from their
  parent's state and compares every value with the chain: 0 mismatches (see below).

The output, the checks and the block model are the same as in the other variants; what
differs is how the node is read and how the forecast is scheduled.

## Run

```sh
docker compose up -d          # ./data/dtaostats.json and ./data/dtaostats.csv, every block
docker compose logs -f        # one line per block
```

The container uses host networking and subscribes to `ws://127.0.0.1:9944`, the node on
the same machine. Another node: `NODE_URL=ws://10.0.0.5:9944 docker compose up -d`. An
`http://` URL also works; it then polls `chain_getFinalizedHead` every `POLL_SECONDS` and
costs three requests per block. The process starts as root only to switch to the owner of
the data folder, the root filesystem is read-only, and a healthcheck fails when
`dtaostats.json` is older than 5 minutes.

Without Docker (Python 3.10+, nothing to install):

```sh
python -m dtaostats                       # loop: every finalized block
python -m dtaostats --once                # the finalized head with its forecast, then exit
python -m dtaostats --block 9651270 --node wss://archive.chain.opentensor.ai:443
python -m dtaostats --check               # verify the model on the finalized head
python -m dtaostats --compare --node wss://archive.chain.opentensor.ai:443   # vs dtaostats.io
```

`--compare` and the public endpoints are development tools; the service talks only to
`NODE_URL`. The public entrypoint keeps recent state only and answers HTTP 429 when busy:
use `wss://archive.chain.opentensor.ai:443` for past blocks. Requests are retried with a
growing pause (a 429's `Retry-After` when given) and the loop reconnects with backoff.

## Settings

| Variable | Flag | Default | Meaning |
|---|---|---|---|
| `NODE_URL` | `--node` | `ws://127.0.0.1:9944` | subtensor node; `ws(s)://` pushes heads, `http(s)://` polls |
| `OUT_DIR` | `--out` | `./data` (`/data` in Docker) | where the files go |
| `HORIZON_DAYS` | `--horizons` | `1,7,28` | forecast horizons in days (1-365) |
| `FORECAST_STEP` | `--step` | `20` | blocks per forecast step (`1` = every block, ≈55 s per scenario) |
| `ROOT_SELL` | `--root-sell` | `1.0` | share of root's dividend alpha sold when the epoch pays it (0-1) |
| `KEEP_BLOCKS` | `--keep` | `0` | also keep each block's JSON as `blocks/<block>.json`, the newest N |
| `ALPHA_OUT` | `--alpha-out` | `chain` | `site` adds dtaostats.io's alpha_out constant back |
| `CATCH_UP_BLOCKS` | `--catch-up` | `20` | when finality jumps or the loop stalls, write the missed blocks up to this many (one `chain_getHeader` each), else jump |
| `POLL_SECONDS` | `--poll` | `3` | head poll interval for `http(s)` nodes |
| `LOG_LEVEL` | `--log-level` | `INFO` | |
| | `--no-forecast` | off | current-state columns only |

A bad value stops the start with one line naming it.

## Output

`dtaostats.csv` starts with today's 29 columns in today's order and formats, rows sorted by
price; new columns follow (`trading_price`, `moving_price`, `alpha_staked`,
`registered_at_block`, `dereg`, this block's emission terms, the subnet's split,
`alpha_burned_counter`, and `est_price_drop_<N>d%` per horizon). Horizons other than 1, 7 and
28 days add `price_drop_<N>d%` and `yield_per_<N>d%`. `dtaostats.json` keeps `time`, `block`
and one `snN` object per subnet with today's 15 keys first, then the new fields
(`price_drop_pct`, `est_price_drop_pct`, `yield_pct` keyed by days, `emission_weights`, …),
then `totals` and `meta` (block hash and time, spec version, settings, the forecast's
`from_block` and age, RPC usage, timings). Until the first forecast finishes (≈12 s after
start) the forecast cells are empty / `null`; the last forecast is kept in
`state/forecast.json` for restarts. Files are written to a temp name and renamed.

Log line per block, measured on the public node:

```
INFO block=9651482 subnets=133 read_s=0.59 compute_s=0.02 requests=1 kb=569 forecast_from=9651480
INFO forecast done from=9651482 run_s=5.7 wall_s=10.0 root_sold_tao=18805.2 miner_sold_tao=73237.6
```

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
| `price_drop_*` | 100 (1 - p_h / p_0), root-selling forecast |
| `net_yield_per_4week%`, `est_yield_per_4week%` | ((1 + y28)(1 - d28) - 1) · 100, without / with miners selling |
| `miner_burn`, `burnpct` | 100 · `MinerBurned`, 0.41 · `MinerBurned` |
| `registered_at` | max(`NetworkRegisteredAt`, 4,920,350), as on the site |

## The forecast

Every subnet is stepped together under the spec-498 rules in floating point: TAO emission
with halvings, EMA-price shares × (1 - MinerBurned) through the emission gate (bar re-ranked
every 360 blocks), injection capped at RootProp × alpha emission with the rest buying alpha
(chain buys on the balancer pool), the subnet's own emission split, root's cut (recycled
while the sum of moving prices is at most 1), and at each epoch the withheld miner share
burned or recycled, gamma shares converted within their 2% limits, and root's alpha sold
(`ROOT_SELL`); the `est` scenario also sells the miners' alpha. Moving prices keep the
chain's I96F32 floor per block. With `FORECAST_STEP=20` a step's 20 blocks of emission are
applied at once (the moving price is still updated block by block); against every-block
stepping on the recorded block this moves the worst subnet's drop by 0.05 pp at 1 day,
0.02 pp at 7 days and 0.6 pp at 28 days. Nobody trades; root claims, the TAO/USD feed and
validators' weights are held as they are (see the champion variant's README for the full
list of assumptions).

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
| price drops, net and est yields | the old script's model | the spec-498 rules, step 20 | the owners asked for the live release |

## Resources per block

| | |
|---|---|
| node | 1 request per block over `ws(s)` (`state_queryStorageAt`, 0.57 MB answer); +1 `chain_getHeader` per block finality skipped; +1 `state_getKeysPaged` every 100 blocks or when the subnet count changes. Over `http(s)`: 3 requests per block plus one poll every 3 s |
| time | read 0.6 s over the internet; compute 0.03 s |
| forecast | ≈6 s CPU per 28-day scenario with `FORECAST_STEP=20`, both in a thread (≈12 s wall) |
| memory | ≈30 MB, one process |
| disk | `dtaostats.json` 255 KB, `dtaostats.csv` 85 KB |

## Tests

```sh
python -m unittest discover -s tests -t .      # offline, about 17 s
```

41 tests against recorded chain state and a stand-in node (`tests/fakenode.py`) that answers
over HTTP and WebSocket, pushed finalized heads included: the one-request-per-block path,
walking back missed blocks, the header hash, the polled path, the block replay against the
chain (three recorded pairs, one with a gamma conversion), the comparison with dtaostats.io's files of block 9,651,270, the
forecast against the exact model, file formats, horizons, the settings.

## Known limits

- Yuma is not run: an epoch's dividends, burns and the root basket queue are not modelled,
  so `--check` compares an epoch subnet's counters, schedule and prices but not its pool
  reserves. Its gamma conversion is modelled and checked; the gamma deposit credit is
  assumed to succeed.
- `FORECAST_STEP=20` applies each step's emission at once; `1` gives the exact cadence at
  ≈20x the CPU.
- The forecast's epochs ignore the per-block epoch cap.
