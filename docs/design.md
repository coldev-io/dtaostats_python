# Design

The choices behind the block writer, then the forecast: how it is modelled, run beside the block loop and published.
The settings, the files and the modelling choices are in the README.

## The block writer

**Choices.**
- Standard library only, with a strict SCALE reader for the v497 types. Not scalecodec / substrate-interface:
  they need the 0.9 MB runtime metadata at every start; ours reads each value with exactly its bytes, so a
  layout change fails the run instead of writing wrong numbers.
- One block hash per block, 3 POSTs: the block's hash; one batch with the header, runtime version, 3 runtime
  calls, the subnet list and about 6,000 storage values; the per-subnet self-checks. Not per-key latest
  reads: every number describes one state and a re-read of the hash gives the same files.
- The chain's own integer arithmetic (`dtaostats.chain`, ports of the v497 coinbase), so the self-checks can
  demand equality: the spot price vs current_alpha_price_all and the emission vs get_block_emission.
- The node: the owners' own archive node, on the same machine, unpaced. An archive node keeps every block, so a
  catch-up and `--block N` can read past blocks. A public endpoint works too, at 2 s a request at least, with an
  hour of no reads after HTTP 403 / 429 from it; from any other node a 403 / 429 waits like an error, doubling up
  to 5 minutes.
- Polling, not subscribing: the writer asks for the finalized head every `POLL_SECONDS`. A subscription needs a
  WebSocket client, which the standard library does not have; polling keeps the runtime dependencies at zero.
- Every finalized block, in order, each at its own hash. When the head is 1 to `CATCH_UP_BLOCKS` (100) blocks past
  the newest block written, each missing block is written in turn; further behind (a long stop, an outage), the
  writer jumps to the head with one WARN line naming the blocks skipped, once the head is written. No block is
  written twice or out of order. A restart resumes after the block in `state/loop.json`, which the writer replaces
  (temp file, rename) after each block; with no record it starts at the head, and block files never move it. A
  record more than `CATCH_UP_BLOCKS` past the head (another chain or node) gives one WARN line, and the writer
  follows the chain from the head; 2 to `CATCH_UP_BLOCKS` past (a node still syncing), one INFO line, and the
  writer waits for the head.
- Keeping up: a block is 3 POSTs, 16 requests at golden block 2. Unpaced on the owners' node that is far below the
  12 s block time, so the writer keeps up. On a public endpoint the 2 s floor makes a block about 30 s: the writer
  falls behind, and it jumps each time it is more than `CATCH_UP_BLOCKS` behind.
- A site formula is used only where it is proven on today's rows (`tests/test_site.py`); the rest is null.

**What a run reads.** JSON-RPC at one finalized hash: `chain_getFinalizedHead`, `chain_getHeader`,
`state_getRuntimeVersion`, `state_getKeysPaged` (the NetworksAdded keys, and the UnconvertedGammaEmission keys: one
page of up to 999, a full page of 1,000 is an error), `state_queryStorageAt` (16 globals, 47 per-subnet maps with
TotalAlphaStaked and SubnetEpochConsensus among them, and the values of those gamma keys, up to 2,048 keys a
request), `state_call` (current_alpha_price_all, get_block_emission, get_subnet_to_prune, and for one subnet
get_subnet_emission_weights and both sim_swaps). The number of HTTP requests depends on the run and the block: one
`state_queryStorageAt` per 2,048 keys, and a first run reads the subnets' keys in its third POST, a later run in its
second; about 15-17 at today's subnet count. `meta.requests` and the run's summary line give the count each run
measured.

**Assumptions.**
- Each group's label in `meta.labels` names when its values hold. `observed` is at H; its
  `tao_emission`, `emission_share`, `gate` and `etao` are the terms of H+1's block-start hook computed from H's state.
  On a bar refresh block ((H+1) % 360 == 0) they use the refreshed bar, shown in `next.EmissionGateBar`; on the real
  pair 9,632,519 / 9,632,520 it equals the bar the chain stored at H+1 (`tests/test_pair3.py`).
