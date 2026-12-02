# dtaostats python backend

Computes the [dtaostats.io](https://dtaostats.io) per-subnet statistics
straight from a subtensor node and writes `dtaostats.json` and
`dtaostats.csv`: pool state, liquidation and dereg numbers, yields, and a
28-day "nobody trades" simulation of the coinbase (chain buys, emission gate,
root and miner selling), all following the current chain logic (subtensor
spec 497). One refresh reads one block in ~50 RPC calls (~3 s) and computes
in ~4 s.

How each number is computed, which subtensor code it follows, and how it
compares with the old dtaostats.io output: [DESIGN.md](DESIGN.md).

## Run with Docker

```sh
docker compose up -d
```

This uses the official `python:3.12-slim` image (nothing is built) and
writes `./out/dtaostats.json` and `./out/dtaostats.csv` every 5 blocks
(one minute), replacing them atomically. To also serve them over HTTP
(nginx, CORS enabled) on http://localhost:8081:

```sh
docker compose --profile web up -d
```

To feed the dtaostats frontend, point its data directory at `./out` (in the
frontend repo: `DTAOSTATS_DATA_DIR=/path/to/this/repo/out docker compose up -d`).

Settings (environment or `.env`):

| variable | default | meaning |
| --- | --- | --- |
| `DTAOSTATS_URL` | `wss://entrypoint-finney.opentensor.ai:443` | subtensor websocket endpoint; use your own node if you have one |
| `DTAOSTATS_EVERY` | `5` | blocks between refreshes |
| `DTAOSTATS_STEP` | `20` | simulation step in blocks |
| `DTAOSTATS_OUT` | `./out` | host directory for the output |
| `DTAOSTATS_PORT` | `8081` | port of the optional web service |

The backend's health check fails when `dtaostats.json` is older than 5 minutes.

## Run without Docker

Python 3.10 or newer:

```sh
pip install -r requirements.txt
python -m dtaostats                      # latest finalized block, write ./dtaostats.{json,csv}
python -m dtaostats --block 9630140      # a past block (falls back to the archive node)
python -m dtaostats --loop --every 5     # daemon
python -m dtaostats --out-dir out --save-snapshot snap.json.gz   # keep the raw storage read
python -m dtaostats --from-snapshot snap.json.gz                 # recompute offline
```

`python -m dtaostats -h` lists all options; `-v` logs per-phase timings and
the RPC calls per method, `-q` only warnings. Every run logs a line like

```
block 9630415 done in 7.38s: 50 RPC calls, 7.32 MB (read 3.15s, compute 3.90s)
```

## Output

`dtaostats.json` keeps the layout and keys of the original file and adds
fields:

```json
{
  "time": 1796165748.0, "block": 9630140,
  "emission_per_block": 0.5, "chain_buy_per_block": 0.323, "root_selling_per_block": 0.117,
  "burned_per_block": 0.073, "alpha_burned_total": 84836835.5, "dereg_next": 40, "...": "...",
  "sn1": {"price": 0.0053, "trading_price": 0.0053, "low_price": 0.00276, "tao_in": 20717.6,
          "alpha_in": 3910965.5, "alpha_out": 2564279.8, "alpha_held": 1526427.6,
          "alpha_burned": 1037852.2, "alpha_ratio": 2.56, "tao_locked": 14948.9,
          "tao_dereg_excess": 3985.1, "liq_price": 0.01357, "root_prop": 0.135,
          "yield_4wpct": 1.88, "burnpct": 0.17,
          "moving_price": 0.0052, "dereg_rank": 71, "immune": false, "...": "..."},
  "meta": {"generator": "dtaostats-python 0.1.0", "block_hash": "0x86cc...", "spec_version": 497, "...": "..."}
}
```

* `time` is the block's timestamp, so the same block always gives the same file.
* Summary numbers are top-level scalars; run and chain details are in `meta`.
* Every per-subnet value is a number, boolean, string or null (null where a
  value is undefined, e.g. no dereg rank while immune).
* Subnets are listed once they have started emitting, as on dtaostats.io.

`dtaostats.csv` has the original columns in their order (`sn` …
`est_yield_per_4week%`, then the takeover block `TH` … `underwater`; only
`F` and the `gain` columns are missing) followed by the added ones. The full field list
with formulas is in [DESIGN.md](DESIGN.md#metrics).

## Choices

A few numbers depend on assumptions the chain does not settle. Each has a
default and an option (CLI flag or environment variable, also usable in
`.env` for Docker); the values used are recorded in `meta.choices`.
Background in [DESIGN.md](DESIGN.md#choices).

| option | env | default | alternative |
| --- | --- | --- | --- |
| `--root-sell FRACTION` | `DTAOSTATS_ROOT_SELL` | `1`: every root dividend is claimed and sold, as the original page assumed | any fraction; `0` = dividends stay in the validator baskets |
| `--alpha-held` | `DTAOSTATS_ALPHA_HELD` | `with-pending`: also count alpha emitted but not yet staked | `staked-only`: staked + protocol, identical to dtaostats.io |
| `--alpha-burned` | `DTAOSTATS_ALPHA_BURNED` | `conservation`: alpha_out - alpha_held | `counter`: the chain's `AlphaBurned` counter |
| `--yield-base` | `DTAOSTATS_YIELD_BASE` | `dividend-stake`: stake of the hotkeys that earned dividends, net of validator take | `held`: all alpha held, no take (dtaostats.io) |
| `--takeover-tao TAO` | `DTAOSTATS_TAKEOVER_TAO` | `3000` | budget TH of the takeover columns |

## Tests

```sh
python -m unittest discover -s tests -t .      # or: docker compose run --rm test
```

Offline: unit tests for hashing/SCALE and for the coinbase and balancer math,
a check of the storage layout against the spec-497 metadata, and an
end-to-end test on a saved storage snapshot of block 9630140. That test
checks that the state read reproduces what the chain computed in that block,
that the state-only metrics equal dtaostats.io's output for the same block,
and that the whole output matches a golden file
(`python -m tests.test_golden --regenerate` after an intended change).

`scripts/backtest.py` compares the simulation with what the chain actually
did between two snapshots.

## License

See [LICENSE](LICENSE).
