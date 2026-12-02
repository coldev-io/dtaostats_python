# dtaostats (Python backend)

The backend of the dtaostats rebuild. A Python 3.12 service, standard library only, follows the Bittensor chain
block by block: for every finalized block it reads the subnet state at that block and writes the two files
dtaostats.io serves, `dtaostats.json` and `dtaostats.csv` (today's keys and columns in today's order, plus the v497
chain features as new keys), and keeps that block's JSON as `blocks/dtaostats-<block>.json`.

## Quick start

On the machine that runs your subtensor node (its JSON-RPC on port 9944):

    docker compose up -d

This builds both images and starts the project `coldev-p2`: the writer (`backend`) and the page (`web`, the
frontend's image) on port 8080. The writer reads `http://127.0.0.1:9944` (host networking, no port of its own) and
writes every finalized block in order, one INFO line a block, into the shared volume `data` (`/data`):

    dtaostats.json                   the newest block; the page serves it, and the CSV, read-only
    dtaostats.csv                    the newest block as CSV
    blocks/dtaostats-<block>.json    each block's JSON, the newest 7,200 (one day, about 1.73 GB)
    state/loop.json                  the newest block written, {"block": N}: a restart resumes after it

Another node: `NODE_URL=http://<host>:9944 docker compose up -d` (Configuration). `docker compose down` stops all reads.

## What is the same, what is new

The same: the started non-root subnets in ascending price (128 rows at block 9,631,888, the site's rows in the site's
order), today's 15 JSON keys and 48 CSV columns in today's order and types. At that block `price`, `trading_price`,
`tao_in`, `alpha_in` and the CSV `registered_at`, `alpha_protocol`, `w2`, `TH` and `TH0f` equal today's on 128 of 128
rows (rel 1e-9). `trading_price` is the chain's spot: `observed.trading_price_bits` / 2^64.

New, per subnet in `observed` and at the top level:
- chain buys: the last block's chain-buy TAO (SubnetExcessTao) and the protocol alpha it holds;
- eTAO: the block's alpha split by the subnet's own SubnetEmissionWeights into burn / recycle / owner /
  validator / miner / gamma (`etao`), and `burnpct` from the subnet's own miner slot;
- the emission gate: the subnet's TAO award (`tao_emission`), its share after the gate and the enable
  switch (`emission_share`), its Hill factor (`gate`), the bar and its rank;
- gamma: its part of the alpha split (the conversion is not built, see Known limits);
- the Balancer pool: quote weight, fee rate, both reservoirs, the chain's U64F64 spot; the moving price
  and `dereg_next`; every amount also as a decimal string (`*_rao`), every fixed-point value as bits (`*_bits`).

### Why our numbers differ

Golden block 2 (9,631,888): our files (the run under Logs) against the site's capture of the same block
(2026-12-02T04:49:10Z, `tests/fixtures/dtaostats-io-044910Z/`). One row per changed column; "rows" =
rows of 128 not equal at rel 1e-9; today / ours / delta on the example subnet. The counts are asserted
in `tests/test_site.py` (`python -m pytest tests/test_site.py`); the ledger rows are CHAINMAP r2 part D.

| column | rows | today | ours | delta | cause (ledger row) | proof |
|---|---|---|---|---|---|---|
| alpha_out | 65 | SN7 49454.36824 | 31981.36824 | -17473 | OPEN: today is higher by exactly 17,473 alpha on 63 rows (4,950 on SN65, 2,003 on SN66); ours = SubnetAlphaOut = DynamicInfo.alpha_out | test_why_our_numbers_differ |
| alpha_held | 128 | SN72 1836952.909 | 1834616.322 | -2336.59 | definition (27): today = alpha_out - the sum of holdings; ours = alpha_out - AlphaAssets.AlphaBurned | same |
| alpha_burned | 128 | SN72 715638.0591 | 717974.6456 | +2336.59 | definition (27), as alpha_held | same |
| alpha_ratio | 128 | SN72 1.844087972 | 1.846436622 | +0.00234865 | follows alpha_held: the formula fits today's rows 128/128 | test_d01_d02_d03... |
| tao_locked | 128 | SN72 3442.769767 | 3444.310201 | +1.54043 | follows alpha_held (D01 128/128) | test_d01_d02_d03... |
| low_price | 128 | SN72 0.0006589719546 | 0.0006595617878 | +5.89833e-07 | follows alpha_held (D02 128/128) | test_d01_d02_d03... |
| liq_price | 128 | SN72 0.002890489179 | 0.002894170536 | +3.68136e-06 | follows alpha_held (D04 104 + 24 of 128; 32) | test_d04... |
| tao_dereg_excess | 47 | SN72 467.6907098 | 469.5212196 | +1.83051 | follows alpha_held (D05; the 81 zero rows stay 0; 32) | test_d05... |
| eq_price (CSV) | 128 | SN72 0.002635887818 | 0.002638247151 | +2.35933e-06 | follows alpha_held (D03 128/128) | test_d01_d02_d03... |
| low_price/price% (CSV) | 128 | SN72 42.0414 | 42.079 | +0.0376 | follows alpha_held (D16 128/128) | test_d16... |
| liq_price/price% (CSV) | 128 | SN72 184.4088 | 184.6437 | +0.2349 | follows alpha_held (D16 128/128) | test_d16... |
| alpha_burned% (CSV) | 128 | SN72 28.0358 | 28.1273 | +0.0915 | follows alpha_burned (D16 128/128) | test_d16... |
| root_prop | 128 | SN72 0.1450554416 | 0.1450556628 | +2.21205e-07 | definition (15): today = R w / (R w + alpha_in + alpha_out) on its own end-of-block numbers (128/128); ours = RootProp as the block-start hook stored it | test_why_our_numbers_differ |
| burnpct | 60 | SN72 0.41 | 0.3300099999 | -0.07999 | eTAO (20, D15): the own miner slot (SN72 33.001%; the default slot is 0.41000229, not 0.41) x MinerBurned | test_d15... |
| miner_burn (CSV) | 37 | SN43 0 | 78.9895 | +78.9895 | OPEN: today's value is not MinerBurned at the block on 37 rows (26) | test_d15... |
| yield_4wpct, 9 CSV yield / price-drop columns | 128 | numbers | null / empty | - | the simulation is not built (SA01b scenarios) | meta.model_pending |
| X1 ... gain140000 (16 CSV columns) | 128 | numbers | empty | - | OPEN, no known formula (MATRIX D00, D06-D11) | test_open_fields... |

### The runtime-change ledger (CHAINMAP r2 part D, 37 rows)

| state | rows |
|---|---|
| in the files | 1, 3, 4 (emission, alpha schedule, full alpha_out); 6, 8, 9, 10, 11 (shares, miner-burn reweight, gate, switch, emit set); 14, 16, 17 (protocol alpha, Balancer price, reservoirs); 20, 25, 26, 27 (eTAO slots, owner slot, MinerBurned, AlphaBurned); 32, 33 (dissolve split, prune order); the stored values of 5, 13, 15 |
| in `dtaostats.chain`, tested on golden block 1, not called by a run yet | 5 (price EMA), 12 (injection), 13 (chain-buy swap), 15 (root proportion), 19 (fees), 21, 22 (root's share, root-sell flag), 29 (epoch timing) |
| LATER (with the simulation) | 2, 23, 24, 28 (gamma conversion), 30, 31, 34; System.Events folding (the stdlib reader cannot decode the event enum without the runtime metadata) |
| NOT (dead code or off at v497) | 7, 18, 35, 36, 37 |

## Design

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
- Keeping up: a block is 3 POSTs, 14 requests. Unpaced on the owners' node that is far below the 12 s block time
  (0.1 s on the recorded answers over loopback), so the writer keeps up. On a public endpoint the 2 s floor makes a
  block about 28 s: the writer falls behind, and about every 40 minutes it jumps.
- A site formula is used only where it is proven on today's rows (MATRIX section D); the rest is null.

**Assumptions.**
- SA00: each output names its phase. `observed` is at-H; its `tao_emission`, `emission_share`, `gate` and
  `etao` are the terms of H+1's block-start hook computed from H's state (pure functions of H). On a bar
  refresh block ((H+1) % 360 == 0) they use the refreshed bar, shown in `next.EmissionGateBar`; on the real
  pair 9,632,519 / 9,632,520 it equals the bar the chain stored at H+1 (tests/test_pair3.py).
- SA01b: sell_scenario per field: the 4 legacy yields = none; price drops and net 4w = root; `yield_4wpct` =
  root_miner; new fields = none (`meta.sell_scenario`). SA02: oracle maintained (`meta.oracle`). SA03: a
  block author is present. SA04: no user extrinsics after H. SA07 / SA08: chain integers, production Config.
  SA01-SA04 bind the simulation; no OBSERVED-H number depends on them.

**Exact vs forecast.** Labels (`meta.labels`): OBSERVED-H, PROJECTED-H+1, SIMULATED. Exact = bit-equal:

| check | block | equal | test |
|---|---|---|---|
| function 1 vs the chain's get_all_dynamic_info | 9,631,888 | 128 of 128 | test_fields |
| spot price vs current_alpha_price_all, floored | 9,631,888 | 132 of 132 | test_selfcheck |
| 12 per-subnet coinbase counters + EmissionGateBar, H -> H+1, when every buy and injection resolves | 9,632,036 -> 9,632,037 | 132 of 132 each | test_golden |

Conditions: spec 497 at both ends, no migration in the pair (SA09), the funding conditions of test_golden.

**Next steps.**
- The one-block step in a run (`next`, PROJECTED-H+1): `chain.sim.advance_block` is tested, not yet called.
- The 28-day simulation for `yield_4wpct` and the 9 CSV yield / drop columns, per SA01b.
- Gamma conversion (functions 9-10) and System.Events folding.
- The site's holdings-based alpha_held as an optional paged read (CHAINMAP E2).

## Data

Input: JSON-RPC at one finalized hash: `chain_getFinalizedHead`, `chain_getHeader`, `state_getRuntimeVersion`,
`state_getKeysPaged` (the NetworksAdded keys), `state_queryStorageAt` (16 globals and 45 per-subnet maps, up
to 2,048 keys a request), `state_call` (current_alpha_price_all, get_block_emission, get_subnet_to_prune,
and for one subnet get_subnet_emission_weights and both sim_swaps).

`dtaostats.json`: `time` (the write time), `block`, one `sn<netuid>` per row with today's 15 keys flat and
the new numbers in `observed`; then `emission_gate_bar` (+ `_bits`), `emission_bar_rank`, `block_emission`
(+ `_rao`), `dereg_next`, `totals`, `next` (only when the emission terms use a refreshed gate bar:
`{"EmissionGateBar": "<bits>"}`) and a closed `meta` (block, hash, block time, spec version, the run's
calls, requests, bytes and seconds, labels, `not_started`, `model_pending`, the self-check result, the run's
`settings` and the modelling `choices`, empty for now).
Legacy amounts are TAO / alpha floats as today; every rao amount is also a decimal string (`*_rao`) and every
fixed-point value its raw bits (`*_bits`), so no integer above 2^53 is a JSON number. Undefined: a ratio with a zero
denominator, `tao_locked` / `low_price` when alpha_in + alpha_held - alpha_protocol <= 0, a negative alpha_held and
all it feeds: 0.0 in legacy keys (null only for `yield_4wpct`, `meta.model_pending`), null in `observed`, one WARN line.

`dtaostats.csv`: today's 48 columns and `trading_price`, then each new column named by its JSON path:
`observed.<key>`, `observed.etao.<part>` (later `next.<ChainName>`, `sim.<scenario>.<horizon>.<key>`), 95 unique
header names. Today's columns keep two site rules: `registered_at` = max(NetworkRegisteredAt, 4,920,350) (128 of 128;
`observed.registered_at` is the raw block) and an exact zero in `alpha_protocol` and `tao_dereg_excess` is written `0`.

The contract is SCHEMA r1e, `schema/dtaostats.schema.json` (sha12 bd23bae7d7b5; the frontend and the docs copy it):
`tests/check_schema.py --p2` on the golden-2 JSON gives `block=9631888 subnets=128 keys=8202 mismatches=0`,
and the site's capture passes in schema-only mode (`tests/test_schema.py`). Both files are written to a temp
file and renamed into place: a reader never sees a partial file; a failed run keeps the last good files.

## Configuration

| setting | default | meaning |
|---|---|---|
| `NODE_URL` | none in the code; compose: `http://127.0.0.1:9944` | the node's JSON-RPC, http:// or https://; direct (`*_proxy` ignored), no redirects |
| `REQUEST_SPACING` | `0.0` | seconds between requests, 0 to 60 |
| `POLL_SECONDS` | `1.0` | the wait before the next look at an unmoved finalized head, above 0 to 60 |
| `CATCH_UP_BLOCKS` | `100` | the furthest behind the head that every block is still written, 1 to 7,200; further, one jump. A node that is not an archive node keeps only recent states (256 blocks by default), so keep it below that there |
| `RETENTION_BLOCKS` | `7200` | the newest block files kept in `blocks/`; 0 keeps none |
| `HORIZONS` | `7200,50400,201600` | the forecast horizons in blocks, strictly increasing (recorded; nothing forecasts yet) |
| `OUT_DIR` | `/data` | an existing folder for the files |
| `LOG_LEVEL` | `INFO` | `DEBUG` adds a line per stage of each block |
| `--once` | off | one block, the finalized head; exit 0 or 1 |
| `--block N` | off | one block, N (an archive node), its two files in `<OUT_DIR>/past/<N>/`; never the latest pair, `blocks/` or `state/`; exit 0 or 1 |
| `--selfcheck-netuid N` | the rotation | the subnet of the per-subnet self-checks |
| `PORT`, `P1_CONTEXT` | `8080`, the frontend's repo | `web`'s published port and build context (Running) |

Pacing: `REQUEST_SPACING` holds for every node, and the two public endpoints in `rpc.PUBLIC_ENDPOINTS` (the exact host, any case or port) get at least 2 s.

The code has no default node: a missing, empty or non-http(s) `NODE_URL`, or any bad value, exits 2 with one line
before any request, so no test or run reaches a node by accident. The one default is the `NODE_URL` line of
`docker-compose.yml`. Compose sets each default as `${NAME-default}`: an unset name takes it, a set but empty one
is refused. Each run records its settings in the JSON's `meta.settings`, the node as scheme://host:port only (a
user, password, path or query is never logged or written), and its modelling choices in `meta.choices`.