- The forecast assumes the price oracle is maintained (`meta.oracle`), a block author is present, no user transactions
  after block H but the scenario's sellers, and the chain's own integer arithmetic and production configuration. No
  observed number depends on these.
- Each field's schema description names the selling scenario it assumes (`sell_scenario`): the four legacy yields
  and every new field assume none, except the `sim` cells (`miners_hold`: root, `miners_sell`: root_miner) and
  `totals.root_sell_tao_per_block` (root); the price drops and the net 4-week yield come from
  `miners_hold` (`ROOT_SELL=all` is the only accepted value); `yield_4wpct` and the estimated 4-week yield
  follow `MINER_SELL` (root_miner by default, the scenario `meta.sell_scenario` names; `meta.choices` holds the
  setting in effect).

**Exact checks.** Bit-equal, at spec 497 at both ends with no migration in between:

| check | block | equal | test |
|---|---|---|---|
| function 1 vs the chain's get_all_dynamic_info | 9,631,888 | 128 of 128 | test_fields |
| spot price vs current_alpha_price_all, floored | 9,631,888 | 132 of 132 | test_selfcheck |
| 12 per-subnet coinbase counters + EmissionGateBar, H -> H+1, when every buy and injection resolves | 9,632,036 -> 9,632,037 | 132 of 132 each | test_golden |
| the forecast's first block, exact engine (`FORECAST_STEP=1`): PendingValidatorEmission | 9,631,888 -> 9,631,889 | 132 of 132 | test_sim_adapter |

**The runtime-change ledger.** The v497 runtime changes by number (37 rows), as the README's differ table cites them:

| state | rows |
|---|---|
| in the files | 1, 3, 4 (emission, alpha schedule, full alpha_out); 6, 8, 9, 10, 11 (shares, miner-burn reweight, gate, switch, emit set); 14, 16, 17 (protocol alpha, Balancer price, reservoirs); 20, 25, 26, 27 (eTAO slots, owner slot, MinerBurned, AlphaBurned); 32, 33 (dissolve split, prune order); the stored values of 5, 13, 15 |
| in `dtaostats.chain`, tested on golden block 1; the forecast runs them, the block files do not | 5 (price EMA), 12 (injection), 13 (chain-buy swap), 15 (root proportion), 19 (fees), 21, 22 (root's share, root-sell flag), 29 (epoch timing) |
| not built yet | 2, 23, 24, 28 (gamma conversion), 30, 31, 34; System.Events folding (the stdlib reader cannot decode the event enum without the runtime metadata) |
| not needed (dead code or off at v497) | 7, 18, 35, 36, 37 |

## The forecast model

`dtaostats/chain/forecast.py` runs the chain forward from one base block B (`meta.sim_block`), `FORECAST_STEP` blocks
a step (default 360; 1 is the exact engine, block by block: The step, below), with the chain's own integer
arithmetic: ports of the v497 block-start hook, the epoch drains and the pool swaps (`dtaostats/chain/`). After B
nobody acts on the chain but the sellers of the scenario: no stake moves, no registrations, no weight sets; the price
oracle is kept fed. The engine has three selling scenarios; the loop runs two and publishes each under its own name
(`dtaostats/forecast/publish.py`):

| scenario | published as | who sells |
|---|---|---|
| `none` | not run by the loop (`tools/cross_check.py` runs it, block by block) | nobody |
| `root` | `miners_hold` | the root alpha paid at each epoch drain is sold in that block, as one claim per subnet |
| `root_miner` | `miners_sell` | as `root`, and the miners sell their pay too |

For each subnet and each horizon h of `HORIZONS` (blocks after B), `sn<netuid>.sim.<name>.<h>` holds, where
`<name>` is the published name (`miners_hold` or `miners_sell`):

- `alpha_yield_pct` = 100 x A / S0. A is the validator alpha paid at the drains in (B, B+h], after root's share; S0
  is the staked alpha base at B (README, Data).
- `price_drop_pct` = 100 x (1 - p(B+h) / p(B)), p the pool's spot price; a positive value is a drop.
- at 201,600 only: `net_yield_pct` (miners_hold) and `est_yield_pct` (miners_sell) = (100 + y) x p(B+201600) /
  p(B) - 100, where y is the forecast's own observed 4-week yield at B and p the price at the end of that scenario.

The root scenario also gives root's mean sale over the first 7,200 blocks (`totals.root_sell_tao_per_block`, TAO a
block; null when 7,200 is not one of `HORIZONS`). Each scenario is one pass over the longest horizon that reports
every shorter horizon on the way; a file shows a run only once every scenario has finished (What a block file shows).

