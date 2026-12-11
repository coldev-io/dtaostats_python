# dtaostats python backend

Computes the [dtaostats.io](https://dtaostats.io) per-subnet statistics
straight from a subtensor node and writes `dtaostats.json` and
`dtaostats.csv` for every block: pool state, liquidation and dereg numbers,
yields, and a "nobody trades" forecast of the coinbase (1 day, 1 week and
4 weeks by default). It follows the current chain logic, subtensor spec 498
(finney since block 9638796). For everything it reads, spec 497 is the same,
so older blocks work too.
How each number is computed: [DESIGN.md](DESIGN.md). Every key, with its
unit: [SCHEMA.md](SCHEMA.md).

| chain feature (v498) | where it enters |
| --- | --- |
| chain buys: TAO that alpha injection cannot match buys protocol alpha (`get_subnet_terms`) | `chain.py::subnet_terms`; `chain_buy_tao`, `alpha_protocol`, drops, yields |
| eTAO: per-subnet `[burn, recycle, owner, validator, miner]` weights, root share off the top (`SubnetEmissionWeights`) | `model.py`, `chain.py::root_emission_share`; `*_share`, `root_share`, yields |
| gamma tokens: up to 10 % of alpha emission sold to buy and burn a target's alpha (`SubnetGammaEmission`) | `simulate.py::_gamma`; `gamma_share`, drops |
| emission gate: Hill function of price share against a bar (`EmissionGateBar`) | `chain.py::apply_emission_gate`; `tao_emission` |

## Running it

```sh
docker compose up -d
```

That is all it needs: `./out/dtaostats.json` and `dtaostats.csv` appear a few
seconds later. By default the container runs as root, so `./out` is writable
whoever owns the clone, and the files belong to root. To run it unprivileged,
with the files owned by you:

```sh
DTAOSTATS_UID=$(id -u) DTAOSTATS_GID=$(id -g) docker compose up -d
```

* **Node.** The default is the archive node on the same host, port 9944
  (`ws://127.0.0.1:9944`; the backend uses the host network). It is the only
  connection the backend makes. Another node: `DTAOSTATS_URL=ws://…`.
* **Build needs:** Docker Hub for `python:3.12-slim` (`registry-1.docker.io`,
  `auth.docker.io` and its blob CDN `production.cloudfront.docker.com`), and
  `pypi.org` and `files.pythonhosted.org` for the websockets and numpy
  wheels. These are the DNS names a `--no-cache --pull` build looked up.
  `--profile web` also pulls `nginx:stable-alpine` from Docker Hub.
* **Runtime needs only your node:** no other host, no DNS lookup for
  `127.0.0.1`, no telemetry. The healthcheck reads a local file.
  `scripts/lockdown_check.sh NODE_URL` shows this. It runs the image behind
  a firewall that lets out only the node's IP:port, records every packet,
  and lists the connection attempts.
* **Bridge network instead of host network:** in `docker-compose.yml`,
  delete `network_mode: host`, uncomment `extra_hosts`, and set
  `DTAOSTATS_URL=ws://host.docker.internal:9944`. The node must listen on
  `0.0.0.0`, and the firewall must let the docker bridge reach port 9944.

The first files are written about 6-9 s after start (one full read of
~20 MB, then the forecast). After that `./out/dtaostats.{json,csv}` are rewritten
for every finalized block in about 2 s, so each block is done well before the
next one arrives 12 s later:

```
block 9650412 done in 2.16s: 3 RPC calls, 1.84 MB (read 0.82s, compute 1.28s, forecast of block 9650412)
```

`compute` is the block metrics plus the full forecast: 3 scenarios, 28 days,
128 subnets. Every file holds one block's numbers, and the forecast comes
from that same block (`meta.forecast_block` = `block`). There is no early
estimate that is refined later. If the node falls behind, or the machine is
slower than one block per cycle, blocks are processed in order. More than 50
blocks behind, the backend skips to the head. `DTAOSTATS_EVERY=N` processes
every Nth block.

With `DTAOSTATS_UID`/`DTAOSTATS_GID` set, `./out` must be writable for that
user (after a run as root: `sudo chown -R $(id -u):$(id -g) out`). If it is
not, the backend says so once and waits until it is. The image on its own
(`docker run`, without compose) runs as its unprivileged user `dtaostats`,
uid 1000. The container counts as unhealthy when `dtaostats.json` is more than
2 minutes old. `--profile web` also serves `./out` with CORS on
http://localhost:8082. The frontend can read `./out` directly.

| variable (`.env` works too) | default | meaning |
| --- | --- | --- |
| `DTAOSTATS_URL` | `ws://127.0.0.1:9944` | subtensor websocket endpoint, the only host contacted |
| `DTAOSTATS_EVERY` | `1` | blocks between outputs |
| `DTAOSTATS_HORIZONS` | `1d,7d,28d` | forecast horizons (units b, m, h, d, w) |
| `DTAOSTATS_STEP`, `DTAOSTATS_MAX_STEP` | `10`, `360` | simulation step: 10 blocks to the first horizon, then as many steps per horizon (DESIGN.md "Step size") |
| `DTAOSTATS_FORECAST_EVERY` | `1` | `N` > 1: simulate every Nth block only and reuse the forecast in between (`meta.forecast_block`) |
| `DTAOSTATS_PER_BLOCK_DIR` | off | e.g. `/out/blocks`: also keep `<block>.json` per block |
| `DTAOSTATS_PER_BLOCK_KEEP` | `7200` | per-block files kept (one day) |
| `DTAOSTATS_OUT`, `DTAOSTATS_PORT` | `./out`, `8082` | host output directory, web port |
| `DTAOSTATS_UID`, `DTAOSTATS_GID` | `0` (root) | user the container runs as; set both to your `id -u` / `id -g` to run unprivileged and own the files |
| `DTAOSTATS_JSON_EXTRAS` | `0` | `1`: every per-subnet key in the JSON |

## Run without Docker

Python 3.10 or newer (3.12+ gets numpy 2.5, older ones numpy 2.2.6):

```sh
python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
python3 -m dtaostats                                          # latest finalized block, ws://127.0.0.1:9944
python3 -m dtaostats --url ws://node:9944 --block 9631100     # a past block (archive node)
python3 -m dtaostats --loop --out-dir out --per-block-dir out/blocks   # every block
python3 -m dtaostats --save-snapshot s.json.gz; python3 -m dtaostats --from-snapshot s.json.gz
```

`-h` lists all options. Each later block makes three RPC calls, one of them a
bulk read (DESIGN.md "Node usage"). Logs show the node URL as
scheme://host:port only, and `meta.settings` lists the run's settings.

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
columns are missing), then every other key, and last `block`. Percentage
columns keep their `%` suffix (`yield_per_day%` = `yield_per_day`).

