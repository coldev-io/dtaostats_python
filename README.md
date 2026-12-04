# dtaostats backend

Reads the state of every subnet from a subtensor node, projects the chain
four weeks ahead with the runtime's own emission logic, and writes
`dtaostats.json` for the [dtaostats frontend](https://github.com/coldev-io/dtaostats_frontend)
(plus, optionally, the legacy `dtaostats.json` / `dtaostats.csv` of the
current site).

- **Current runtime**: balancer pools, chain buys, the emission gate,
  per-subnet emission weights, gamma conversions, basket-held root dividends
  and both dissolution rules ([docs/model.md](docs/model.md)).
- **Checked against the chain**: `--verify` predicts the next block from the
  current one and compares with what the runtime actually did; TAO injection,
  chain buys and alpha emission match to within 1 rao, moving prices to
  within 1 ulp, for all subnets.
- **Light on the node**: one snapshot is about 12 RPC calls (0.6 MB), all
  storage read in a single batched request.
- **Fast**: about 3 s per update (0.5 s fetch, about 2.5 s for two 4-week
  scenarios: 20-block steps over the first day, 100-block steps after it),
  so it keeps up with the chain: one complete JSON (and CSV) per block.
- **Small**: standard library + numpy.

## Quick start

```sh
docker compose up -d --build
docker compose logs -f
```

It reads from a subtensor node on this host at port 9944 (reached from the
container as `host.docker.internal:9944`); set `DTAOSTATS_NODE` for another
one, for example `DTAOSTATS_NODE=wss://entrypoint-finney.opentensor.ai:443`.
The node is the only thing the container contacts at runtime.

Building the image downloads from these domains:

- Docker Hub, for the `python:3.12-slim` base image: `registry-1.docker.io`, `auth.docker.io`, `production.cloudflare.docker.com`
- PyPI, for numpy: `pypi.org`, `files.pythonhosted.org`

```
2026-12-02 01:25:34 INFO dtaostats 0.1.0, node https://entrypoint-finney.opentensor.ai:443
2026-12-02 01:25:42 INFO block 9630886: 131 subnets | fetch 0.4 s (11 RPC calls) | simulate 7.6 s (10080 steps x 2 scenarios) | wrote /data/dtaostats.json
```

`./data/dtaostats.json` is rewritten (atomically) on every new finalized
block (checked every 12 s). The tool runs as uid 1000 (`DTAOSTATS_UID`)
when it can write `./data`, otherwise as root, so `./data` needs no setup.

To serve it with the frontend, point the backend at the frontend's data
directory:

```sh
DTAOSTATS_DATA_DIR=../dtaostats_frontend/data docker compose up -d
```

Without Docker (Python 3.10+):

```sh
pip install -r requirements.txt          # or: pip install .  (adds a `dtaostats` command)
python -m dtaostats --node ws://127.0.0.1:9944 --out data          # one update
python -m dtaostats --node ws://127.0.0.1:9944 --out data --loop   # keep updating
```

## Options

| option | env | default | |
|---|---|---|---|
| `--node` | `DTAOSTATS_NODE` | `wss://entrypoint-finney.opentensor.ai:443` (compose: `ws://host.docker.internal:9944`) | RPC endpoint (`ws`, `wss`, `http`, `https`; a local node is best) |
| `--out` | `DTAOSTATS_OUT` | `data` | output directory |
| `--loop` | `DTAOSTATS_LOOP=1` | off | update on every new finalized block |
| `--interval` | `DTAOSTATS_INTERVAL` | `12` | seconds between checks for a new finalized block |
| `--step` | `DTAOSTATS_STEP` | `20` | blocks per simulation step over the first day (`1` = block by block) |
| `--step-long` | `DTAOSTATS_STEP_LONG` | `100` | blocks per simulation step after the first day |
| `--horizons` | `DTAOSTATS_HORIZONS` | `1,7,28` | projection horizons in days (1, 7 and 28 fill the page's columns; others appear as `yield.<n>d`, `price_drop.<n>d`) |
| `--root-sell-share` | `DTAOSTATS_ROOT_SELL_SHARE` | `1.0` | share of root dividends claimed and sold as they accrue (both scenarios) |
| `--legacy` | `DTAOSTATS_LEGACY=1` | off (on in compose) | also write `legacy/dtaostats.json` and `legacy/dtaostats.csv` |
| `--block` | | finalized head | snapshot at an older block (archive node) |
| `--verify N` | | | check N one-block predictions against the chain and exit |
| `-v` | | | debug logging |

## Output

`dtaostats.json` follows *schema 2*, the format the frontend reads
([format](https://github.com/coldev-io/dtaostats_frontend/blob/main/docs/schema.md)):
block, timestamp, simulation settings, network totals and one object per
subnet with every column of the page. The field definitions are in
[docs/model.md](docs/model.md#5-output-fields).

With `--legacy`, `legacy/dtaostats.json` has the 15 fields per subnet of the
current site's JSON and `legacy/dtaostats.csv` its columns up to
`est_yield_per_4week%` (the takeover-model columns `TH` … `gain140000` are not
produced).

## Accuracy

```sh
python -m dtaostats --verify 3
```

```
verify 9630886->9630887  TAO injected        131 subnets  max error      0 rao
verify 9630886->9630887  alpha injected      131 subnets  max error     18 rao  worst sn7
verify 9630886->9630887  chain buy TAO       131 subnets  max error      1 rao  worst sn83
verify 9630886->9630887  alpha emitted       131 subnets  max error      0 rao
verify 9630886->9630887  moving price        131 subnets  max error      1 ulp  worst sn1
verify 9630886->9630887  emission gate bar     1 subnets  max error      0 (relative)
```

What is and is not modelled, and how the projections differ from the
current site (no more automatic root selling, chain buys, gamma), is in
[docs/model.md](docs/model.md).

## Layout

```
dtaostats/rpc.py        JSON-RPC over HTTP(S), batching, retries, call counting
dtaostats/scale.py      storage keys (xxhash, blake2) and SCALE decoding
dtaostats/storage.py    the storage items read, and the batched fetch
dtaostats/chain.py      snapshot in whole τ / α, runtime constants
dtaostats/simulate.py   vectorised block loop and scenarios
dtaostats/metrics.py    per-subnet statistics
dtaostats/output.py     schema 2 and legacy writers (atomic)
dtaostats/verify.py     one-block check against the chain
dtaostats/__main__.py   command line, loop, logging
tests/                  unit tests and a recorded block for the offline check
docs/model.md           the model and its sources
```

## Tests

```sh
python -m unittest discover -s tests -t .
```

The tests need no network: the chain check replays a recorded block
(`tests/fixtures/verify_*.json.gz`; refresh with
`python -m tests.record_fixture <block>` after a runtime upgrade).

## Logging

One `INFO` line per update (block, subnet count, fetch time and RPC calls,
simulation time, files written); `WARNING` on RPC retries; `ERROR` when an
update fails (the loop keeps running and retries at the next interval).
`-v` adds debug output (snapshot details, skipped updates).
