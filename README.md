# dtaostats (Python backend)

Part 2 of the dtaostats rebuild. A Python 3.12 service, standard library only, reads Bittensor subnet state
from a finney node at one finalized block and writes the two files dtaostats.io serves, `dtaostats.json` and
`dtaostats.csv`: today's keys and columns in today's order, plus the v497 chain features as new keys.

## Quick start

    docker compose up

This builds both images and starts the project `coldev-p2`: the writer (`backend`), one run every 10 finalized
blocks (2 minutes) with 7 INFO lines a run, and the page (`web`, Part 1's image) on port 8080, which serves the
writer's two files from the shared `data` volume. The writer reaches one host, the public finney entrypoint named
on the `NODE_URL` line of `docker-compose.yml`, with 3 POSTs (13-14 JSON-RPC requests) a run. Set `NODE_URL` to
read your own node instead (see Configuration); `docker compose down` stops all reads.

## What is the same, what is new

The same: the started non-root subnets in ascending price (128 rows at block 9,631,888, the site's rows in the site's
order), today's 15 JSON keys and 48 CSV columns in today's order and types, each computed the way the site computes
it unless a modelling choice below says otherwise. At that block, with the default choices, `price`, `trading_price`,
`low_price`, `tao_in`, `alpha_in`, `alpha_held`, `alpha_ratio`, `tao_locked`, `liq_price` and the CSV
`registered_at`, `alpha_protocol`, `w2`, `TH` and `TH0f` equal today's on 128 of 128 rows (rel 1e-9); with
`ALPHA_OUT=site`, so do `alpha_out`, `alpha_burned`, `root_prop` and the four yield columns (at 4 decimals).
`trading_price` is the chain's spot: `observed.trading_price_bits` / 2^64.

New, per subnet in `observed` and at the top level:
- chain buys: the last block's chain-buy TAO (SubnetExcessTao) and the protocol alpha it holds;
- eTAO: the block's alpha split by the subnet's own SubnetEmissionWeights into burn / recycle / owner /
  validator / miner / gamma (`etao`), and `burn_share`, the subnet's own miner slot x MinerBurned;
- the emission gate: the subnet's TAO award (`tao_emission`), its share after the gate and the enable
  switch (`emission_share`), its Hill factor (`gate`), the bar and its rank;
- gamma: its part of the alpha split (the conversion is not built, see Known limits);
- the observed yields: `yield_per_day`, `_week`, `_4week` and `_year` from the next block's validator alpha over
  the staked alpha base (see Data);
- the chain's own numbers where the legacy keys follow the site: `alpha_out_rao` (SubnetAlphaOut),
  `alpha_out_unburned` (SubnetAlphaOut - AlphaAssets.AlphaBurned), `alpha_burned_counter` (AlphaBurned),
  `root_prop_stored` (RootProp), `burn_share`; each choice below can put one of them in its legacy key;
- the Balancer pool: quote weight, fee rate, both reservoirs, the chain's U64F64 spot; the moving price
  and `dereg_next`; every amount also as a decimal string (`*_rao`), every fixed-point value as bits (`*_bits`);
- `drain_note`, per row: "null consensus: if no UID holds stake, this drain goes to miners, not validators" on a
  subnet whose SubnetEpochConsensus is Null, else null.

### Next-block check against the chain

We compute the next block from block H's state with the chain's own integer arithmetic (`dtaostats/chain`) and
compare it with what the chain actually wrote at H+1. These are all the recorded H / H+1 pairs in `tests/fixtures`
(the two reads at 9,631,790 and 9,631,806 are single blocks); the H+1 counters are those the fixtures hold.

| pair | H -> H+1 | counters | keys compared | mismatches | proof |
|---|---|---|---|---|---|
| golden 1 | 9,632,036 -> 9,632,037 | 13: 12 per subnet on 132 subnets, and EmissionGateBar | 1,585 (1,257 from H's state alone; the other 328 with the block's outcomes given: its buys, injections and refunds succeed, no later write) | 0 | `tests/test_golden.py::GoldenBlockTests::test_all_thirteen_counters` |
| golden 2 | 9,631,888 -> 9,631,889 | 1: PendingValidatorEmission | 128 | 0 | `tests/test_yields.py::test_validator_alpha_is_the_chains_own_increment_at_the_child_block` |
| pair 3 | 9,632,519 -> 9,632,520 | 1: EmissionGateBar, on a refresh block | 1 | 0 | `tests/test_pair3.py::test_the_refreshed_bar_the_writer_shows_at_h_is_the_bar_the_chain_stored_at_h_plus_1` |

### Modelling choices

Eight settings, read at start (`dtaostats/choices.py`); a bad value stops the start with one line naming the setting
and its allowed values. Each run records all eight in `meta.choices`. A default is today's site meaning, except
where the site is provably wrong against the chain at the live release (a named chain fix, or a type cut that loses
data): there the default is the chain's value and the option gives the site's. `observed` carries the chain's
numbers whatever the choices.

| setting | default | other option | what it sets |
|---|---|---|---|
| `ALPHA_OUT` | `chain`: SubnetAlphaOut | `site`: SubnetAlphaOut plus the site's fixed patch, 17,473 alpha on netuids 1-64, 4,950 on 65, 2,003 on 66 | the legacy `alpha_out`, and the `alpha_burned`, `root_prop` and yields made from it. The default is the chain's, not today's site value, because the site counts the old correction twice: its patch covers the SubnetAlphaOut undercount after the RAO launch, which the chain has corrected itself since runtime 446 (pallets/subtensor/src/migrations/migrate_fix_rao_alpha_out_accounting.rs, table at :23-80) |
| `ALPHA_HELD` | `site`: TotalAlphaStaked + SubnetProtocolAlpha | `unburned`: SubnetAlphaOut - AlphaAssets.AlphaBurned, two counters the chain never compares (it can be below zero: then undefined) | the legacy `alpha_held` and all made from it; `meta.alpha_held_source` names it |
| `ALPHA_BURNED` | `site`: the legacy alpha_out less the site's alpha_held | `counter`: AlphaAssets.AlphaBurned | the legacy `alpha_burned` and `alpha_burned%` |
| `ROOT_PROP` | `site`: R w / (R w + alpha_in + alpha_out), R = root's SubnetTAO, w = TaoWeight | `stored`: the RootProp the block-start hook stored | the legacy `root_prop` |
| `BURN_PCT` | `site`: 0.41 x MinerBurned | `slot`: the subnet's own miner slot x MinerBurned (`observed.burn_share`) | the legacy `burnpct` |
| `YIELD_BASE` | `site`: 100 x 7200 x the block's alpha-out emission x 0.41 x (1 - root_prop) / TotalAlphaStaked a day; x 7, 28, 365.25 | `stake`: the observed yields | today's four CSV yield columns. The site's base counts staked alpha only, at a flat 41% validator slot, while ours uses the subnet's real slot and the chain's root carve |
| `ROOT_SELL` | `all` | `none` | recorded only: the sell scenario of the simulation, not built yet |
| `MINER_SELL` | `all` | `none` | recorded only, as `ROOT_SELL` |

`miner_burn` is no choice: it is 100 x MinerBurned, the chain's value at the block.

### Why our numbers differ

Golden block 2 (9,631,888): our files with the default choices (the run under Logs) against the site's capture of
the same block (2026-12-02T04:49:10Z, `tests/fixtures/dtaostats-io-044910Z/`). One row per column that still
differs; "rows" = rows of 128 not equal at rel 1e-9 (CSV cells at 4 decimals: not the same text); today / ours /
delta on the example subnet. The counts are asserted in `tests/test_site.py` (`python -m pytest tests/test_site.py`);
the ledger below lists the v497 runtime changes by number.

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
| yield_4wpct, 5 CSV yield / price-drop columns | 128 | numbers | null / empty | - | the simulation is not built | meta.model_pending |
| X1 ... gain140000 (16 CSV columns) | 128 | numbers | empty | - | no known formula yet | test_open_fields_relations_hold_but_their_inputs_are_unknown |

### The runtime-change ledger (37 rows)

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
- One finalized block hash per run, 3 POSTs: the head; one batch with the header, runtime version, 3 runtime
  calls, the subnet list and about 6,000 storage values; the per-subnet self-checks. Not per-key latest
  reads: every number describes one state and a re-read of the hash gives the same files.
- The chain's own integer arithmetic (`dtaostats.chain`, ports of the v497 coinbase), so the self-checks can
  demand equality: the spot price vs current_alpha_price_all and the emission vs get_block_emission.
- The public endpoint, paced at 2 s per request, 1 hour of no reads after HTTP 403 / 429. Not a local node.
- A site formula is used only where it is proven on today's rows (MATRIX section D); the rest is null.

**Assumptions** (SIM-ASSUMPTIONS r1a).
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
`state_getKeysPaged` (the NetworksAdded keys, and the UnconvertedGammaEmission keys: one page of up to 999, a
full page of 1,000 is an error), `state_queryStorageAt` (16 globals, 47 per-subnet maps with TotalAlphaStaked and
SubnetEpochConsensus among them, and the values of those gamma keys, up to 2,048 keys a request), `state_call`
(current_alpha_price_all, get_block_emission, get_subnet_to_prune, and for one subnet get_subnet_emission_weights
and both sim_swaps). The number of HTTP requests depends on the run and the block: one `state_queryStorageAt` per
2,048 keys, and a first run reads the subnets' keys in its third POST, a later run in its second; about 15-17 at
today's subnet count. `meta.requests` and the run's summary line give the count each run measured.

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
numbers in `observed` and `drain_note`; then `emission_gate_bar` (+ `_bits`), `emission_bar_rank`, `block_emission`
(+ `_rao`), `dereg_next`, `totals`, `next` (only when the emission terms use a refreshed gate bar:
`{"EmissionGateBar": "<bits>"}`) and a closed `meta` (block, hash, block time, spec version, the run's
calls, requests, bytes and seconds, labels, `not_started`, `model_pending`, the self-check result).
Legacy amounts are TAO / alpha floats as today; every rao amount is also a decimal string (`*_rao`) and every
fixed-point value its raw bits (`*_bits`), so no integer above 2^53 is a JSON number. Undefined: a ratio with a zero
denominator, `tao_locked` / `low_price` when alpha_in + alpha_held - alpha_protocol <= 0, a negative alpha_held and
all it feeds: 0.0 in legacy keys (null only for `yield_4wpct`, `meta.model_pending`), null in `observed`, one WARN line;
a yield base S0 <= 0 leaves the four yields null in `observed` and their CSV cells empty.

`dtaostats.csv`: today's 48 columns and `trading_price`, then each new column named by its JSON path:
`observed.<key>`, `observed.etao.<part>` (later `next.<ChainName>`, `sim.<scenario>.<horizon>.<key>`), and
`drain_note` last: 104 unique header names. Today's columns keep two site rules: `registered_at` =
max(NetworkRegisteredAt, 4,920,350) (128 of 128; `observed.registered_at` is the raw block) and an exact zero in
`alpha_protocol` and `tao_dereg_excess` is written `0`.

The contract is `schema/dtaostats.schema.json` (sha12 b8a7278743ee):
`tests/check_schema.py --p2` on the golden-2 JSON gives `block=9631888 subnets=128 keys=9344 mismatches=0`,
and the site's capture passes in schema-only mode (`tests/test_schema.py`). Both files are written to a temp
file and renamed into place: a reader never sees a partial file; a failed run keeps the last good files.

## Configuration

| setting | default | meaning |
|---|---|---|
| `NODE_URL` | none in the code | the JSON-RPC endpoint, http:// or https://; direct (`*_proxy` ignored), no redirects |
| `RUN_EVERY_BLOCKS` | `10` | a run every N finalized blocks; below 10 is refused |
| `OUT_DIR` | `/data` | where the two files go |
| `LOG_LEVEL` | `INFO` | Python logging level |
| `--once` | off | one run, exit 0 or 1 |
| `--selfcheck-netuid N` | the rotation | the subnet of the per-subnet self-checks |
| `PORT`, `P1_CONTEXT` | `8080`, Part 1's repo | `web`'s published port and build context (Running with the other parts) |

The live node is named in one place only, used when `NODE_URL` is not set: the `NODE_URL` line of
`docker-compose.yml` (`"${NODE_URL-<the public finney entrypoint>}"`). To read another node, set `NODE_URL` in
the shell or an `.env` file, or `NODE_URL=http://<your node>:9944 docker compose up`. The code has no default: a
missing, empty or non-http(s) `NODE_URL` exits 2 before any client is made: no test or run reaches a node by accident.

## Running with the other parts

`docker compose up` is the one stack: the writer (`backend`) fills the volume `data`; the page (`web`, Part 1's
image, no `DATA_URL`: it asks no other server) serves it read-only from `/srv/data`. Part 3 can replace the writer.

`web` builds the USER's fork of Part 1's repo by git URL at a full sha, PROVISIONAL (Part 1's HEAD today): Part 1
freezes first, and cm then sets its frozen sha on the `context:` line and re-runs the smoke on exactly that sha. To
build a sibling clone instead: `P1_CONTEXT=../dtaostats_frontend docker compose up --build`.

The stack smoke (profile `smoke`: an internal network with no way out, no port) runs a node stand-in with the
golden-2 answers, the writer once, the page, and a stdlib check that both served files come from the folder and equal
the golden pins (the JSON with its clock values, bounded to a real run's, set to the golden run's). It is offline
only with `P1_CONTEXT` set to a local copy of Part 1 and both base images present (else the build fetches Part 1 from
GitHub and pulls a missing base); it tests the `context:` sha as a `git archive` folder, not a working tree. The last
`smoke` is load-bearing: without it, `up` also starts `backend` (the live node) and `web` (port 8080).

    mkdir ../p1-<sha> && git -C ../dtaostats_frontend archive <sha> | tar -x -C ../p1-<sha>
    P1_CONTEXT=../p1-<sha> docker compose -p coldev-p2-smoke --profile smoke up --build --exit-code-from smoke smoke
    docker compose -p coldev-p2-smoke --profile smoke down -v

Deploy: both restart unless stopped, on read-only root filesystems. The writer: a healthcheck on its file's age
(5 runs), 2 CPUs, 1 GB, a non-root user; the page: Part 1's hardening (`/tmp` in memory, no capabilities, `/healthz`).

## Logs

A real run against the recorded golden-2 answers on loopback (no network; from the repo root, with an `out` dir):

    python -m tests.golden_node 8765 &
    NODE_URL=http://127.0.0.1:8765 OUT_DIR=out python -m dtaostats --once --selfcheck-netuid 72

    2026-12-02T07:36:15Z INFO stage=head s=0.007
    2026-12-02T07:36:31Z INFO stage=read s=16.006
    2026-12-02T07:36:31Z INFO stage=decode s=0.015
    2026-12-02T07:36:31Z INFO stage=selfcheck s=0.000
    2026-12-02T07:36:31Z INFO stage=terms s=0.007
    2026-12-02T07:36:31Z INFO stage=write s=0.051
    2026-12-02T07:36:31Z INFO block=9631888 spec=497 posts=3 reqs=14 kb=1062 s=16.0 sim_s=0.0 step=1 subnets=128 selfcheck=ok out=out/dtaostats.json

Its `dtaostats.csv` is the golden pin byte for byte; its JSON differs only in `time` and the run's seconds. `read` is
mostly pacing (2 s a request); `terms` runs the chain functions for H+1's hook terms. WARN lines: a retried POST, a
skipped run (head not moved), a spec change, a self-check mismatch, undefined ratios (Data). DEBUG adds none of its own.

## Tests

The suite, with the network cut (`.deps` once, the one step that needs the network):

    IMAGE=python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b
    docker run --rm -v "$PWD":/w -w /w $IMAGE pip install --require-hashes -r requirements-dev.txt --target .deps
    docker run --rm --network none -v "$PWD":/w:ro -w /w -e PYTHONPATH=/w/.deps -e PYTHONDONTWRITEBYTECODE=1 \
      $IMAGE python -m pytest -q -p no:cacheprovider

Without Docker: `pip install --require-hashes -r requirements-dev.txt`, then `python -m pytest`. Either way
`tests/conftest.py` refuses any connection to a host other than 127.0.0.1, ::1 or localhost for the whole
session (R-NET), and `tests/test_network.py` holds the repo to one node address (`docker-compose.yml`).

`290 passed, 133 subtests passed`, offline. They prove: the SCALE reader and RPC client; the golden-2 run
writes files with fixed sha256 (JSON c9288f12201f..., CSV 3479f7b97452...); function 1 equals the chain's
DynamicInfo; section D parity on the site capture; the gate-bar refresh on the real pair 3; the self-checks;
gpt-1's chain functions, including the golden-1 coinbase replay; the stack's compose file and the smoke check.
The smoke's rule: the served JSON must re-serialize to itself and equal the golden pin once its 3 clock values (`time`, `meta.http_seconds`, `meta.wall_seconds`) are set to the golden run's, and those 3 must be finite floats inside the bounds `WRITE_TIME < time <= the smoke's clock` (`WRITE_TIME` in `tests/fakes.py`), `16 <= wall_seconds <= 600` and `0 <= http_seconds <= wall_seconds`; the served CSV must be byte-equal to its pin.

## Dependencies

At run time 0 direct and 0 transitive. Tests: `requirements-dev.txt` pins pytest 9.2.0 (MIT; the test runner)
and its 4 transitive dependencies (iniconfig 2.3.1, packaging 26.4, pluggy 1.7.0, pygments 2.21.0), each with
`==` and `--hash`. The image is the Docker Official Image `python:3.12-slim`, pinned by digest.

## Layout

    dtaostats/__main__.py     python -m dtaostats
    dtaostats/main.py         settings, the run and its stages, the loop
    dtaostats/rpc.py          the one paced JSON-RPC client
    dtaostats/reads.py        what a run reads at one hash, and its decode into a Snapshot
    dtaostats/decode.py       the strict SCALE reader and storage-key hashing
    dtaostats/selfcheck.py    the per-run comparisons with the chain's runtime calls
    dtaostats/fields.py       function 1 (the direct fields) and function 14 (the site's derived fields)
    dtaostats/writer.py       the A2 emission terms, the rows, both files, the atomic write
    dtaostats/chain/          gpt-1's ports of the v497 coinbase (emission, gate, buys, eTAO, swap, epoch, step)
    tests/                    pytest; conftest.py (the network guard), fakes.py (recorded node), golden_node.py
    tests/fixtures/           recorded chain answers and site captures; its README lists each file
    schema/                   SCHEMA r1d, the shared contract; tests/check_schema.py is the team's checker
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
