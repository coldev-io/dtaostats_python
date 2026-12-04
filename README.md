# dtaostats (Python backend)

The backend of the dtaostats rebuild: a Python 3.12 service, standard library only, that writes for every finalized
Bittensor block the two files dtaostats.io serves, `dtaostats.json` and `dtaostats.csv` (today's keys and columns in
today's order, plus the v497 chain features as new keys), and keeps that block's JSON; beside it, a forecast runs the
chain forward and fills today's forecast columns. Each block is read at one hash with a strict SCALE reader, computed
with ports of the v497 chain code (`dtaostats/chain`) and checked against the chain's runtime calls. docs/design.md
has the design: the choices, the checks, what a run reads, the forecast's model and runner, every log line, the layout.

## Quick start

On the machine that runs your subtensor node (its JSON-RPC on port 9944):

    docker compose up -d

This builds both images and starts the project `coldev-p2`: the writer (`backend`) and the page (`web`, the
frontend's image) on port 8080. The writer reads `http://127.0.0.1:9944` (host networking, no port of its own) and
writes every finalized block in order, one INFO line a block, into the shared volume `data` (`/data`):

    dtaostats.json                   the newest block; the page serves it, and the CSV, read-only
    dtaostats.csv                    the newest block as CSV
    blocks/dtaostats-<block>.json    each block's JSON, the newest 7,200 (one day; Resources)
    state/loop.json                  the newest block written, {"block": N}: a restart resumes after it
    state/forecast.json              the newest finished forecast: a restart shows it at once

Another node: `NODE_URL=http://<host>:9944 docker compose up -d` (Configuration); `ws://`, `wss://` and a bare
`<host>:9944` (for example `0:9944`) work too. Another port for the page: `PORT=8081 docker compose up -d`.
`docker compose down` stops all reads.

## At a glance

What you see, and when, after `docker compose up -d`:

| when | what |
|---|---|
| at start | no file until the first forecast run has finished (The forecast) |
| then every block (one every 12 s) | the current columns, read and computed fresh for each finalized block, and every forecast cell from the newest finished run |

Why the forecast takes this long: it runs the chain forward every block with the chain's own integer arithmetic, exact
to the rao, and Cross-check measures how closely a second implementation agrees with it.

| | measured on golden block 2 (Resources) |
|---|---|
| update frequency | Every finalized block: its fields take 0.1 s of computing after the reads. The forecast is its own cycle, one run at a time from the newest block written, and a file keeps the last finished run whole until the next one reaches its last horizon. For faster refreshes, set fewer horizons: `HORIZONS=7200` gives a new 1-day forecast about every 200 s, `HORIZONS=7200,50400` a new 1-day and 1-week one about every 23 minutes, and the forecast columns of the horizons left out stay empty. |
| node use | The default node is the one on this machine, `http://127.0.0.1:9944` (compose; the code itself has no default). A block is 3 POSTs (16 requests, 0.628 MB received), all read at that block's hash, so no file mixes two blocks. `REQUEST_SPACING` paces them: 0 s by default on your own node, at least 2 s on the public endpoints. |
| install | `docker compose up -d` builds two images: the writer on `python:3.12-slim` and the page on `nginx:1.30.8-alpine-slim`, both pinned by digest. The writer uses the Python standard library only, with 0 packages to install; the tests add pytest 9.2.0 and its 4 dependencies, all hash-pinned (Tests). |
| logging | One INFO line per block: the block number, the POSTs and requests, MB received, the read, compute and total seconds, the forecast's age, the rows, the self-check result and the count of undefined values (Logs). docs/design.md lists every WARN and ERROR line. |

## What the owners asked for

| the owners' words (their answers to our questions, 2026-12-02) | where it is met |
|---|---|
| "Scheme is free eventually, feel free. This is just a starting point; bw compatibility helps." | today's 15 JSON keys and 48 CSV columns in today's order, new keys beside them, the modelling choices as settings |
| "Current live release is target. Dtaostats as it runs does not take them into account." | built for runtime 497 (`spec=497` in the start line); another version is detected and logged |
| "Current dtaostats does 1 day, 1 week and 4 weeks. Ideally these are just config params." | `HORIZONS`, default `7200,50400,201600` (The forecast) |
| "Our own local archive node. Next to my own node, same machine as long as it can handle it, or a machine next to it connected with 1 gbit." | `NODE_URL`, by default the node on this machine; Resources gives what a block costs |
| "Loop by itself ideally. We want native also for speed. One json per block would be perfect." | the loop, one JSON per block in `blocks/`, and the forecast in child processes beside it |

## What is the same, what is new

The same: the started non-root subnets in ascending price (128 rows at block 9,631,888, the site's rows in the site's
order), today's 15 JSON keys and 48 CSV columns in today's order and types, each computed the way the site computes
it unless a modelling choice below says otherwise. At that block, with the default choices, `price`, `trading_price`,
`low_price`, `tao_in`, `alpha_in`, `alpha_held`, `alpha_ratio`, `tao_locked`, `liq_price` and the CSV
`registered_at`, `alpha_protocol`, `w2`, `TH`, `TH0f` and the trade-model columns `stakef`, `phi`, `adebt`, `X1`,
`X2`, `abought` and `underwater` (Data) equal today's on 128 of 128 rows (rel 1e-9); with `ALPHA_OUT=site`, so do
`alpha_out`, `alpha_burned`, `root_prop` and the four yield columns (at 4 decimals).
`trading_price` is the chain's spot: `observed.trading_price_bits` / 2^64.

New, per subnet in `observed` and at the top level:
- chain buys: the last block's chain-buy TAO (SubnetExcessTao) and the protocol alpha it holds;
- eTAO: the block's alpha split by the subnet's own SubnetEmissionWeights into burn / recycle / owner /
  validator / miner / gamma (`etao`), and `burn_share`, the subnet's own miner slot x MinerBurned;
- the emission gate: the subnet's TAO award (`tao_emission`), its share after the gate and the enable
  switch (`emission_share`), its Hill factor (`gate`), the bar and its rank;
- the observed yields: `yield_per_day`, `_week`, `_4week` and `_year` from the next block's validator alpha (Data);
- the chain's own numbers where the legacy keys follow the site: `alpha_out_rao` (SubnetAlphaOut),
  `alpha_out_unburned` (SubnetAlphaOut - AlphaAssets.AlphaBurned), `alpha_burned_counter` (AlphaBurned),
  `root_prop_stored` (RootProp), `burn_share`; each choice below can put one of them in its legacy key;
- the Balancer pool: quote weight, fee rate, both reservoirs, the chain's U64F64 spot; the moving price
  and `dereg_next`; every amount also as a decimal string (`*_rao`), every fixed-point value as bits (`*_bits`);
- `drain_note`, per row: "null consensus: if no UID holds stake, this drain goes to miners, not validators" on a
  subnet whose SubnetEpochConsensus is Null, else null.

### Next-block check against the chain

We compute block H+1 from block H's state with the chain's own integer arithmetic (`dtaostats/chain`) and compare it
with what the chain wrote at H+1, on every recorded H / H+1 pair in `tests/fixtures` (the H+1 counters they hold):

| pair | H -> H+1 | counters | keys compared | mismatches | proof |
|---|---|---|---|---|---|
| golden 1 | 9,632,036 -> 9,632,037 | 13: 12 per subnet on 132 subnets, and EmissionGateBar | 1,585 (1,257 from H's state alone; the other 328 with the block's outcomes given: its buys, injections and refunds succeed, no later write) | 0 | `tests/test_golden.py::GoldenBlockTests::test_all_thirteen_counters` |
| golden 2 | 9,631,888 -> 9,631,889 | 1: PendingValidatorEmission | 128 | 0 | `tests/test_yields.py::test_validator_alpha_is_the_chains_own_increment_at_the_child_block` |
| pair 3 | 9,632,519 -> 9,632,520 | 1: EmissionGateBar, on a refresh block | 1 | 0 | `tests/test_pair3.py::test_the_refreshed_bar_the_writer_shows_at_h_is_the_bar_the_chain_stored_at_h_plus_1` |

### Modelling choices

Eight settings, read at start (`dtaostats/choices.py`); a bad value stops the start with one line naming the setting
and its allowed values. Each run writes with them and records all eight in `meta.choices`. A default is today's site
meaning, except where the site is provably wrong against the chain at the live release (a named chain fix, or a type
cut that loses data): there the default is the chain's value and the option gives the site's. `observed` carries the
chain's numbers whatever the choices, but for five keys made from the chosen inputs: `alpha_burned_pct` follows
`ALPHA_OUT` and `ALPHA_BURNED`; `alpha_held_rao`, `eq_price`, `low_ratio_pct` and `liq_ratio_pct` follow `ALPHA_HELD`.

| setting | default | other option | what it sets |
|---|---|---|---|
| `ALPHA_OUT` | `chain`: SubnetAlphaOut | `site`: SubnetAlphaOut plus the site's fixed patch, 17,473 alpha on netuids 1-64, 4,950 on 65, 2,003 on 66 | the legacy `alpha_out`, and the `alpha_burned`, `root_prop` and yields made from it. The default is the chain's, not today's site value, because the site counts the old correction twice: its patch covers the SubnetAlphaOut undercount after the RAO launch, which the chain has corrected itself since runtime 446 (pallets/subtensor/src/migrations/migrate_fix_rao_alpha_out_accounting.rs, table at :23-80) |
| `ALPHA_HELD` | `site`: TotalAlphaStaked + SubnetProtocolAlpha | `unburned`: SubnetAlphaOut - AlphaAssets.AlphaBurned, two counters the chain never compares (it can be below zero: then undefined) | the legacy `alpha_held` and all made from it; `meta.alpha_held_source` names it |
| `ALPHA_BURNED` | `site`: the legacy alpha_out less the site's alpha_held | `counter`: AlphaAssets.AlphaBurned | the legacy `alpha_burned` and `alpha_burned%` |
| `ROOT_PROP` | `site`: R w / (R w + alpha_in + alpha_out), R = root's SubnetTAO, w = TaoWeight | `stored`: the RootProp the block-start hook stored | the legacy `root_prop` |
| `BURN_PCT` | `site`: 0.41 x MinerBurned | `slot`: the subnet's own miner slot x MinerBurned (`observed.burn_share`) | the legacy `burnpct` |
| `YIELD_BASE` | `site`: 100 x 7200 x the block's alpha-out emission x 0.41 x (1 - root_prop) / TotalAlphaStaked a day; x 7, 28, 365.25 | `stake`: the observed yields | today's four CSV yield columns. The site's base counts staked alpha only, at a flat 41% validator slot, while ours uses the subnet's real slot and the chain's root carve |
| `ROOT_SELL` | `all` | `none` | a behaviour model, of stakers who claim root's dividend and sell it each epoch: the forecast's selling scenario of today's price-drop and net 4-week columns (`dtaostats/forecast/legacy.py`); `none` needs `MINER_SELL=none`: the pair none / all is refused at start. The chain itself makes no trade at a drain (pallets/subtensor/src/staking/basket_flush.rs:408-419), and root's baskets are redeemed only by a staker's `claim_root` call (pallets/subtensor/src/coinbase/block_step.rs:34; the sale is recorded at pallets/subtensor/src/staking/claim_root.rs:908-911) |
| `MINER_SELL` | `all` | `none` | a behaviour model, of miners who sell their alpha: with `ROOT_SELL`, the scenario of `est_yield_per_4week%` and `yield_4wpct`. `ROOT_SELL=none` with `MINER_SELL=none` turns both models off |

`ALPHA_HELD`, `ALPHA_BURNED`, `ROOT_PROP`, `BURN_PCT` and `YIELD_BASE` are the site's formulas: they feed the legacy
columns and the five observed keys above, never the forecast's `sim` cells; `miner_burn` is no choice.

Today's forecast columns with the default choices (`ROOT_SELL=all`, `MINER_SELL=all`; `dtaostats/forecast/legacy.py`):

| column | meaning | scenario |
|---|---|---|
| `price_drop_one_day%`, `price_drop_one_week%`, `price_drop_four_weeks%` | the fall of the subnet's price from the base block to 7,200 / 50,400 / 201,600 blocks later, in percent | root |
| `net_yield_per_4week%` | the 4-week yield net of the price change | root |
| `est_yield_per_4week%` and the JSON `yield_4wpct` | the same 4-week net yield | root_miner |

Definitions that can differ from one implementation to another, and ours:
- Yield base: both `YIELD_BASE` options put the validator slot over all staked alpha, the validator take included
  (not the nominators' share net of the take). The default `site` takes a flat 41% slot of the block's alpha-out
  emission x (1 - root_prop) over TotalAlphaStaked; `stake` takes the alpha the chain adds to
  PendingValidatorEmission after root's share over the staked alpha S0 (Data). The choice changes the slot and the
  base, never the take.
- Which miners sell: with `MINER_SELL=all` the forecast sells all the incentive each epoch pays to miners, less the
  part the chain withholds (burned, or recycled), not only the incentive of a miner's own hotkey.
- When root sells: the root scenario sells root's credit on each subnet in one lump at each epoch drain (every
  tempo + 1 blocks); the site sells every block.
- Emission shares: they move every block with the subnets' moving prices; nothing is frozen at the base block.
- Root's cut when prices are low: while the sum of the moving prices is at most 1, the chain recycles root's cut
  instead of paying it; the forecast applies this rule every block (`dtaostats/chain/emission.py`, `etao.py`).
- Root's baskets: on chain, root's alpha waits in baskets until a staker's `claim_root` redeems it; the root scenario
  takes each epoch's credit as claimed and sold at the drain, so it skips that queue.
- Activity cutoff: validators are held active. The forecast reads no `LastUpdate`, so with nobody setting weights it
  still pays each drain to the validators, where the chain would let them lapse after 5,000 blocks (The forecast).
  Its yields show no jump there: in the none scenario on golden block 2 they grow 1.33x to 2.02x (median 1.82x) from
  4,096 to 7,200 blocks, against 1.76x for even growth.

### Why our numbers differ

Golden block 2 (9,631,888) with the default choices against the site's capture of the same block
(2026-12-02T04:49:10Z, `tests/fixtures/dtaostats-io-044910Z/`): one row per column that still differs; "rows" = rows
of 128 not equal at rel 1e-9 (CSV cells at 4 decimals: not the same text); today / ours / delta on the example subnet.
Counts asserted in `tests/test_site.py`; bracketed numbers: rows of docs/design.md's runtime-change ledger.

| column | rows | today | ours | delta | cause (ledger row) | proof |
|---|---|---|---|---|---|---|
| alpha_out | 65 | SN7 49454.36824 | 31981.36824 | -17473 | `ALPHA_OUT=chain`: today adds a fixed patch, 17,473 alpha on 63 rows, 4,950 on SN65, 2,003 on SN66, on top of the chain's own correction (4) | test_by_default_the_only_differences_from_the_site_are_the_alpha_out_patch |
| alpha_burned | 65 | SN7 17941.03327 | 468.0332731 | -17473 | follows alpha_out: alpha_out - the site's alpha_held | same |
| alpha_burned% (CSV) | 65 | SN7 36.2780 | 1.4635 | -34.8145 | follows alpha_burned | same |
| root_prop | 65 | SN7 0.8969590391 | 0.9111277385 | +0.0141687 | follows alpha_out: R w / (R w + alpha_in + alpha_out) with the chain's alpha_out (15) | same |
| yield_per_day% .. yield_per_year% (4 CSV columns) | 25, 63, 65, 65 | SN7 0.9652 (a day) | 0.8325 | -0.1327 | follow root_prop: x (1 - our root_prop) / (1 - the site's) | test_the_four_yield_columns_against_the_site |
| burnpct | 39 | SN43 0 | 0.3238568717 | +0.323857 | 0.41 x MinerBurned at the block; today's miner_burn is not the chain's on these rows (26) | test_burnpct_is_a_miner_share_times_minerburned |
| miner_burn (CSV) | 37 | SN43 0.0000 | 78.9895 | +78.9895 | the chain's MinerBurned at the block; today's is that value floored to 65535 parts on 123 of 128 rows and shows 0 or 100 on 5 (SN12, 43, 44, 93, 120) (26) | test_the_sites_miner_burn_is_floored_to_65535_parts_or_stale |
| tao_dereg_excess | 40 | SN3 2661.490976 | 2661.491226 | +0.00025 | rounding only: the same sign on 128 of 128 rows, within 2.5e-4 TAO | test_dereg_excess_sign_mask_and_tolerance |
| yield_4wpct, the 5 CSV forecast columns (3 price drops, net and est 4-week yield) | 128 | numbers | null / empty | - | null when the file shows no forecast (`meta.model_pending` names what is missing): a `--once` run, as here, shows none, and the loop writes no file before its first run has finished (The forecast). The root scenario sells one lump per subnet at each epoch drain (every tempo + 1 blocks), the site a sale every block | `meta.model_pending`; `tests/test_sim_runner.py` |
| F, gain, gain100 ... gain140000 (9 CSV columns) | 128 | numbers | empty | - | F is not matched yet; today's gain = tao_in x (1 - F) on 128 of 128 rows and gain3000 = gain, so the gains wait for F | test_f_and_the_gains_stay_open |

## The forecast

Beside the block loop, child processes run the chain forward from the newest block written with the chain's own
integer arithmetic, `FORECAST_STEP` blocks per step (1 = the exact engine, block by block), to each horizon of
`HORIZONS`, in two selling scenarios, `SIM_WORKERS` at a time. Each row gets `sim.miners_hold.<h>` (the code's
scenario `root`: root's alpha sold at each drain, the miners' alpha held) and `sim.miners_sell.<h>` (`root_miner`:
the miners' alpha sold too), each with `price_drop_pct` and `alpha_yield_pct`, and at the longest horizon also
`sim.miners_hold.<h>.net_yield_pct` and `sim.miners_sell.<h>.est_yield_pct`; the row's `sim_undefined` names why a
cell is null. The CSV carries the same cells under the same paths, then `block` and `sim.run_id`, in every row.
`meta.forecast` names the one run every row shows: `run_id` (`<base block>-<step>-<first 12 hex digits of sha256 of
"miners_hold,miners_sell">`), `base_block`, `step_k`, `mode` (`exact` for a step of 1, else `fast`), `seconds`,
`scenarios` and `horizons`. Today's forecast columns come from the same run: the drops and the net yield from
miners_hold, the estimate and `yield_4wpct` from miners_sell (from miners_hold with `MINER_SELL=none`). The chain's
third scenario, none, is not run.

A file shows one finished run whole until a newer one has finished; a restart shows the last one at once while it is
at most 21,600 blocks old and was made with the same `HORIZONS` and `FORECAST_STEP`. At a fresh start the loop writes
no file until its first run has finished, so its first file has every forecast cell. `--once` and `--block N` show
no forecast. Its limits:
- Validators are held active. Without weight sets the validator drain would be about 1.44x at 1 day, 2.31x at 1 week
  and 2.42x at 4 weeks after the 5,000-block activity cutoff at tempo 360; the forecast does not model that.
- On a null-consensus subnet with no staked UID, the chain gives the validator share to miners and recycles root's
  share. The forecast counts it as paid. Those rows carry `drain_note`.
- left out: the add-on and the escrow; on the golden block they change 0 of 512 root_miner cells over 7,200 blocks

## Data

Observed yields, in percent: `observed.yield_per_day` = 100 x 7200 x a / S0; `yield_per_week`, `yield_per_4week`
and `yield_per_year` are 7, 28 and 365.25 times it, in full in the CSV columns `observed.yield_per_day` .. Today's
columns `yield_per_day%` .. `yield_per_year%` carry, with 4 decimals, the yields `YIELD_BASE` picks: the site's by
default (Modelling choices), these with `YIELD_BASE=stake`. a is the validator alpha (after root's share, the
validator take included) that the next block's block-start hook adds to PendingValidatorEmission. S0 is the staked
alpha base at the block: SubnetAlphaOut - SubnetProtocolAlpha - AlphaAssets.AlphaBurned - the five pending amounts
(owner cut, server, gamma, validator, root alpha) - the unconverted gamma the subnet still owes to other subnets.
When S0 <= 0 the four yields are null and their cells empty, named in the WARN line. The observed yields use the
validator share that the next block's start will add, computed exactly from this block's state. At the golden block
it equals the chain's own recorded increase on all 128 subnets. A forecast that takes root's share from the value
stored at this block is one block behind on that share, and its yields can be lower by up to about 0.02% (relative).

`dtaostats.json`: `time` (the write time), `block`, one `sn<netuid>` per row with today's 15 keys flat, the new
numbers in `observed`, `drain_note` and the forecast's `sim` (The forecast); then `emission_gate_bar` (+ `_bits`),
`emission_bar_rank`, `block_emission` (+ `_rao`), `dereg_next`, `totals`, `next` (only when the emission terms use a
refreshed gate bar: `{"EmissionGateBar": "<bits>"}`) and a closed `meta` (block, hash, block time, spec version, the
run's calls, requests, bytes and seconds, labels, `not_started`, `model_pending`, the forecast's `sim_block` and
`sim_age_blocks`, the self-check result, the run's `settings` and the eight modelling `choices` it used).
Legacy amounts are TAO / alpha floats as today; every rao amount is also a decimal string (`*_rao`) and every
fixed-point value its raw bits (`*_bits`), so no integer above 2^53 is a JSON number. Undefined: a ratio with a zero
denominator, `tao_locked` / `low_price` when alpha_in + alpha_held - alpha_protocol <= 0, a negative alpha_held and
all it feeds: 0.0 in legacy keys (null only for `yield_4wpct`, `meta.model_pending`), null in `observed`, one WARN line.

`dtaostats.csv`: today's 48 columns and `trading_price`, then each new column named by its JSON path:
`observed.<key>`, `observed.etao.<part>`, and `drain_note` last: 104 unique header names. The forecast fills today's
forecast columns; its `sim` group is in the JSON only. Today's columns keep two site rules: `registered_at` =
max(NetworkRegisteredAt, 4,920,350) (128 of 128; `observed.registered_at` is the raw block) and an exact zero in
`alpha_protocol`, `tao_dereg_excess` and `stakef` is written `0`.

The trade-model columns, the site's model of a TH-TAO position in the pool (TH = 3000, today's constant):
TH0f = TH / tao_in, stakef = max(0, TH0f - 0.05), phi = TH0f - stakef, adebt = alpha_in x phi,
Q = (1 - phi)^(-1 / w2), X1 = 1 / (1 + stakef x Q), X2 = 1 + X1 x (Q - 1), and with e = w2 / (1 - w2),
abought = alpha_in x X1^e x (1 - X2^-e) and underwater = abought < adebt; w2 is the pool's quote weight. When
tao_in = 0 or w2 is not between 0 and 1 they are undefined: 0 (`False` for underwater), named in the WARN line.

The contract is `schema/dtaostats.schema.json` (sha12 f7c69ff0d9b7; the frontend keeps its own wording of it):
`tests/check_schema.py --p2` on the golden-2 JSON gives `block=9631888 subnets=128 keys=9367 mismatches=0`,
and the site's capture passes in schema-only mode (`tests/test_schema.py`). Both files are written to a temp
file and renamed into place: a reader never sees a partial file; a failed run keeps the last good files.

## Configuration

| setting | default | meaning |
|---|---|---|
| `NODE_URL` | none in the code; compose: `http://127.0.0.1:9944` | the node's JSON-RPC: http://, https://, ws:// or wss:// (read as http:// and https://, one INFO line), or a bare host:port (read as http://); direct (`*_proxy` ignored), no redirects |
| `REQUEST_SPACING` | `0.0` | seconds between requests, 0 to 60; the two public endpoints in `rpc.PUBLIC_ENDPOINTS` get at least 2 s |
| `POLL_SECONDS` | `1.0` | the wait before the next look at an unmoved finalized head, above 0 to 60 |
| `CATCH_UP_BLOCKS` | `100` | the furthest behind the head that every block is still written, 1 to 7,200; further, one jump. A node that is not an archive node keeps only recent states (256 blocks by default), so keep it below that there |
| `RETENTION_BLOCKS` | `7200` | the newest block files kept in `blocks/`; 0 keeps none |
| `HORIZONS` | `7200,50400,201600` | the forecast horizons in blocks, strictly increasing; today's forecast columns read 7200, 50400 and 201600 |
| `FORECAST_STEP` | `1800` | blocks per forecast step, 1 or more; 1 = the exact engine. A step other than 1 needs a forecast engine whose `run_scenario` takes `step_k` |
| `SIM_WORKERS` | `3` | the forecast's child processes, 1 to 3: its two scenarios run this many at a time |
| `ALPHA_OUT` .. `MINER_SELL` | Modelling choices | the eight modelling choices; compose passes each through when it is set |
| `OUT_DIR` | `/data` | an existing folder for the files |
| `LOG_LEVEL` | `INFO` | `DEBUG` adds a line per stage of each block |
| `--once` | off | one block, the finalized head; exit 0 or 1 |
| `--block N` | off | one block, N (an archive node), its two files in `<OUT_DIR>/past/<N>/`; never the latest pair, `blocks/` or `state/`; exit 0 or 1 |
| `--selfcheck-netuid N` | the rotation | the subnet of the per-subnet self-checks |
| `PORT`, `P1_CONTEXT` | `8080`, `./web` | `web`'s published port and build context (Running) |

Runtime spec versions 497 and 498 are read with no warning: spec 498 is read as 497: the block-hook code is
identical (v497 -> v498 changed only user gamma calls and runtime APIs). Any other version is written on, with one
WARN line per new version and `meta.spec_warning` naming it.

The code has no default node: a missing or empty `NODE_URL`, any other form, or any bad value, exits 2 with one line
before any request; the one default is compose's `NODE_URL` line (`${NAME-default}`: set but empty is refused). Each
run records its settings in `meta.settings`, the node as scheme://host:port only (no user, password, path or query).

## Running

`docker compose up -d` is the one stack: the writer (`backend`) fills the volume `data`; the page (`web`, the
frontend's image, no `DATA_URL`: it asks no other server) serves it read-only from `/srv/data`. `web` builds from
`web/`, the frontend at its final commit 4bd732b8300c, byte for byte: its Dockerfile, its .dockerignore and the
three folders the image is built from (`tests/test_web.py` checks each file's git blob id). The frontend's own
compose file is left out, so no second data source comes with it. A sibling clone instead:
`P1_CONTEXT=../dtaostats_frontend docker compose up --build`.

Deploy: both restart unless stopped, on read-only root filesystems. The writer runs as a non-root user on the host's
network with 1 GB and no CPU cap (the block loop and the forecast's three scenarios use up to 4 cores), healthy
while `dtaostats.json` is
younger than 300 s. A stop gives it 90 s: after SIGTERM it sends no new request or retry, every wait ends, the
forecast's children stop, a request in flight ends within its 60 s timeout, a block whose answers are all in is
written, then it exits 0. The page keeps the frontend's hardening (`/tmp` in memory, no capabilities, `/healthz`).

The stack smoke (profile `smoke`: an internal network with no way out) runs a golden-2 node stand-in, the writer once,
the page and a check that both served files equal the golden pins; offline once both base images are present. The
last `smoke` matters: without it `up` starts `backend` and `web` too.

    docker compose -p coldev-p2-smoke --profile smoke up --build --exit-code-from smoke smoke
    docker compose -p coldev-p2-smoke --profile smoke down -v

## Resources

Measured on golden block 2 with the defaults on a shared build host (12 cores, 62 GB); the image is 178 MB (`docker
image ls`); the loop and the forecast in their container (then capped at 4 CPUs, 1 GB) on a stand-in node growing a
block every 12 s.

| what | measured |
|---|---|
| a block | 3 POSTs, 16 HTTP requests, 0.628 MB received, 0.1 s computing (the INFO line below; recorded answers on loopback) |
| disk | a block's JSON is 281,832 B without the forecast's cells and 334,188 B with the 1-day cells: the 7,200 in `blocks/` take 2.03 to 2.41 GB; the latest pair adds the JSON and a CSV of about 152,000 B |
| CPU and memory | while the forecast runs, 3.0 to 3.1 cores (docker stats every 20 s: 300.4% min, 301.9% median, 313.9% max of the 400% allowed), one for each scenario; the container's peak 94.3 MiB, 9.2% of its 1 GB limit, with the loop and all three scenarios running (cgroup memory.peak); peak resident (VmHWM): the writer 39 MB, each scenario 24.5 to 24.7 MB at 1 day (about 35 MB at 1 week in a timing run), the resource tracker 17 MB |
| the forecast's time | its three scenarios on 4 cores: the 1-day cells after 172 s on a quiet host and 254 s under a load of about 10; the 1-week cells after 1,365 s; the 4-week cells after about 91 minutes (estimated from the measured 1-week time) |

## Logs

The loop on the recorded golden-2 answers (`tests/golden_node.py`), with a resume point 888 blocks back, then stopped:

    2026-12-02T15:42:15Z INFO dtaostats 0.1.0 loop: NODE_URL=http://127.0.0.1:8765 REQUEST_SPACING=0.0 POLL_SECONDS=1.0 RETENTION_BLOCKS=3 CATCH_UP_BLOCKS=100 HORIZONS=7200,50400,201600 SIM_WORKERS=3 OUT_DIR=out LOG_LEVEL=INFO spec=497
    2026-12-02T15:42:15Z INFO forecast start block=9631888 scenarios=none,root,root_miner workers=3 horizons=7200,50400,201600
    2026-12-02T15:42:17Z INFO block=9631888 calls=3/16 mb_down=0.628 read_s=0.0 compute_s=0.1 total_s=2.5 forecast_age=none rows=128 selfcheck=ok undefined=0
    2026-12-02T15:42:17Z WARNING jumped from block 9631000 to the finalized head 9631888: 887 blocks skipped (9631001..9631887), more than the catch-up bound of 100
    2026-12-02T15:42:34Z INFO stopped: the last files stay

docs/design.md explains the fields of these lines and lists every WARN and ERROR line.

## Tests

The suite, with the network cut (`.deps` once, the one step that needs the network):

    IMAGE=python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b
    docker run --rm -v "$PWD":/w -w /w $IMAGE pip install --require-hashes -r requirements-dev.txt --target .deps
    docker run --rm --network none -v "$PWD":/w:ro -w /w -e PYTHONPATH=/w/.deps -e PYTHONDONTWRITEBYTECODE=1 \
      $IMAGE python -m pytest -q -p no:cacheprovider

Without Docker: `pip install --require-hashes -r requirements-dev.txt`, then `python -m pytest`. The tests reach only
loopback (`tests/conftest.py`); `tests/test_network.py` holds the public endpoints and the default node to one place.

`628 passed, 4 skipped, 6395 subtests passed`, offline; `--slow` adds the 4 long forecast runs. Fixed sha256 of the
golden-2 run (`tests/test_main.py`): the JSON `f82439ca9add...` as `json.dumps(doc, allow_nan=False)` writes it
(separators ", " and ": ", keys in insertion order, no trailing newline), the CSV `e6baa2ac0c45...` as `csv.writer`
with "\n" line ends. `tests/test_site.py` is the site parity: on block 9,631,888 our files equal the site's own
capture on 128 of 128 rows in every column computed the same way; docs/design.md lists what each test proves.

## Cross-check

The forecast's none scenario (`sim.none`) from golden block 2 (the recorded fixture): no user calls, and root's and
the miners' alpha unsold, the chain's own rule (only a staker's `claim_root` sells root's alpha), so every
implementation should agree on it. Ours, with each cell's exact inputs (`$IMAGE` as in Tests): `docker run --rm
--network none -v "$PWD":/w:ro -v "$PWD/cross":/out -w /w $IMAGE python tools/cross_check.py --out /out`.

We compared it with a second implementation of the same chain rules, written separately, on all 128 subnets. The
start values (held alpha and the start price bits) are equal on 128 of 128. Tolerance: integers exact,
`alpha_yield_pct` relative 1e-13, `price_drop_pct` absolute 1e-13 plus relative 1e-13 (percentage points).

| horizon | `alpha_yield_pct` within tolerance (bit-equal) | its largest difference, relative | `price_drop_pct` within tolerance (bit-equal) | its largest difference, share of the end price |
|---|---|---|---|---|
| 7,200 (1 day) | 119 of 128 (119) | 1.8e-4 | 81 of 128 (27) | 7.0e-11 |
| 50,400 (1 week) | 90 of 128 (85) | 1.3e-3 | 78 of 128 (25) | 2.8e-9 |
| 201,600 (4 weeks) | 73 of 128 (70) | 4.5e-3 (SN90) | 71 of 128 (24) | 3.9e-8 (SN92) |

The differences fall into two classes:
- SN74 and SN90 recycle the miner alpha they withhold, and this forecast burns it: it does not read RecycleOrBurn
  (Known limits). Without these two subnets the largest `alpha_yield_pct` difference is relative 3.4e-11 at 1 day,
  4.5e-10 at 1 week and 1.8e-9 at 4 weeks.
- The rest are 1-rao truncation flips in one fixed-point step. They start within the first 128 blocks and grow: on
  SubnetAlphaIn for the subnets that inject, and on the chain-buy TAO for the capped ones.

## Known limits

- 9 CSV-only columns (F, gain, gain100 ... gain140000) stay empty: F has no known formula; gain = tao_in x (1 - F).
- TH is a site constant ("3000" on 128 of 128 rows of both captures; TH0f = TH / tao_in); its meaning is open.
- Gamma conversion is not built, so `gamma_sell_alpha` is not written. System.Events is not read.
- The gamma-arrears read is one page: a block with 1,000 or more UnconvertedGammaEmission pairs fails (pair 3 has 1).
- `next` holds only a refreshed gate bar: a block file shows none of block H+1's other projected counters.
- RecycleOrBurn is not read, so the forecast burns the miner alpha a subnet withholds, where some subnets recycle it
  on chain (a recycle lowers SubnetAlphaOut). On golden block 2 this changes 2 of 128 subnets, SN74 and SN90
  (Cross-check), and the gap grows with the horizon.

## Next steps

- The forecast's inner loops can run about twice as fast (1.9x to 2.0x measured on 7,200 blocks) with byte-equal outputs and the full test suite passing; this change is ready but not merged for this release. Reaching 3x would need a deeper rework of the per-block bookkeeping and of the high-precision logarithm series, which now take most of the remaining time.
- Type hints: 24 of 242 functions carry them (every def, methods and nested ones included; most in `dtaostats/chain`).
- Gamma conversion (the chain's functions 9 and 10), System.Events folding and a paged gamma-arrears read.
- The site's holdings-based alpha_held as an optional paged read.
- Read RecycleOrBurn (one more key walk in the second POST, its values in the third), so that the forecast recycles
  where the chain does (Known limits).

## Dependencies

Runtime: the Python standard library only. Tests: `requirements-dev.txt` pins pytest 9.2.0 (MIT) and its 4 transitive
dependencies (iniconfig 2.3.1, packaging 26.4, pluggy 1.7.0, pygments 2.21.0), each with `==` and `--hash`. The image
is the Docker Official Image `python:3.12-slim`, pinned by digest.