## The step

`dtaostats/chain/step.py`. The forecast advances `FORECAST_STEP` blocks at a time (default 360); 1 is the exact
engine, block by block (`sim.advance_block`). Inside a larger step:

- The per-block flows (the block credit, the gate and the awards, the injection terms) come once from the step's first
  state and are applied for its blocks in closed form; the gate bar refreshes if a refresh height falls in the step.
  The moving prices advance in closed form at the step's end, on the step's opening spot; the oracle moves block by
  block.
- Epochs are scheduled as the exact engine schedules them (`MaxEpochsPerBlock` a block in `NetworksAdded` order, the
  rest a block later; a due Null subnet takes its block alone), and the bookkeeping counts every one. But a subnet's
  epochs in one step are one call, at its last epoch block in the step: one drain, one payout and the scenario's
  sales, on all that is pending.
- The step before a horizon is shortened, so each horizon ends a step.
- A `SubnetEpochConsensus` other than Yuma or Null is never run as Yuma: that subnet's cells, and those of every
  subnet due beside it at that height, are null and named in `meta.sim_labels.undefined`.

`meta.step` and `meta.forecast` (`step_k`, and `mode`: `exact` or `fast`) name the step; `meta.sim_labels.assumptions`
has one more line for it. Its error against the exact engine on golden block 2 is in the README (The forecast).

## Its input

`dtaostats/forecast/adapter.py` turns the block's snapshot into the decoded block the forecast reads: the same
names and value forms as a recorded block, root once as subnet "0". On golden block 2 the forecast on the adapter's
input is byte-equal to the forecast on the recorded block, in each scenario (`tests/test_sim_adapter.py`).

- `SubnetEpochConsensus`, read for each subnet: Null on 24, 37, 42, 57, 58, 116 and 120 at golden block 2.
- The `UnconvertedGammaEmission` map: the forecast checks it against the block (hash, number, entries, totals) and
  takes each source's arrears out of S0. Empty at golden block 2: every row's label reads "captured: empty map". An
  arrear of a netuid that is not a subnet leaves the map out; the rows then read "gamma arrear UNCAPTURED, 0 used".
- Left out: the add-on (pot balances, `PalSwapInitialized`) and the escrow summary, two extra reads the forecast can
  take. Without them it uses its defaults (initialized pools, pots holding the subnet's TAO, no recycle at the
  first flush), and `meta.sim_labels.uncaptured` names what it went without: `RecycleOrBurn`,
  `Swap.PalSwapInitialized`, `pot System.Account`. On the golden block they change 0 of 512 root_miner cells over
  7,200 blocks. The forecast's checks of both stay in the code as delivered and are tested.

## The runner

`dtaostats/forecast/runner.py`. The block loop waits for the forecast only when no finished run fits the block it is
about to write (`Forecast.complete`): at a start with no saved run that fits (none, unreadable, or made with other
`HORIZONS` or another `FORECAST_STEP`), or when the newest finished run is more than 21,600 blocks old. Then it logs
one INFO line, starts a run from that block (unless one is going) and looks every 0.2 s until a run has finished; a
failed run is retried after 300 s, and a stop ends the wait with no file written. So the loop's first file has every
forecast cell.

- One run at a time. When none is running, the next starts from the newest block written, or, while the files wait,
  from the block they wait for.
