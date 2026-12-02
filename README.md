# dtaostats python backend

Computes the [dtaostats.io](https://dtaostats.io) per-subnet statistics
straight from a subtensor node and writes `dtaostats.json` and
`dtaostats.csv` for every block: pool state, liquidation and dereg numbers,
yields, and a "nobody trades" forecast of the coinbase (1 day, 1 week and
4 weeks by default). It follows the current chain logic, subtensor spec 497.
How each number is computed: [DESIGN.md](DESIGN.md). Every key, with its
unit: [SCHEMA.md](SCHEMA.md).

| chain feature (v497) | where it enters |
| --- | --- |
| chain buys: TAO that alpha injection cannot match buys protocol alpha (`get_subnet_terms`) | `chain.py::subnet_terms`; `chain_buy_tao`, `alpha_protocol`, drops, yields |
| eTAO: per-subnet `[burn, recycle, owner, validator, miner]` weights, root share off the top (`SubnetEmissionWeights`) | `model.py`, `chain.py::root_emission_share`; `*_share`, `root_share`, yields |
| gamma tokens: up to 10 % of alpha emission sold to buy and burn a target's alpha (`SubnetGammaEmission`) | `simulate.py::_gamma`; `gamma_share`, drops |
| emission gate: Hill function of price share against a bar (`EmissionGateBar`) | `chain.py::apply_emission_gate`; `tao_emission` |

## Node

Set `DTAOSTATS_URL` (or `--url`) to your own node, e.g. a local archive
node at `ws://127.0.0.1:9944`. The fallback is the public entrypoint, which
`--loop` warns about.

## Run with Docker

```sh
DTAOSTATS_UID=$(id -u) DTAOSTATS_GID=$(id -g) DTAOSTATS_URL=ws://host.docker.internal:9944 \
  docker compose up -d
```

This builds a small image on `python:3.12-slim`. It rewrites
`./out/dtaostats.{json,csv}` atomically on every finalized block. The
UID/GID make the container run as you, so `./out` is writable even in a
clone owned by root. If it is not, the backend says so once and waits.

`host.docker.internal` is the docker host, so start the node with
`--rpc-external`. Alternatively, use `network_mode: host` and
`ws://127.0.0.1:9944` (see `docker-compose.yml`). `--profile web` also
serves `./out` with CORS on http://localhost:8082. The frontend can read
`./out` directly.

| variable (`.env` works too) | default | meaning |
| --- | --- | --- |
| `DTAOSTATS_URL` | public entrypoint | subtensor websocket endpoint |
| `DTAOSTATS_EVERY` | `1` | blocks between outputs |
| `DTAOSTATS_HORIZONS` | `1d,7d,28d` | forecast horizons (units b, m, h, d, w) |
| `DTAOSTATS_FORECAST_EVERY` | `1` | start a new forecast when the last is this many blocks old |
| `DTAOSTATS_PER_BLOCK_DIR` | off | e.g. `/out/blocks`: also keep `<block>.json` per block |
| `DTAOSTATS_PER_BLOCK_KEEP` | `7200` | per-block files kept (one day) |
| `DTAOSTATS_OUT`, `DTAOSTATS_PORT` | `./out`, `8082` | host output directory, web port |
| `DTAOSTATS_UID`, `DTAOSTATS_GID` | `1000` | user the container runs as |
| `DTAOSTATS_JSON_EXTRAS` | `0` | `1`: every per-subnet key in the JSON |

## Run without Docker

Python 3.10 or newer (3.12+ gets numpy 2.5, older ones numpy 2.2.6):

```sh
python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
python3 -m dtaostats --url ws://127.0.0.1:9944                # latest finalized block
python3 -m dtaostats --block 9631100                          # a past block
python3 -m dtaostats --loop --out-dir out --per-block-dir out/blocks   # every block
python3 -m dtaostats --save-snapshot s.json.gz; python3 -m dtaostats --from-snapshot s.json.gz
```

`-h` lists all options. A typical per-block log line, measured over the
public archive endpoint: `block 9632663 done in 2.14s: 21 RPC calls,
2.75 MB (read 1.90s, compute 0.01s, forecast of block 9632662)`. The 28-day
simulation takes ~7 s, so `--loop` runs it in a worker process, and each
block carries the latest finished forecast (`meta.forecast_block`).

## Output

`dtaostats.json` keeps the keys of the original file and adds its own
(36 per subnet by default, ~140 KB):

```json
{"time": 1796165748.0, "block": 9630140, "chain_buy_per_block": 0.323, "...": "...",
 "sn1": {"price": 0.0053, "tao_in": 20717.6, "alpha_held": 1526427.6, "liq_price": 0.01357,
         "yield_per_day": 0.159, "price_drop_one_day": 0.0163, "dereg_rank": 71, "...": "..."},
 "meta": {"block_hash": "0x86cc...", "spec_version": 497, "forecast_block": 9630140, "...": "..."}}
```

The CSV has the original columns in their order (only `F` and the `gain`
columns are missing), then every other key. Percentage columns keep their
`%` suffix (`yield_per_day%` = `yield_per_day`).

## Choices

Where the chain does not settle a number, there is a default and an option.
The values used are recorded in `meta.choices`; background is in
[DESIGN.md](DESIGN.md#choices).

| option (env `DTAOSTATS_…`) | default | alternative |
| --- | --- | --- |
| `--root-sell F` | `1`: every root dividend reaching a basket is claimed and sold | any fraction |
| `--miner-sell` | `own-hotkey`: miners sell what lands on their hotkey | `all` (original) |
| `--alpha-held` | `with-pending`: also count emitted, not yet staked alpha | `staked-only` (original) |
| `--alpha-burned` | `conservation`: alpha_out − held | `counter`: `AlphaBurned` |
| `--yield-base` | `dividend-stake`: earners' stake, net of take | `held` (original) |
| `--takeover-tao T` | `3000` | budget TH of the takeover columns |

## Tests

```sh
python3 -m unittest discover -s tests -t .      # or: docker compose run --rm test
```

The tests run offline. They cover SCALE decoding and hashing, the coinbase,
balancer and basket math, the storage layout against the spec-497
metadata, RPC reconnects, the cache, horizons and the per-block loop. An
end-to-end test runs on a snapshot of block 9630140 and compares the result
with a golden file and with dtaostats.io's output for that block.
`scripts/backtest.py` compares the simulation with what the chain did
between two snapshots.

## License

See [LICENSE](LICENSE).
