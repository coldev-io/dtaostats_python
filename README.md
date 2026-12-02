# dtaostats (Python backend)

Reads Bittensor subnet state from a finney node and writes the two files dtaostats.io serves:
`dtaostats.json` and `dtaostats.csv`. Python 3.12, standard library only.

## Run

    docker compose up -d                      # project coldev-p2: a run every 10 finalized blocks, files in its data volume
    docker compose run --rm backend --once    # one run; exit 0, or 1 on any failure

Without Docker: `OUT_DIR=./data python -m dtaostats --once`.

Settings (environment): `NODE_URL` (default: the public entrypoint
`https://entrypoint-finney.opentensor.ai:443`; use your own node if you have one), `RUN_EVERY_BLOCKS`
(10, the minimum), `OUT_DIR` (`/data`), `LOG_LEVEL` (`INFO`). Option `--selfcheck-netuid N` fixes the
subnet of the per-subnet self-checks. The client connects to `NODE_URL` directly: it ignores
`*_proxy` variables and refuses HTTP redirects.

Tests (offline, from recorded node answers at block 9631888):

    pip install --require-hashes -r requirements-dev.txt
    python -m pytest

## Output

`dtaostats.json`:
- Today's shape: `time` (when the file was written), `block`, and one `sn<netuid>` object per started
  non-root subnet, in ascending price, with today's 15 keys in today's order and types.
  - `low_price`, `tao_locked`, `tao_dereg_excess` and `liq_price` use the site's formulas (design note r3
    section 4), with alpha_held = SubnetAlphaOut - AlphaAssets.AlphaBurned. `burnpct` = 0.41 x the
    MinerBurned fraction.
  - `yield_4wpct` is `null` until the simulation exists; `meta.model_pending` lists it.
  - A ratio whose denominator is zero (an empty pool, no held alpha) is written as 0.0, so the legacy keys
    stay numbers.
  - A subnet with no FirstEmissionBlockNumber and SubtokenEnabled false has not started: it gets no row
    (as on the site) and is listed in `meta.not_started`.
- Every new number is in `observed` (OBSERVED-H: chain values at the block and pure functions of them):
  moving price, registration block, protocol alpha, balancer weight, fee rate (raw u16), emission flag,
  last-block alpha emission, injected alpha and chain-buy TAO, eq_price, the low / liq ratio and
  alpha-burned percentages, and raw twins as decimal strings (`*_rao` amounts, `*_bits` fixed point).
  - `alpha_emission`, `alpha_injected` and `chain_buy_tao` are the chain's counters at the block
    (SubnetAlphaOutEmission, SubnetAlphaInEmission, SubnetExcessTao). The coinbase writes them only for
    the subnets in its emit set (started, SubtokenEnabled, registration allowed), so for a started subnet
    outside that set they are the stored values from the last block it emitted, shown as stored
    (OBSERVED-H).
  - `tao_emission`, `emission_share`, `gate` and `etao` come from the chain's own functions
    (`dtaostats.chain`: emission, gate, buys, etao) run on the state at the block, which is the input of the
    next block's coinbase: the subnet's TAO award, its share after the gate and the enable switch, its
    Hill gate factor, and its block alpha split by SubnetEmissionWeights and SubnetGammaEmission into
    burn / recycle / owner / validator / miner / gamma (`validator` is the whole slot; root's part comes
    out of it later in the block, from the issuance after the pool step).
  - A subnet with no demand share under a positive gate bar has no gate factor: no `gate` key. A started
    subnet outside the emit set gets 0 TAO, share 0 and a zero split.
- Top level: `emission_gate_bar` (+ `_bits`), `emission_bar_rank`, `block_emission` (+ `_rao`),
  `dereg_next` (the chain's get_subnet_to_prune), `totals`, and a closed `meta` (block, hash, block time,
  spec version, the run's calls, requests, bytes and seconds, labels, self-check result).
- Not written yet: `next` (PROJECTED-H+1) and `sim` (SIMULATED), `gamma_sell_alpha` (the gamma
  conversion is not built), and `totals.root_sell_tao_per_block` (`null`, in `meta.model_pending`).
  The chain functions for the next block's step (swap fill, chain buy and injection, epoch scheduling and
  settlement, the one-block step) are in `dtaostats.chain` and tested against golden block 1
  (9632036 -> 9632037), but a run does not call them yet.