## Running

`docker compose up -d` is the one stack: the writer (`backend`) fills the volume `data`; the page (`web`, the
frontend's image, no `DATA_URL`: it asks no other server) serves it read-only from `/srv/data`.

`web` builds the frontend's repo by git URL at a full sha (the `context:` line). After the merge that line points at
the owners' frontend repo. To build a sibling clone instead: `P1_CONTEXT=../dtaostats_frontend docker compose up --build`.

The stack smoke (profile `smoke`: an internal network with no way out, no port) runs a node stand-in with the
golden-2 answers, the writer once, the page, and a stdlib check that both served files come from the folder and equal
the golden pins (the JSON with its clock values, bounded to a real run's, set to the golden run's). It is offline
only with `P1_CONTEXT` set to a local copy of the frontend and both base images present (else the build fetches the
frontend from GitHub and pulls a missing base); it tests the `context:` sha as a `git archive` folder, not a working
tree. The last `smoke` is load-bearing: without it, `up` also starts `backend` (the live node) and `web` (port 8080).

    mkdir ../p1-<sha> && git -C ../dtaostats_frontend archive <sha> | tar -x -C ../p1-<sha>
    P1_CONTEXT=../p1-<sha> docker compose -p coldev-p2-smoke --profile smoke up --build --exit-code-from smoke smoke
    docker compose -p coldev-p2-smoke --profile smoke down -v

Deploy: both restart unless stopped, on read-only root filesystems. The writer runs as a non-root user with 2 CPUs
and 1 GB on the host's network (the node's port on 127.0.0.1); it is healthy while `dtaostats.json` is younger than
300 s (25 blocks), and a stop gives it 90 s: after SIGTERM it sends no new request and no retry and every wait ends;
only a request in flight finishes or times out (60 s at most), then it exits 0. A block whose answers are all in is
written; any other is left for the next start. Its image is 178 MB (`docker image ls`, 2026-12-02), the
`python:3.12-slim` base and a 133 kB package. The page: the frontend's hardening (`/tmp` in memory, no
capabilities, `/healthz`). Disk: a block JSON is 240,250 B on golden 2, so the default `RETENTION_BLOCKS` keeps
7,200 x 240,250 B = 1,729,800,000 B (about 1.73 GB, one day of blocks), next to the latest pair (240,250 + 115,378
B).

