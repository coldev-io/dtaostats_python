# dtaostats backend

Reads a subtensor node and writes `dtaostats.json` and `dtaostats.csv` for every
new block: the state of each subnet plus a simulation of the chain for the next day,
week and four weeks, with no alpha trading. It runs the economics of the live
runtime (spec 498): chain buys, the per-subnet emission weight vector ("eTAO"),
gamma emission and the emission gate.

- **Accurate.** `python -m dtaostats verify` simulates one block from the state at block N
  and compares the result with what the runtime itself recorded at N+1. It matches to
  within 1 rao for TAO injection, excess TAO (chain buys) and alpha emission, and to
  within about 100 rao for alpha injection (fixed-point vs float), for every subnet.
- **Every block.** A block is processed within the 12 s block time: reading takes 3 s over
  the public internet and much less on a local node; simulating two 4-week projections
  takes 5 to 7 s.
- **Light on the node.** One block is 4,900 storage values in 2 or 3 HTTP requests
  (`state_queryStorageAt` with locally built keys, batched). Polling costs one call
  every 2 s.
- **Small.** Plain Python, standard library plus numpy. No substrate or bittensor
  libraries: storage keys (xxHash, blake2) and SCALE decoding are about 150 lines.

## Run

```sh
DTAOSTATS_NODE=http://localhost:9944 docker compose up -d   # writes ./data/dtaostats.json
```

The image is the stock `python:3.12-slim` plus numpy. By default the node is reached at
`http://host.docker.internal:9944`, the machine running Docker; set `DTAOSTATS_NODE`
for another node. HTTP and ws URLs both work, since Substrate serves HTTP JSON-RPC on
its websocket port.

To show the result, point the frontend (coldev-io/dtaostats_frontend) at the
same directory: `DATA_DIR=/path/to/dtaostats_python/data docker compose up -d` there.

Without Docker (Python ≥ 3.10):

```sh
pip install -r requirements.txt
python -m dtaostats run --node http://localhost:9944 --out data     # loop, one file per block
python -m dtaostats once --block 9645817 --out data                 # one block (archive node)
python -m dtaostats verify                                          # check the model against the chain
python -m unittest                                                  # tests, no node needed
```

| option / env var | default | |
|---|---|---|
| `--node` / `DTAOSTATS_NODE` | `http://localhost:9944` | subtensor RPC |
| `--out` / `DTAOSTATS_OUT` | `data` | output directory |
| `--history` / `DTAOSTATS_HISTORY` | `0` | also keep `blocks/<block>.json` for the last N blocks |
| `--horizons` / `DTAOSTATS_HORIZONS` | `day=7200,week=50400,4week=201600` | projection horizons |
| `--root-claim` / `DTAOSTATS_ROOT_CLAIM` | `1.0` | share of root dividends that is claimed and sold (see below) |
| `--best` | finalized | follow the best block instead of the finalized one |
| `--log-level` / `DTAOSTATS_LOG_LEVEL` | `INFO` | one line per block at INFO |

## Output

`dtaostats.json` keeps today's layout: `{"time", "block", "sn86": {...}, ...}` with
today's keys and meanings. Next to them it has:
- the new figures;
- the summary under the table: `emission`, `root_selling`, `alpha_burn` and
  `locked_increase`, all in τ/block over the first horizon;
- the chain constants the frontend uses;
- the `assumptions` the run used.

`dtaostats.csv` starts with today's columns in today's order, then the new ones.
Both files are replaced atomically, so a reader never sees a half-written file.

| field | meaning |
|---|---|
| `price` | spot price, `(w1/w2)·SubnetTAO/SubnetAlphaIn` (weighted pool) |
| `moving_price` | `SubnetMovingPrice`, which sets the emission share and the dereg order |
| `tao_in`, `alpha_in`, `alpha_out`, `alpha_protocol` | pool reserves, outstanding alpha, alpha bought by chain buys |
| `alpha_held` | alpha held: `TotalAlphaStaked + SubnetProtocolAlpha` |
| `alpha_burned` | `alpha_out − alpha_held`, as today |
| `tao_locked` | TAO left in the pool if every staker sold (protocol alpha does not sell) |
| `low_price` | price after that sale |
| `eq_price` | price after trading until pool price equals liquidation price |
| `liq_price` | `tao_in / alpha_held` |
| `tao_dereg_excess` | TAO stakers would get on deregistration beyond the spot value of their alpha |
| `root_prop` | `root_tao·TaoWeight / (root_tao·TaoWeight + alpha issuance)` |
| `yield_per_day%` … `yield_per_4week%` | growth of one staked alpha from validator dividends, in alpha |
| `yield_per_year%` | 4-week yield × 365/28, as today |
| `price_drop_one_day%` … `price_drop_four_weeks%` | simulated fall of the spot price; negative is a rise |
| `net_yield_per_4week%` | 4-week value of a stake in TAO: yield and price change together |
| `est_yield_per_4week%` | the same, if miners also sell all their incentive |
| `miner_burn` | `MinerBurned`: % of miner incentive withheld by the owner and burned |
| `emission_share`, `tao_emission`, `alpha_emission` | share of the block's TAO, TAO and alpha per block |
| `price_day`, `price_week`, `price_4week` | projected spot price |