`dtaostats.csv`: today's 48 columns in today's order, then `trading_price` and the `observed` keys
(`etao` as `etao.<part>` columns).
Cells this version does not compute (yields, price drops, TH ... gain140000) are empty. Two site rules
are copied, not derived from the chain: `registered_at` = max(NetworkRegisteredAt, 4,920,350), fitted on
128 of 128 rows (`SITE_REGISTERED_AT_FLOOR`; the raw block is in `observed`), and an exact zero in
`alpha_protocol` and `tao_dereg_excess` is written as `0`.

Both files go to a temp file in the same directory and are then renamed into place, so a reader never
sees a partial file and a failed run leaves the last good files.

### Against the site, same block

At block 9631888 (the site's capture 2026-12-02T04:49:10Z is of the same block):
- the same 128 subnets in the same order;
- `price` and `trading_price`: 128 of 128 within 5e-16 relative; `tao_in`, `alpha_in` and the CSV
  `registered_at` and `alpha_protocol` texts: 128 of 128 equal; the text `0` cells: 30 and 81, as the site;
- `alpha_held`: 126 of 128 within 1% (worst 3.8%); `alpha_burned`: 42 of 128 within 1%. This version's
  alpha_burned is the chain counter AlphaAssets.AlphaBurned; the site's is SubnetAlphaOut minus the sum of
  the holdings, a different quantity. The derived keys (`alpha_ratio`, `low_price`, `tao_locked`,
  `liq_price`, `tao_dereg_excess`) follow this gap;
- `alpha_out`: 63 of 128 equal, 118 within 1% (worst SN7, 35%); `root_prop`: 121 of 128 within 1%;
  `burnpct`: 88 of 128 equal. These are open differences of definition, not rounding.

## Design decisions

- **One block hash per run.** Every read of a run is made at the same finalized hash, so all numbers
  describe one chain state, and a re-read of that hash gives the same files.
- **Three POSTs.** The finalized head; then one JSON-RPC batch with the header, runtime version, three
  runtime calls (current_alpha_price_all, get_block_emission, get_subnet_to_prune), the subnet list and all
  storage values (16 globals and 45 per-subnet maps for root and every subnet, about 6,000 keys, in
  `state_queryStorageAt` requests of up to 2,048 keys); then the per-subnet self-check calls, which need
  the block number and subnet list. The storage keys come from the previous run's subnet list; a new
  subnet's keys go into the third POST. About 13 requests and 26 s of pacing per run.
- **Self-checks.** Every run, the chain's current_alpha_price_all must equal the spot price this program
  computes from the pools with the chain's fixed-point arithmetic (`dtaostats.chain`), floored, on every
  subnet including root, and get_block_emission must equal the emission schedule of TotalIssuance. The
  per-subnet check rotates through the subnets, one every 10 blocks: get_subnet_emission_weights must
  equal the stored SubnetEmissionWeights. get_subnet_to_prune and the two sim_swaps are read and decoded
  but not compared yet. A mismatch is a WARN line, `selfcheck=fail` in the run's summary line and
  `meta.selfcheck.ok` false.
- **Zero runtime dependencies.** A small strict SCALE reader written for the v497 types replaces
  scalecodec and the 0.9 MB runtime metadata download. Each value must use exactly its bytes, so a runtime
  that changes a layout fails the run loudly instead of writing wrong numbers; a new spec version alone is
  logged as a warning.
  - Dependency counts: at run time 0 direct and 0 transitive (standard library only). For the tests,
    `requirements-dev.txt` pins 1 direct dependency, pytest 9.2.0, and its 4 transitive ones (iniconfig
    2.3.1, packaging 26.4, pluggy 1.7.0, pygments 2.21.0), each with `==` and a `--hash`. pytest's other
    requirements apply only on Windows (colorama) or below Python 3.11 (exceptiongroup, tomli).
- **Cadence and pacing.** One run every `RUN_EVERY_BLOCKS` finalized blocks (2 minutes at the default 10;
  lower values are refused). A run is skipped when the finalized head has not moved, and runs never
  overlap. One client serves the whole process: it spaces POSTs by 2 s per request they carried, also
  across runs, retries a failed POST after 4 s and 8 s, and on HTTP 403 or 429 stops reading for an hour.
  Its User-Agent is `dtaostats-python/<version>`.
- **Logs.** One INFO line per stage of a run with its seconds (`stage=head`, `read` for POSTs 2 and 3,
  `decode`, `selfcheck`, `write`), then one summary line (`block= spec= posts= reqs= kb= s= sim_s= step=
  subnets= selfcheck= out=`): 6 INFO lines a run, at most 10 once the step and the simulation are added.
  WARN lines for a retried POST, a skipped run, a spec change and a self-check mismatch.
