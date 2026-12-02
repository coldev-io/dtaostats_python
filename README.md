# dtaostats python backend

Computes the [dtaostats.io](https://dtaostats.io) per-subnet statistics
straight from a subtensor node and writes `dtaostats.json` and
`dtaostats.csv`: pool state, liquidation and dereg numbers, yields, and a
28-day "nobody trades" simulation of the coinbase (chain buys, emission gate,
root and miner selling), all following the current chain logic (subtensor
spec 497). One refresh reads one block in ~60 RPC calls (~4 s) and computes
in ~4 s.

How each number is computed, which subtensor code it follows, and how it
compares with the old dtaostats.io output: [DESIGN.md](DESIGN.md). Every
output key with its unit and source: [SCHEMA.md](SCHEMA.md).

### The four chain features

| feature | what it is in subtensor v497 | where it enters |
| --- | --- | --- |
| chain buys | when a subnet's TAO emission is worth more than the alpha it may inject (capped at root_prop · alpha emission), the chain buys alpha with the excess TAO and keeps it as protocol alpha (`run_coinbase.rs::get_subnet_terms`, `SubnetExcessTao`, `SubnetProtocolAlpha`) | `chain.py::subnet_terms`, `simulate.py` step 2; `chain_buy_tao`, `alpha_protocol`, `chain_buy_per_block`, all drops and yields |
| eTAO | the per-subnet emission weight vector `[burn, recycle, owner, validator, miner]` (`SubnetEmissionWeights`, runtime v480/v481, `subnets/emission_weights.rs`), with root paid its baseline share off the top of the validator slot, min(V, V0 · root_prop) | `model.py` (`split`), `chain.py::root_emission_share`, `simulate.py` step 3; `*_share`, `root_share`, `burnpct`, yields |
| gamma tokens | up to 10 % of a subnet's alpha emission per whitelisted target, sold on the source pool to buy and burn the target's alpha (`SubnetGammaEmission`, `gamma.rs::mint_gamma_emission_share`) | `simulate.py::_gamma`; `gamma_share`, `gamma_targets`, drops of sources and targets |
| emission gate | a Hill function of each subnet's price share against a bar refreshed every 360 blocks (`EmissionGateBar`, rank 32, exponent 3); gated-out TAO goes to the other subnets (`subnet_emissions.rs`) | `chain.py::apply_emission_gate`, `simulate.py` step 1; `tao_emission`, `meta.emission_gate_bar` |

## Run with Docker

```sh
docker compose up -d
```

This builds a small image on the official `python:3.12-slim` (the two
pinned packages of `requirements.txt`, an unprivileged user) and writes
`./out/dtaostats.json` and `./out/dtaostats.csv` every 5 blocks (one
minute), replacing them atomically. The container runs as
`DTAOSTATS_UID:DTAOSTATS_GID` (default 1000:1000), so the files belong to
that host user; if `./out` belongs to another user, set both to `id -u` /
`id -g`. To also serve the files over HTTP (nginx, CORS enabled) on
http://localhost:8082:

```sh
docker compose --profile web up -d
```

To run the full stack with the dtaostats frontend, point its data directory
at `./out`:

```sh
docker compose up -d
cd ../dtaostats_frontend && DTAOSTATS_DATA_DIR=../dtaostats_python/out docker compose up -d
```

Settings (environment or `.env`):

| variable | default | meaning |
| --- | --- | --- |
| `DTAOSTATS_URL` | `wss://entrypoint-finney.opentensor.ai:443` | subtensor websocket endpoint; use your own node if you have one |
| `DTAOSTATS_EVERY` | `5` | blocks between refreshes |
| `DTAOSTATS_STEP` | `20` | simulation step in blocks |
| `DTAOSTATS_OUT` | `./out` | host directory for the output |
| `DTAOSTATS_UID`, `DTAOSTATS_GID` | `1000` | user and group the container runs as (owner of the output files) |
| `DTAOSTATS_JSON_EXTRAS` | `0` | `1`: every per-subnet key in the JSON (see Output) |
| `DTAOSTATS_PORT` | `8082` | port of the optional web service |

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
block 9630693 done in 9.48s: 59 RPC calls, 9.10 MB (read 4.40s, compute 4.62s)
```

## Output

`dtaostats.json` keeps the layout and keys of the original file and adds
fields (37 per subnet by default, about 140 KB; `--json-extras` adds the
emission and takeover diagnostics, 70 per subnet):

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
`F` and the `gain` columns are missing) followed by every other key. A CSV
column has the JSON key's name; original percentage columns keep their `%`
suffix (`yield_per_day%` = `yield_per_day`, in percent). Every key, its unit
and source: [SCHEMA.md](SCHEMA.md).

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

Root selling follows the chain's pipeline (DESIGN.md, "Root dividends"): a
dividend accrues until the subnet's epoch, the validator's take is staked to
the validator, the rest waits in the basket queue, and the basket refuses it
while the subnet's price is more than 2 % off its fast EMA. `--root-sell`
is the share of what reaches the baskets that is claimed and sold.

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