## Logs

The loop on the recorded golden-2 answers on loopback (no network; from the repo root), restarted with a resume
point 888 blocks back (`out/state/loop.json` holding `{"block": 9631000}`) and `RETENTION_BLOCKS=3`; then, into a
new folder, a node that answers 5 s late. Each ended by SIGTERM:

    python -m tests.golden_node 8765 &
    NODE_URL=http://127.0.0.1:8765 OUT_DIR=out RETENTION_BLOCKS=3 python -m dtaostats --selfcheck-netuid 72

    2026-12-02T14:27:21Z INFO dtaostats 0.1.0 loop: NODE_URL=http://127.0.0.1:8765 REQUEST_SPACING=0.0 POLL_SECONDS=1.0 RETENTION_BLOCKS=3 CATCH_UP_BLOCKS=100 HORIZONS=7200,50400,201600 OUT_DIR=out LOG_LEVEL=INFO spec=497
    2026-12-02T14:27:21Z INFO block=9631888 calls=3/14 mb_down=0.604 read_s=0.0 compute_s=0.1 total_s=0.1 forecast_age=none rows=128 selfcheck=ok undefined=0
    2026-12-02T14:27:21Z WARNING jumped from block 9631000 to the finalized head 9631888: 887 blocks skipped (9631001..9631887), more than the catch-up bound of 100
    2026-12-02T14:27:26Z INFO stopped: the last files stay

    2026-12-02T14:27:27Z ERROR no usable answer from NODE_URL=http://127.0.0.1:8766 (ConnectionRefusedError: [Errno 111] Connection refused; gave up after 1 attempt); set NODE_URL to your subtensor node's RPC, for example http://<host>:9944; next try in 2 s
    2026-12-02T14:27:29Z ERROR no usable answer from NODE_URL=http://127.0.0.1:8766 (ConnectionRefusedError: [Errno 111] Connection refused; gave up after 1 attempt); set NODE_URL to your subtensor node's RPC, for example http://<host>:9944; next try in 4 s
    2026-12-02T14:27:33Z INFO node answers again after 6 s
    2026-12-02T14:27:33Z INFO block=9631888 calls=3/14 mb_down=0.604 read_s=0.0 compute_s=0.1 total_s=0.1 forecast_age=none rows=128 selfcheck=ok undefined=0

