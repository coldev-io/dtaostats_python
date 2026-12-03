# dtaostats, part 2: Python backend

Reads a subtensor node and writes the dtaostats figures of every subnet as
one JSON document per block: the pools as they are now, and where the
chain's own emission logic takes them over the next day, week and four
weeks.

- **The current chain logic.** Chain buys, eTAO emission weights, gamma
  shares and the emission gate, as in runtime spec 498.
- **Tested against the chain at every block.** Each document says whether
  the model reproduced what the chain recorded for that block. Over the
  400 blocks up to 9,640,480 it did, on all 132 subnets: the TAO each
  subnet was given to the rao, the alpha injected with it and the TAO in
  the pools to within 1 rao, gamma conversions included
  ([Is it right?](#is-it-right)).
- **A document for every block**, about 15 seconds after the block
  appears.
- **Light on the node.** One state request per block, about four requests
  in all.
- **One dependency**, numpy. The node is spoken to with the standard
  library.

## Run it

With a subtensor node on the same host (`ws://127.0.0.1:9944`):

```sh
docker compose up -d
docker compose logs -f
```

The latest document is `./out/dtaostats.json`. The service waits for the
node if it is not up yet, and picks up again after an outage. A node that
is still catching up with the chain is read once per block time until its
head is current.

Without Docker (Python 3.10 or newer):

```sh
pip install -r requirements.txt
python -m dtaostats run            # follow the chain
python -m dtaostats once           # one document for the current block, then exit
python -m dtaostats once --at 9640282 --stdout    # a past block, from an archive node
python -m dtaostats verify --blocks 400           # test the model against the chain
```

## What it writes

| File | Content |
|---|---|
| `out/dtaostats.json` | The newest block. Replaced in one step, so a reader never sees half a file. |
| `out/dtaostats.csv` | The same as a table, one row per subnet. |
| `out/blocks/<block>.json` | One file per block, the last 50. |

The document keeps the layout of the previous `dtaostats.json`, so
existing readers keep working: `time`, `block` and one `snN` object per
subnet, whose first fifteen fields are the previous ones in their old
order. New fields follow them, and everything that is not a subnet is
under `meta`.

```
{
"time": 1796287476.0,
"block": 9640283,
"meta": {"schema":2, "spec_version":498, "check":{"block":9640283,"ok":true,"subnets":132,"max_diff":2.0,"failed":[]},
         "horizons":{"1d":7200,"1w":50400,"4w":201600}, "scenarios":{"hold":{...},"miners_sell":{...},"all_sell":{...}},
         "network":{"block_emission":0.5, "chain_buy":0.3169, "gate_bar":0.00465, "root_sell":true, "gamma_minting":true, ...}},
"sn64": {"price":0.0584, ..., "yield_4wpct":4.39, "burnpct":0.0,
         "moving_price":0.0586, "emission_share":0.0741, "chain_buy":0.0296, "epoch_in":200, "prune_rank":110, ...,
         "proj":{"1d":{...}, "1w":{...},
                 "4w":{"hold":       {"price":0.0620, "price_chg_pct":6.14, "yield_pct":2.59, "net_yield_pct":8.89, ...},
                       "miners_sell":{"price":0.0594, "price_chg_pct":1.72, "yield_pct":2.63, "net_yield_pct":4.39, ...},
                       "all_sell":   {"price":0.0581, "price_chg_pct":-0.45, "yield_pct":2.65, "net_yield_pct":2.19, ...}}}},
...
}
```

Every field is described in [docs/schema.md](docs/schema.md).

A projection is given for each scenario. The chain never sells for
anybody, so `hold` is the chain by itself; the others add what recipients
may do with the alpha they are paid.

| Scenario | Who sells what they are paid |
|---|---|
| `hold` | nobody |
| `miners_sell` | miners |
| `all_sell` | miners, the subnet owner and root stakers |

## Settings

All are optional. Each is an environment variable (or a line in `.env`
next to `docker-compose.yml`), and most have a command-line option; see
`python -m dtaostats run --help`.

| Variable | Default | Meaning |
|---|---|---|
| `NODE_URL` | `ws://127.0.0.1:9944` | The node. `ws://` and `http://` are the same port; `wss://` and `https://` work too, and so does a key in the query string. |
| `OUT_DIR` | `out` | Where the files go. Under Docker it is the folder on the host, `./out` by default, and has to start with `/` or `./`: Compose takes a bare name for a volume. |
| `HORIZONS` | `1d=7200,1w=50400,4w=201600` | Projection horizons as `label=blocks`. `none` gives current figures only. |
| `SCENARIOS` | `hold,miners_sell,all_sell` | Built-in names, or your own as `name=miners:owner:root` with the fraction each sells, such as `half=0.5:0:0`. |
| `HEAD` | `best` | `best` or `finalized`. Blocks are finalized several at a time, and only the newest of them gets a document. |
| `WORKERS` | `2` | Projections computed at the same time. |
| `KEEP_BLOCKS` | `50` | Per-block files kept. `0` writes none. |
| `CSV` | `1` | `0` writes no CSV. |
| `LOG_EVERY` | `25` | Blocks between two summary lines in the log. |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO` or `WARNING`. |

## Is it right?

The coinbase and the epochs run before any transaction of their block, so
what they record follows from the previous block's state alone. `verify`
reads consecutive blocks from the node, simulates each from the one
before, and compares with what the chain recorded:

```
$ python -m dtaostats verify --blocks 400 --at 9640480
model against chain, runtime spec 498
blocks 9640081 to 9640480, each simulated from the block before, 132 subnets
  storage item               compared   exact    max diff  relative  where
  SubnetTaoInEmission           52800   52800           0   0.0e+00
  SubnetAlphaInEmission         52800   51860           1   7.5e-07  sn1 at 9640081
  SubnetAlphaOutEmission        52800   52800           0   0.0e+00
  SubnetExcessTao               52800   52789           1   7.7e-06  sn104 at 9640117
  SubnetMovingPrice             52800   52800           0   0.0e+00
  PendingOwnerCut               52800   52800           0   0.0e+00
  PendingServerEmission         52800   52800           0   0.0e+00
  PendingValidatorEmission      52800   52800           0   0.0e+00
  PendingRootAlphaDivs          52800   52800           0   0.0e+00
  PendingGammaEmission          52800   52800           0   0.0e+00
  LastEpochBlock                52800   52800           0   0.0e+00
  UnconvertedGammaEmission       3600    3600           0   0.0e+00
  SubnetTAO                     51681   51670           1   5.1e-13  sn104 at 9640117
  SubnetAlphaIn                 51681   50724         256   5.1e-13  sn25 at 9640270
  SubnetProtocolAlpha           51681   51649         256   3.1e-11  sn25 at 9640270
  SwapBalancer                  51681   24616       16448   3.3e-14  sn35 at 9640209
  SubnetAlphaOut                51681   51645 3.02848e+09   2.7e-04  sn132 at 9640373  (not judged)
  OK (a difference counts if it is beyond both 4 units and 1e-09 of the value)
```

The exit status is 0 if every judged item is within the limit and 1 if
not. A node that no longer has the older blocks of the window (one that
prunes keeps 256 blocks), or that rations them, cuts the window short: the
blocks compared until then are reported, a last line says why there are no
more, and the status is 2.

- `UnconvertedGammaEmission` is the alpha of each gamma share that the
  chain has not converted. These 400 blocks include a conversion the chain
  held back, at block 9,640,094, and made an epoch later. The model did
  the same.
- Pools are compared on the subnets nobody traded on in that block; the
  subnets of a gamma conversion are among them. Pool TAO is within 1 rao.
  One rao of TAO more or less in a chain buy is some hundred rao of alpha
  on a low-priced subnet, which is the largest difference in
  `SubnetAlphaIn`. `SwapBalancer`, the pool weight, is in units of 1e-18.
- `SubnetAlphaOut` is shown without being judged. Two things that only
  the chain's per-account state decides move it: a queued root dividend
  that the chain recycles, and the part of miner emission that an epoch
  withholds ([docs/model.md](docs/model.md)).

The service repeats this test for every block it processes. The
result is in each document (`meta.check`) and in the log, so a runtime
upgrade that changes the emission logic is noticed at its first block.

What the model leaves out, and how much that matters, is listed in
[docs/model.md](docs/model.md).

## Speed and load

Measured with Python 3.12 and numpy 2.5 on one core of an AMD EPYC 7C13:

| Horizon | Blocks | Three scenarios |
|---|---|---|
| one day | 7,200 | 0.5 s |
| one week | 50,400 | 3.2 s |
| four weeks | 201,600 | 14.2 s |

Every block is simulated; nothing is extrapolated. One pass serves all
horizons, so a document costs what its longest horizon costs. That is a
little longer than a block, so two workers overlap and no block is
skipped. If the machine is too slow for that, the newest block wins and
the log says how many were skipped. Blocks that pass while the node cannot
be reached count as skipped too; they are not made up for. Shorter
horizons or fewer scenarios give faster documents.

Per block the node gets one batched read of about 5,400 storage values,
and the requests that ask for the head, which are timed from the block's
own timestamp: about four requests in all. The node is asked to list the
subnets once, at the start; after that the read itself tells when their
set has changed. A public endpoint that answers "busy" is given the time
it asks for.

The log has one line at the start, one for the first document, and then a
summary every 25 blocks (here every 5, from a run against the public
endpoint, with the path of the output folder cut short). `lag` is the
time from a block's appearance to its document:

```
2026-12-03 14:01:12 INFO dtaostats-python 0.1.0: node https://entrypoint-finney.opentensor.ai:443 (best head), writing to out, horizons 1d=7200 1w=50400 4w=201600, scenarios hold miners_sell all_sell, 2 worker(s)
2026-12-03 14:01:28 INFO block 9641858 written 15.6 s after it appeared; a summary follows every 5 blocks
2026-12-03 14:02:13 INFO block 9641862: 5 written, 0 skipped, 0 failed; compute 14.5 s, lag 15.2 s (max 15.6); 4.8 node calls per block; model check 5/5 ok
2026-12-03 14:03:14 INFO block 9641867: 5 written, 0 skipped, 0 failed; compute 14.9 s, lag 15.5 s (max 16.1); 3.2 node calls per block; model check 5/5 ok
2026-12-03 14:04:14 INFO block 9641872: 5 written, 0 skipped, 0 failed; compute 14.7 s, lag 15.3 s (max 15.6); 3.8 node calls per block; model check 5/5 ok
2026-12-03 14:05:14 INFO block 9641877: 5 written, 0 skipped, 0 failed; compute 14.7 s, lag 15.2 s (max 15.5); 3.6 node calls per block; model check 5/5 ok
```

## Layout

```
dtaostats/
  rpc.py        JSON-RPC over HTTP, standard library only
  hashing.py    xxHash64 and the storage key hashers
  scale.py      the few SCALE types that are read
  storage.py    every storage item used, with its type and default
  snapshot.py   the state at one block
  simulate.py   the chain's block step; each method names its runtime function
  metrics.py    figures per subnet
  report.py     the document
  output.py     JSON, CSV and files
  verify.py     model against chain
  service.py    the follow loop
  config.py     settings
  __main__.py   command line
docs/model.md   what is modelled, what is not, and what to do on a runtime upgrade
docs/schema.md  every field
tests/          160 tests, among them the model against recorded blocks of the chain
```

```sh
python -m unittest discover -s tests -t .
```

The tests need no node and run in a few seconds.

## Differences from the previous dtaostats.json

Ten of the fifteen previous fields give the previous site's numbers for
the same block: nine to 12 digits and `tao_dereg_excess`, a small
difference of large numbers, to 9 (`tests/test_chain.py` checks this for
block 9,640,282). The others differ on purpose:

- **`alpha_out`, `alpha_burned`, `root_prop`** are the chain's
  `SubnetAlphaOut` and `RootProp`. The previous site added a fixed amount
  per netuid (17,473 alpha for netuids 1 to 64), also for netuids that
  have since been registered anew.
- **`burnpct`** includes the subnet's burn and recycle weights and uses
  the chain's `MinerBurned`, the figure the coinbase itself uses for
  emission shares.
- **`yield_4wpct`** follows the current chain logic. Root dividends are no
  longer sold by the chain, the emission gate moves emission to the larger
  subnets, and TAO that cannot be injected buys alpha.
- **`time`** is the block's timestamp, not the time of the run.
- **Subnets that have not started** are listed.