**Complete and consistent.** A document is written only when every subnet
has every key and every forecast value is a finite number
(`output.check_complete`). Otherwise the previous files stay and the error is
logged. All keys come from one block. Both files are written in full, then
renamed into place, the CSV first. So the files are never partial, and the
CSV next to a block's JSON is from that block (its `block` column). The only
keys that can be `null` are listed in SCHEMA.md, for example `dereg_rank` of
an immune subnet.

**Scenarios.** The headline drop and yield columns include root selling:
every root dividend that reaches a basket is claimed and sold
(`--root-sell 1`). The columns ending in `_no_root_sell` are the same
forecast with nobody selling. Miners selling is a separate scenario:
`est_yield_per_4week` and `yield_4wpct`.

## Differences from today's dtaostats

Same block (9630140), subnet 1. Columns not listed agree to ≤ 1e-6
relative (price, tao_in, alpha_in, liq_price, tao_dereg_excess, the takeover
block…; [docs/dtaostats-io-comparison.md](docs/dtaostats-io-comparison.md)).

| column | dtaostats.io | ours | why |
| --- | --- | --- | --- |
| `yield_per_day%` | 0.1693 | 0.1588 | ours is what nominators receive. The validator take (~9 %) is withheld, and dividends are shared over the stake that earned them. It matches the dividends the chain paid at the last epoch to 0.3 % (median of 128 subnets), and the native runtime's forecast to 1.000. `--yield-base all-staked` gives the old definition: 0.1693 |
| `yield_per_4week%` | 4.7413 | 4.4467 | the same, compounded (`all-staked`: 4.7489) |
| `price_drop_four_weeks%` | −1.3607 | 0.5109 | the old simulation has no emission gate, chain buys, miner-burn scaling or baskets |
| `net_yield_per_4week%` | 6.1665 | 3.9131 | from the two above |
| `est_yield_per_4week%` = `yield_4wpct` | 3.6382 | 1.8859 | also miners selling all their incentive |
| `alpha_out` | 2,581,752.8 | 2,564,279.8 | the old value adds 17,473 α on netuids 1-64; ours is `SubnetAlphaOut` as stored |
| `alpha_burned` | 1,055,461.0 | 1,037,852.2 | follows from `alpha_out` and pending alpha |
| `alpha_held` | 1,526,291.8 | 1,526,427.6 | includes alpha emitted but not yet staked (`--alpha-held staked-only` = old) |
| `root_prop` | 0.13434 | 0.13465 | ours is the chain's `RootProp`; the old one is derived from its `alpha_out` |