The start line names every setting in effect (on a public endpoint: `REQUEST_SPACING=2.0 (a public endpoint: the
floor 2.0, the setting 0.0)`). Then one INFO line a block: POSTs / requests of the block (the head poll not counted),
MB received, seconds reading, computing and in all, the forecast's age (`none`: no forecast yet), rows, the
self-check, and the rows with an undefined ratio. WARN: a jump (after the head is written), a resume point far
past the head or unreadable, a retried POST, a spec change, a self-check mismatch, undefined ratios (Data), HTTP
403 / 429 from a node that is not a public endpoint (one line a pause: 2, 4, 8 ... 300 s). ERROR: no usable answer
from the node, one line a backoff step (2, 4, 8 ... 60 s); an answer that does not decode (one line naming the block
and the error type, the traceback at DEBUG, the same backoff); HTTP 403 / 429 from a public endpoint (an hour of no
reads); a bug (one traceback, the same backoff). After a pause, one INFO line when the node answers again. The last
good files stay. INFO, once a wait: the node's head 2 or more blocks behind the last block written.

## Tests

The suite, with the network cut (`.deps` once, the one step that needs the network):

    IMAGE=python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b
    docker run --rm -v "$PWD":/w -w /w $IMAGE pip install --require-hashes -r requirements-dev.txt --target .deps
    docker run --rm --network none -v "$PWD":/w:ro -w /w -e PYTHONPATH=/w/.deps -e PYTHONDONTWRITEBYTECODE=1 \
      $IMAGE python -m pytest -q -p no:cacheprovider