## What is simulated

Every block, as `block_step` does it (references are to `pallets/subtensor/src`):

1. **Shares** (`coinbase/subnet_emissions.rs`).
   - Each subnet's moving price over the sum of all moving prices.
   - Reweighted by `1 − MinerBurned`.
   - The emission gate: a Hill function `1/(1+(θ/s)^h)` around the bar θ, which is
     recomputed every 360 blocks from the live `EmissionBarRank`, `EmissionBarQuantile`
     and `EmissionGateExponent`.
   - Only subnets that qualify, with emission enabled.
2. **Terms** (`get_subnet_terms`).
   - TAO per subnet, and the alpha emission that halves with the subnet's alpha issuance.
   - Alpha injection is capped at `root_prop × alpha emission`. The TAO that cannot be
     injected is the excess, and it **buys alpha for the protocol** (chain buy, fee-free,
     weighted-pool swap).
3. **Liquidity** (`swap/src/pallet/impls.rs: adjust_protocol_liquidity`).
   - TAO and alpha are added while the balancer weights move to keep the price.
   - What would push a weight outside [0.01, 0.99] waits in the reservoirs.
4. **Participants.** `alpha_out` is split by `SubnetEmissionWeights`: burn, recycle, owner,
   validator, miner, plus gamma shares. Root is paid off the top of the validator slot,
   at the default validator share × root proportion. Root's alpha is recycled when the
   moving prices sum to 1 or less.
5. **Moving prices.**
   - EMA of the spot price, capped at 1, with `SubnetMovingAlpha·b/(b+EMAPriceHalvingBlocks)`.
   - Plus the fast EMA used by gamma.

At each subnet's epoch (`LastEpochBlock + Tempo`, or `PendingEpochAt` when the owner
triggered it):
- validator, miner and owner alpha become stake;
- the owner-withheld miner incentive is burned or recycled (`RecycleOrBurn`);
- without miner incentive, validators get the miner share as well;
- root dividends are handled as below;
- gamma shares, including what earlier epochs left unconverted, are sold within their
  price limits and with swap fees, and the target subnets' alpha is bought and burned
  (`subnets/gamma.rs`).

Root TAO grows with what root claims receive, which raises root proportion over time.

## Assumptions and trade-offs

"No alpha trading" leaves out what users decide. The chain and its regular actors
still act. Where the runtime leaves a choice to an actor, this is what the backend
assumes:

- **Root dividends.** In spec 498 root dividends are no longer sold at the epoch.
  - They go to beta baskets as alpha stake. They are sold only when root stakers call
    `claim_root`, and the validator's take is staked rather than sold.
  - The backend assumes root stakers claim what they earn. At each epoch the root
    dividend minus the validator take is sold into the pool, and the TAO goes to root.
  - The take is the root-stake-weighted average of the root validators' `Delegates`
    takes, read from chain (8.9% at block 9645817, against the 18% default).
  - `--root-claim` sets the claimed share; at 0, nothing is sold and root dividends stay
    as stake.
  - This is the "root selling" behind the price drops; the TAO it yields is
    `root_selling` in the summary.
- **Miners.** They keep their incentive staked in the yield and price figures. Only
  `est_yield_per_4week%` assumes they sell it all at each epoch, as today's "4w est".
- **Gamma.** It converts at the epoch as the runtime does, assuming the TAO/USD oracle
  keeps updating. The oracle is an actor too, and only the amount credited depends on it.
- **Validators and weights.** These are not simulated:
  - dividends go pro rata to alpha stake;
  - `MinerBurned` and whether a subnet has miner incentive stay as they were at the last epoch;
  - root dividends are assumed to find root-staked validators. The runtime recycles them
    when none of a subnet's validators has root stake, but telling that needs every
    validator's stake.
- **Epoch cap.** `MaxEpochsPerBlock` (2) defers a colliding epoch by a block, and an
  epoch whose input state is inconsistent is skipped. The backend ignores both.
- **Step size.** The block-by-block model is exact up to float rounding. For speed, a
  projection steps 4 blocks at a time during the first day, 20 during the first week and
  60 after that. Per-block flows are applied per step, and epochs and the gate bar
  update fire at the end of their step, so up to one step of emission is distributed early. Against a block-by-block run on the same snapshot
  (`DTAOSTATS_SLOW=1 python -m unittest`), every percentage figure agrees within
  0.04 pp, or 0.1% of its value for the annualised yield; it is 25× faster.

These figures will differ from today's dtaostats.io, which predates chain buys, the
emission weight vector and the gate. For older subnets the projected price usually
**rises** (negative price drop), because chain buys now spend most of their TAO
emission on alpha.

## Layout

```
dtaostats/
  scale.py     storage keys (xxh64, blake2) and SCALE decoding
  rpc.py       HTTP JSON-RPC with batching and retries
  chain.py     the storage items read and the snapshot of one block
  model.py     the simulation (one vectorised step for all subnets)
  metrics.py   per-subnet figures and projections
  output.py    JSON / CSV writers
  verify.py    one simulated block against the chain's own records
  __main__.py  command line: run, once, verify
tests/         unit tests on recorded snapshots (blocks 9645816 and 9645817)
```