**Exactness.** From the state at block B, `chain.next_block_emission`
predicts what the chain records at block B+1, per subnet. Over 26 block
pairs run by spec 498 (7 gate-bar refreshes, 17 with epochs), the worst
errors are:
* TAO injected (`SubnetTaoInEmission`): 1.0 rao;
* chain buy (`SubnetExcessTao`): 1.0 rao;
* alpha injected (`SubnetAlphaInEmission`): 3.45 rao, on sn49. Alpha
  injected is TAO / price, and sn49 has the lowest price (0.0022).

The four spec-497 pairs give 1.0, 0.99 and 2.8 rao. The recomputed
`EmissionGateBar` equals the stored one to 2e-16 relative.
`scripts/replay_check.py` repeats the check against any archive node, and
nine of the pairs are fixtures in `tests/test_replay.py`.

## Runtime upgrade 497 → 498

Finney set the spec-498 code in block 9638795; 9638796 is the first block
it ran. `git diff v497 v498` adds gamma balances and transfers (a new
`GammaBalances` map and three calls), changes the coldkey and hotkey swap
bookkeeping, and adds runtime APIs and EVM precompiles. The coinbase, epoch,
emission weights, staking, registration, the swap pallet and alpha-assets
are unchanged. The 70 storage items we read have the same hashers, defaults
and types in both specs (`scripts/storage_schema.py --compare`). So the
model did not change: the tested spec is now 498, spec-497 blocks still
decode, and the "differs from the tested 497" warning is gone.

Replaying 498 blocks found one older gap, in the replay check, not in the
JSON. The check used the stored `RootProp`, which the coinbase recomputes,
so blocks where root stake moved were off by up to 9,867 rao. That is now
fixed. The details are in [DESIGN.md](DESIGN.md#runtime-upgrade-497--498).
The bump took about 40 minutes, most of it verification.

## Changing the chain logic

Each chain rule is one function in `chain.py` or one numbered step in
`simulate.run`, and its docstring names the subtensor function it mirrors.
DESIGN.md "Changing the chain logic" maps each rule to its function and to
the check that proves a change. In short: edit the function, run
`scripts/replay_check.py` on blocks that the new runtime executed (it
predicts the next block's coinbase to ≤ 3.5 rao per subnet), add the pairs
as fixtures, and run the tests. The 497 → 498 bump above took about
40 minutes this way.

## Choices

Where the chain does not settle a number, there is a default and an option.
The values used are recorded in `meta.choices`; background is in
[DESIGN.md](DESIGN.md#choices).

| option (env `DTAOSTATS_…`) | default | alternative |
| --- | --- | --- |
| `--root-sell F` | `1`: every root dividend reaching a basket is claimed and sold | any fraction |
| `--miner-sell` | `all`: miners sell all the incentive an epoch pays them (original) | `own-hotkey`: only what lands on their own hotkey |
| `--basket-check` | `chain`: a root dividend reaches a basket only when `basket_flush.rs`'s price checks admit it | `off`: every queue is flushed on its visit |
| `--alpha-held` | `with-pending`: also count emitted, not yet staked alpha | `staked-only` (original) |
| `--alpha-burned` | `conservation`: alpha_out − held | `counter`: `AlphaBurned` |
| `--yield-base` | `dividend-stake`: earners' stake, net of take | `all-staked` (original) |
| `--takeover-tao T` | `3000` | budget TH of the takeover columns |

## Tests

```sh
python3 -m unittest discover -s tests -t .      # or: docker compose run --rm test
```

The tests run offline. They cover SCALE decoding and hashing, the coinbase,
balancer and basket math, the storage layout against the spec-497 and
spec-498 metadata, the next-block coinbase on nine archive block pairs, RPC
reconnects, the cache, horizons and the per-block loop. They also check the
run contract: the default node, no other host in the code or compose file,
complete documents from one block, and a cycle time bound. An end-to-end test
runs on a snapshot of block 9630140 and compares the result with a golden
file and with dtaostats.io's output for that block.
`scripts/backtest.py` compares the simulation with what the chain did
between two snapshots.

## License

See [LICENSE](LICENSE).