- Each of the run's two scenarios (`root`, `root_miner`) runs in its own child process (`spawn`), `SIM_WORKERS`
  (default 3) at a time, at nice 10, so the block loop is served first; each child runs `FORECAST_STEP` blocks a
  step. A child sends each horizon's cells as it reaches them; the loop reads them without waiting on every pass and
  shows them only once the whole run has finished.
- One INFO line when a run starts and one when it finishes; each block's INFO line gives `forecast_age` (the file's
  block less the shown run's base block, `none` with no run shown). A horizon every scenario has reached is a DEBUG
  line.
- A failed run is one ERROR line; the next starts 300 s later. At a stop each child is told to end and gets 5 s.
- The newest finished run is saved to `OUT_DIR/state/forecast.json` (a temp file and a rename) with its step, and
  read back at start, so a restart shows it at once while it is fresh and was made with the same `HORIZONS` and
  `FORECAST_STEP`. A saved run in the older format (state version 1) is not read: one WARN line.

## What a block file shows

`dtaostats/forecast/publish.py`, a pure function of the runs and the block. A file shows one run or none:

1. the newest finished run, when it was made with the file's `HORIZONS` and `FORECAST_STEP` and its age
   (`meta.sim_age_blocks` = the file's block less `meta.sim_block`) is at most 21,600 blocks (three days): every row
   and every horizon from that one run, which `meta.forecast` names. A new run replaces it only once the new run has
   finished, so no file mixes two runs;
2. else none: no row has a `sim` group, `meta.sim_block` and `meta.forecast` are null. The loop writes no such file
   (it waits: The runner); `--once` and `--block N` always do.

A run in progress is never shown.

`meta.model_pending` lists `sim` while the file shows no run, `yield_4wpct` while any row's `yield_4wpct` is null
(with no run shown; when 201,600 is not the longest of `HORIZONS`; for a netuid the run does not have: registered
after its base block or again since, or not started at it; as long as a row's base is not positive, below; on the
rows a step leaves null, see The step), and `root_sell_tao_per_block` while `totals.root_sell_tao_per_block` is null
(no run shown, or 7,200 not one of `HORIZONS`). A row's cells are shown only when its netuid has the same
`NetworkRegisteredAt` as at the run's base block: a netuid registered again is another subnet, and its cells are
null; the row's `sim_undefined` names why. A cell whose base is not positive (S0 <= 0, or a zero opening price) is
null and named in `meta.sim_labels.undefined`. `--once` and `--block N` write one block and show no forecast.

## Today's forecast columns

`dtaostats/forecast/legacy.py`. The settings `ROOT_SELL` and `MINER_SELL` pick the scenario of today's keys:

| ROOT_SELL | MINER_SELL | price drops and `net_yield_per_4week%` | `est_yield_per_4week%` and `yield_4wpct` |
|---|---|---|---|
| `all` (default) | `all` (default) | root | root_miner |
| `all` | `none` | root | root |
| `none` | `all` or `none` | refused at start: one line, exit 2, no node read (no scenario keeps root's alpha) | |

The three price drops are `price_drop_pct` at 7,200, 50,400 and 201,600; the root and root_miner scenarios give the
net 4-week yield directly. The CSV writes these columns with 4 decimals, as today.

## Limits

- Validators are held active. The forecast reads no `LastUpdate` and no activity cutoff; on a chain where nobody sets
  weights after B, validators would lapse after the cutoff (5,000 blocks at tempo 360) and their drains would pay
  them the miners' share too: about 1.44x the validator alpha at 1 day, 2.31x at 1 week and 2.42x at 4 weeks. Not
  modelled: the live chain's validators keep setting weights.
- On a null-consensus subnet with no staked UID, the chain gives the validator share to miners and recycles root's
  share. The forecast counts it as paid, on the same S0 as a Yuma subnet. Those rows carry `drain_note`.
- Root sells one lump per subnet at each epoch drain (every tempo + 1 blocks, 361 at tempo 360); with a step above 1,
  a subnet's drains inside one step are one drain and one sale, at its last epoch block in the step (The step). The
  site sells root's dividends every block. The same alpha over a long window, but lumpier, and the undrained tail at
  h is unsold.
- One block of the exact engine (`FORECAST_STEP=1`) equals the chain: from golden block 2, the first block's
  `PendingValidatorEmission` equals the chain's stored value at 9,631,889 on 132 of 132 subnets, in each scenario.
  The forecast's observed rate (the y of the net yields) takes root's share from the `RootProp` stored at B, which the
  chain updates in the next block: per block it is 89 to 592 rao of alpha below the chain's validator alpha on the
  128 rows, about 0.02% (relative).
- Inputs the run does not read are listed in `meta.sim_labels.uncaptured` (above).

## Speed and memory

The numbers below are the exact engine's (`FORECAST_STEP=1`) with three scenarios, from before the step engine; the default step's are in the README (The forecast, Resources).

Measured on golden block 2 with the defaults of then (`HORIZONS=7200,50400,201600`, `SIM_WORKERS=3`, block by
block): the three scenarios in parallel, 4 cores allowed on a shared 12-core host.

- An earlier timing run of the three scenarios in parallel, on a quieter host: every scenario reached 7,200 blocks
  after 172.1 s and 50,400 blocks after 1,364.5 s. The 201,600-block cells were not timed whole; at the 1-week pace
  they come after about 5,458 s (91 min, four times the 1-week time). Peak resident memory (VmHWM) in that run: each
  child 34.6 to 34.8 MB, the parent 37.9 MB, the resource tracker 17 MB.
- The program itself in its loop, in a container with compose's limits then (4 CPUs, 1 GB), on a stand-in node that
  grows
  a block every 12 s with the golden-2 answers, under a host load of about 10: the forecast started from the first
  block written, and the first file with every row's 7,200-block cells in all three scenarios came 276 s after the
  start (`meta.sim_s` 253.6, the run's own time to 7,200). docker stats every 20 s: 300.4% to 313.9% CPU (median
  301.9%), 83.5 to 84.5 MiB; the container's peak (cgroup memory.peak) 94.3 MiB, 9.2% of the 1 GB limit, with all
  five processes running (the writer, three scenarios, the resource tracker). VmHWM: the writer 39.0 MB, each
  scenario 24.5 to 24.7 MB, the tracker 17.1 MB. That file passes `check_schema.py --p2`; its JSON is 334,188 B and
  its CSV 152,223 B. The image is 178 MB (`docker image ls`).
- A block on the recorded answers over loopback: 3 POSTs, 16 requests, 0.628 MB, 0.1 s computing (the 12-02 sample
  under Log lines). Its JSON is 281,832 B and its CSV 151,407 B without the forecast's cells.

The forecast's inner loops can run about twice as fast (1.9x to 2.0x measured on 7,200 blocks) with byte-equal
outputs and the full test suite passing; this change is ready but not merged for this release. Reaching 3x would need
a deeper rework of the per-block bookkeeping and of the high-precision logarithm series, which now take most of the
remaining time.

## Log lines

The start line names every setting in effect (on a public endpoint: `REQUEST_SPACING=2.0 (a public endpoint: the
floor 2.0, the setting 0.0)`). Then one INFO line a block: POSTs / requests of the block (the head poll not counted),
MB received, seconds reading, computing and in all, the forecast's age (`none`: no forecast shown), rows, the
self-check, and the rows with an undefined ratio. WARN: a jump (after the head is written), a resume point far
past the head or unreadable, a retried POST, a spec change, a self-check mismatch, undefined ratios (README, Data),
HTTP 403 / 429 from a node that is not a public endpoint (one line a pause: 2, 4, 8 ... 300 s). ERROR: no usable
answer from the node, one line a backoff step (2, 4, 8 ... 60 s); an answer that does not decode (one line naming the
block and the error type, the traceback at DEBUG, the same backoff); HTTP 403 / 429 from a public endpoint (an hour of
no reads); a bug (one traceback, the same backoff). After a pause, one INFO line when the node answers again. The last
good files stay. INFO, once a wait: the node's head 2 or more blocks behind the last block written.

The forecast: one INFO line when a run starts (`forecast start block=... scenarios=root,root_miner workers=...
horizons=... step=...`) and one when it is done (`forecast done block=... scenarios=... s=...`); a DEBUG line when
every scenario has reached a horizon; one ERROR line when a run fails (`forecast failed block=... after ... s: ...; the
last finished forecast stays; next run in 300 s`); one INFO line when the shown run is more than 21,600 blocks old and
no longer shown; one INFO line when no finished run fits the block about to be written (`no finished forecast fits
block N: its files wait for a run to finish`), and that block's line then counts the wait in its computing and total
seconds; at start, one INFO line when the saved run is loaded (a WARN line when it is not readable, an older format
included; an INFO line when it was made with other `HORIZONS` or another `FORECAST_STEP`); a fault in the forecast's
own code is one traceback, and the block files go on.

A node that answers 5 s late, recorded on 12-02, before this release (the exact engine, three scenarios; the README's
sample of that day, then into a new folder, `tests/golden_node.py` started 5 s after the writer on port 8766), stopped
by SIGTERM. In this release the `forecast start` line reads `scenarios=root,root_miner` and ends with `step=...`, and
at a fresh start the block line comes only once the first run has finished, after one `no finished forecast fits
block ...` line:

    2026-12-02T15:42:35Z ERROR no usable answer from NODE_URL=http://127.0.0.1:8766 (ConnectionRefusedError: [Errno 111] Connection refused; gave up after 1 attempt); set NODE_URL to your subtensor node's RPC, for example http://<host>:9944; next try in 2 s
    2026-12-02T15:42:37Z ERROR no usable answer from NODE_URL=http://127.0.0.1:8766 (ConnectionRefusedError: [Errno 111] Connection refused; gave up after 1 attempt); set NODE_URL to your subtensor node's RPC, for example http://<host>:9944; next try in 4 s
    2026-12-02T15:42:41Z INFO node answers again after 6 s
    2026-12-02T15:42:41Z INFO forecast start block=9631888 scenarios=none,root,root_miner workers=3 horizons=7200,50400,201600
    2026-12-02T15:42:44Z INFO block=9631888 calls=3/16 mb_down=0.628 read_s=0.0 compute_s=0.1 total_s=2.7 forecast_age=none rows=128 selfcheck=ok undefined=0
    2026-12-02T15:42:50Z INFO stopped: the last files stay

Both 12-02 samples (the README's of that day and this one), offline, from the repo root (one container, no network):

    python -m tests.golden_node 8765 &
    mkdir -p out/state && printf '{"block": 9631000}\n' > out/state/loop.json
    NODE_URL=http://127.0.0.1:8765 OUT_DIR=out RETENTION_BLOCKS=3 python -m dtaostats --selfcheck-netuid 72
    (sleep 5; python -m tests.golden_node 8766) &
    NODE_URL=http://127.0.0.1:8766 OUT_DIR=out2 python -m dtaostats --selfcheck-netuid 72

## What the tests prove

The SCALE reader and the RPC client; the settings and the modelling choices (which observed keys each option changes:
five, `tests/test_choices.py`); the loop (every block in order at its own hash, the catch-up and the jump, the
restart from the resume point, the catch-up bound at its edge on both sides of the head, the wait line from 2 blocks
behind, the past-block folder, retention, backoff and its reset after a good pass, the stop) and every loop setting
and a modelling choice read from the environment by main() (`tests/test_sim_runner.py`); the block line's count of
undefined ratios with the run's own choices (`tests/test_main.py`); the golden-2 run writes files with fixed sha256 (README,
Tests) whose rows lead with the site capture's 15 keys and whose CSV leads with its 48 columns
(`tests/test_writer.py`); the schema, its `meta.choices` closed (`tests/test_schema.py`); function 1 equals the
chain's DynamicInfo; the site parity on the site capture (README, Why our numbers differ); the gate-bar refresh on
the real pair 3; the self-checks; the chain functions, including the golden-1 coinbase replay; the stack's compose
file and the smoke check. The forecast:

| what | test |
|---|---|
| the adapter's input equals the recorded block; the forecast on it is byte-equal | `tests/test_sim_adapter.py` |
| one forecast block equals the chain's next block (132 of 132) | `tests/test_sim_adapter.py` |
| the forecast's checks of the gamma map, the add-on and the escrow | `tests/test_sim_adapter.py`, `tests/test_entry.py` |
| the runner: children, nested horizons, `FORECAST_STEP` handed to the forecast only when it is not 1, a cold start writes no file before its first run has finished, a restart shows the saved run | `tests/test_sim_runner.py` |
| a whole loop run through main() with a stand-in forecast: every scenario and horizon, the shared checker passes | `tests/test_sim_runner.py` |
| what a file shows: a finished run whole, never a run in progress, none, stale, other `HORIZONS` or step, registered again, the schema | `tests/test_sim_publish.py` |
| today's columns from the scenarios; the refused pair; the choices read at start | `tests/test_sim_publish.py`, `tests/test_run_choices.py` |
| the step: a step of 1 is the exact engine byte for byte; at step 36 the epoch heights, deferrals and bookkeeping equal the exact engine's over 720 and 7,200 blocks; each step's TAO credit balances; a due Null subnet takes its block alone; another consensus value is labelled, never run as Yuma | `tests/test_forecast_step.py` |
| the chain functions the forecast is built on | `tests/test_closure.py`, `tests/test_entry.py` and the other chain tests |

The stack smoke's rule: the served JSON must re-serialize to itself and equal the golden pin once its 3 clock values
(`time`, `meta.http_seconds`, `meta.wall_seconds`) are set to the golden run's, and those 3 must be finite floats
inside the bounds `WRITE_TIME < time <= the smoke's clock` (`WRITE_TIME` in `tests/fakes.py`),
`16 <= wall_seconds <= 600` and `0 <= http_seconds <= wall_seconds`; the served CSV must be byte-equal to its pin.

## Layout

    dtaostats/__main__.py, main.py     python -m dtaostats; the run and its stages, the loop, the block files, the stop
    dtaostats/config.py, choices.py    the settings and the eight modelling choices, each checked
    dtaostats/rpc.py                   the one paced JSON-RPC client
    dtaostats/reads.py, decode.py      what a run reads at one hash; the strict SCALE reader and storage-key hashing
    dtaostats/selfcheck.py             the per-run comparisons with the chain's runtime calls
    dtaostats/fields.py                function 1 (the direct fields) and function 14 (the site's derived fields)
    dtaostats/writer.py                the emission terms, the rows, both files, the atomic write
    dtaostats/chain/                   ports of the v497 chain code (emission, gate, buys, eTAO, swap, epoch, step)
                                       and the forecast (forecast.py, sim.py; step.py: The step)
    dtaostats/forecast/                the forecast's input (adapter.py), its child processes (runner.py), what a file
                                       shows (publish.py), today's columns (legacy.py), the saved run (state.py)
    tests/                             pytest; conftest.py (the network guard), fakes.py (recorded node),
                                       golden_node.py (the stand-in node), fake_forecast.py (a stand-in forecast)
    tests/fixtures/                    recorded chain answers and site captures; its README lists each file
    schema/                            the shared contract; tests/check_schema.py is its shared checker
    tools/time_forecast.py             times one forecast per scenario on the recorded golden block 2
    tools/cross_check.py               the none scenario from golden block 2, each cell with its exact inputs (README)
    Dockerfile, docker-compose.yml     the writer's image; the stack and its smoke (tests/stack_smoke.py)
    web/                               the page's build context: the frontend at 4bd732b8300c, byte for byte
    requirements-dev.txt, pyproject.toml, .dockerignore   the pinned test runner and its settings
    LICENSE, coldev.json, submit_work.py                  upstream files, unchanged