Without Docker: `pip install --require-hashes -r requirements-dev.txt`, then `python -m pytest`. Either way
`tests/conftest.py` refuses any connection to a host other than 127.0.0.1, ::1 or localhost for the whole
session, and `tests/test_network.py` holds the public endpoints to one place (`dtaostats/rpc.py`) and the default
node to one line (`docker-compose.yml`).

`438 passed, 133 subtests passed`, offline. They prove: the SCALE reader and RPC client; the settings; the loop (every block in order
at its own hash, the catch-up and the jump, the restart from the resume point, the past-block folder, retention,
backoff, the stop); the golden-2 run writes files with fixed sha256 (JSON b4f701420c37..., CSV 3479f7b97452...);
function 1 equals the chain's DynamicInfo;
section D parity on the site capture; the gate-bar refresh on the real pair 3; the self-checks; the chain
functions, including the golden-1 coinbase replay; the stack's compose file and the smoke check.
The smoke's rule: the served JSON must re-serialize to itself and equal the golden pin once its 3 clock values (`time`, `meta.http_seconds`, `meta.wall_seconds`) are set to the golden run's, and those 3 must be finite floats inside the bounds `WRITE_TIME < time <= the smoke's clock` (`WRITE_TIME` in `tests/fakes.py`), `16 <= wall_seconds <= 600` and `0 <= http_seconds <= wall_seconds`; the served CSV must be byte-equal to its pin.

