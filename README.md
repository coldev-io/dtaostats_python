# dtaostats python

Reads every subnet's state from a subtensor node at one block, forecasts it 1, 7 and
28 days ahead with the chain's current rules, and writes `dtaostats.json` and
`dtaostats.csv` for the dtaostats frontend.

- **Standard library only.** No `pip install`: JSON-RPC over HTTP, xxHash and SCALE
  decoding are a few hundred lines in [`dtaostats/scale.py`](dtaostats/scale.py) and
  [`dtaostats/rpc.py`](dtaostats/rpc.py). Python 3.9 or newer.
- **Light on the node.** One update is about 15 RPC calls, all pinned to one block hash:
  the subnet list, then every value in batched `state_queryStorageAt` calls.
- **Fast.** About 4.5 s of simulation for 1, 7 and 28 days in two scenarios at 20-block
  steps (`--step 1` simulates every block), so it can update every block.
- **Current chain rules** (subtensor spec 497), each mirrored from the runtime in
  [`dtaostats/model.py`](dtaostats/model.py) and [`dtaostats/simulate.py`](dtaostats/simulate.py):

| rule | runtime source |
|---|---|
| emission shares from EMA prices, scaled by `1 - MinerBurned`, through the Hill **emission gate** (bar recomputed every 360 blocks, rank or quantile mode) | `coinbase/subnet_emissions.rs` |
| injection capped at root proportion × α emission; the rest of the τ **buys α for the protocol (chain buys)** | `coinbase/run_coinbase.rs` (`get_subnet_terms`) |
| Balancer pools: weighted swaps, price-preserving liquidity injection with weight bounds | `pallets/swap/src/pallet/balancer.rs` |
| per-subnet **eTAO** split (burn, recycle, owner, validator, miner) with root paid `min(V, r)` off the validator slot | `subnets/emission_weights.rs` |
| **gamma** shares sold on the source pool and bought and burned on the target at each epoch | `subnets/gamma.rs` |
| root dividends go to baskets (no automatic selling); recycled when total EMA price ≤ 1 | `coinbase/run_coinbase.rs`, `staking/basket_flush.rs` |
| moving price (EMA) with its warm-up, α and τ halvings, dissolution rule by registration block, pruning order | `staking/stake_utils.rs`, `coinbase/block_emission.rs`, `staking/remove_stake.rs`, `coinbase/root.rs` |

Two scenarios: `hold` (nobody trades; gives the price drops and yields) and `sell`
(at every epoch miners sell what they earned and root dividends are claimed and sold;
gives `4w est`).

## Run

```sh
docker compose up -d                       # updates ./data every finalized block
DTAOSTATS_NODE=ws://10.0.0.5:9944 docker compose up -d
```

Without Docker:

```sh
python3 -m dtaostats --node ws://127.0.0.1:9944 --out data            # one report
python3 -m dtaostats --node ws://127.0.0.1:9944 --out data --loop     # every finalized block
python3 -m dtaostats --node wss://archive.chain.opentensor.ai:443 --block 9631118   # a past block
```

| option | env | default | |
|---|---|---|---|
| `--node` | `DTAOSTATS_NODE` | public entrypoint | node RPC endpoint; a node of your own is best |
| `--out` | `DTAOSTATS_OUT` | `data` | output directory (files are replaced atomically) |
| `--block` | | finalized head | report on a past block (archive node) |
| `--horizons` | `DTAOSTATS_HORIZONS` | `1,7,28` | forecast horizons in days |
| `--step` | `DTAOSTATS_STEP` | `20` | blocks per simulation step |
| `--loop` | `DTAOSTATS_LOOP=1` | off | update on every new finalized block |
| `--interval` | `DTAOSTATS_INTERVAL` | `12` | seconds between head checks |

Logging: one line per update with the block, subnet count, fetch time and RPC calls,
and simulation time; warnings on retries (rate limits, timeouts). Node URLs are logged
as scheme, host and port only.

## Output

The same document as [dtaostats_native](https://github.com/coldev-io/dtaostats_native)
(the runtime-backed Part 3), so the frontend shows either. `dtaostats.json` keeps the
shape of today's file (`time`, `block`, `snNN` with the same 15 keys) and adds named
fields: `moving_price`, `name`, `alpha_staked` / `alpha_protocol` / `alpha_pending`,
`yield_day` … `yield_year`, `drop_day` / `drop_week` / `drop_4w` / `drop_4w_sell`,
`net_yield_4w`, `est_yield_4w`, `emission_split`, `tao_emission`, `chain_buy_tao`,
`dereg_rank`, `dereg_unfavorable`, `immunity_left_blocks`, and a `summary` with network
totals. `dtaostats.csv` has today's columns in their order, then the new ones.

## Tests

```sh
python3 -m unittest discover -s tests -t .
```

Offline unit tests cover hashing and SCALE decoding against substrate's values, the
pool and emission rules against closed forms, and the report format.