## Dependencies

Runtime dependencies: none beyond the Python standard library. Tests: `requirements-dev.txt` pins pytest 9.2.0 (MIT; the test runner)
and its 4 transitive dependencies (iniconfig 2.3.1, packaging 26.4, pluggy 1.7.0, pygments 2.21.0), each with
`==` and `--hash`. The image is the Docker Official Image `python:3.12-slim`, pinned by digest.

## Layout

    dtaostats/__main__.py     python -m dtaostats
    dtaostats/main.py         the run and its stages, the loop, the block files, the start and the stop
    dtaostats/config.py       the settings, each checked
    dtaostats/rpc.py          the one paced JSON-RPC client
    dtaostats/reads.py        what a run reads at one hash, and its decode into a Snapshot
    dtaostats/decode.py       the strict SCALE reader and storage-key hashing
    dtaostats/selfcheck.py    the per-run comparisons with the chain's runtime calls
    dtaostats/fields.py       function 1 (the direct fields) and function 14 (the site's derived fields)
    dtaostats/writer.py       the emission terms, the rows, both files, the atomic write
    dtaostats/chain/          ports of the v497 coinbase (emission, gate, buys, eTAO, swap, epoch, step)
    tests/                    pytest; conftest.py (the network guard), fakes.py (recorded node), golden_node.py
    tests/fixtures/           recorded chain answers and site captures; its README lists each file
    schema/                   SCHEMA r1e, the shared contract; tests/check_schema.py is its shared checker
    Dockerfile, docker-compose.yml, .dockerignore   the writer's image; the stack and its smoke (tests/stack_smoke.py)
    requirements-dev.txt, pyproject.toml            the pinned test runner and its settings
    LICENSE, coldev.json, submit_work.py            upstream files, unchanged

## Known limits

- No `sim`, and `next` holds only a refreshed gate bar: `yield_4wpct`, the 9 CSV yield / drop columns and
  `totals.root_sell_tao_per_block` are null or empty (`meta.model_pending`).
- 16 CSV-only columns (X1, X2, stakef, phi, adebt, abought, underwater, F, gain, gain100 ... gain140000) are
  empty: their formulas are unknown. TH0f = stakef + phi and adebt = alpha_in x phi hold on today's rows,
  but phi is not a constant (0.05 on 122 of 128).
- TH is a site constant ("3000" on 128 of 128 rows of both cached captures, blocks 9,631,583 and 9,631,888)
  and TH0f = TH / tao_in on 128 of 128 (rel 1e-9); what TH means is open (MATRIX D06).
- alpha_held is the chain-counter form, not today's sum of holdings; the alpha_out and miner_burn gaps with
  today's site are open.
- Gamma conversion is not built, so `gamma_sell_alpha` is not written. System.Events is not read.
