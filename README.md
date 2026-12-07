# dtaostats Python backend

A read-only backend for Coldev Part 2. It acquires a consistent Finney snapshot at a requested block, computes weighted-pool metrics, and forecasts aggregate tokenomics locally. Python 3.11+; **zero runtime dependencies**. The upstream MIT-0 license is preserved; the submission protocol is preserved in a compatible wrapper.

## Run

```bash
python3 -m dtaostats.cli --block 9671240 --save-snapshot output/snapshot.json
# Replay with no RPC calls:
python3 -m dtaostats.cli --snapshot examples/snapshot-9671240.json
# Live refresh; last successful output survives a failed refresh:
python3 -m dtaostats.cli --interval 120
# Chain balances only, no forecast:
python3 -m dtaostats.cli --blocks 0
```

Output is `output/dtaostats.json` and `output/dtaostats.csv`. The JSON retains the legacy top-level `time`, `block`, and `sn<N>` shape; `_meta` supplies provenance and assumptions. `--block` accepts a height or hash; the default is the finalized head. Use an HTTP(S) archive endpoint with `--endpoint` or `SUBTENSOR_ENDPOINT`.

```bash
docker compose up --build -d
docker compose logs -f backend
# The named stats volume contains the published files.
```

For an offline container demonstration:

```bash
docker build -t dtaostats-python .
docker run --rm --read-only --tmpfs /tmp dtaostats-python \
  --snapshot examples/snapshot-9671240.json --output /tmp/stats
```

The sibling frontend can consume these files without transformation. Mount the output directory at its `/app/public/data` path. `--miners-sell` adds a clearly identified hypothetical sale of new miner rewards; it is off by default.

## Accuracy and scope

Snapshot balances are read directly from one block hash. Runtimes **497 and 498** are supported; unknown versions are refused. Storage keys, codecs, defaults and source revisions are in `dtaostats/runtime-497.json` and `dtaostats/runtime-498.json`; raw responses and their digest are retained in the saved snapshot. Missing ValueQuery entries use documented runtime defaults; required global storage cannot silently become zero.

The external forecast implements EMA-price allocation, withheld-miner scaling, rank/quantile emission gating, disabled subnet redistribution, issuance halvings, root's baseline carve-out, configurable eTAO splits, protocol chain buys, weighted Balancer swaps, unbalanced liquidity injection and both reservoirs. Gamma allocations are retained, and conversions are modeled as source-alpha sales and target-alpha purchases/burns while the existing oracle remains fresh. In the no-transactions scenario the oracle expires after its actual 300-block window; it is not assumed to refresh itself.

**This is an approximate aggregate model, not bit-identical chain execution.** Governance, the subnet set, eligibility, and miner-burn ratios remain frozen. Epoch payouts and gamma flows are smoothed over the integration step; queued gamma from the initial state, gamma slippage ceilings, order fills, validator-specific take/Yuma effects, scheduled governance, and future drand reveals are not reproduced. The separate Coldev native entry executes the actual runtime for those state transitions. Forecast labels and `_meta` make this distinction visible.

The reference staking yield is a hypothetical pro-rata alpha validator position before validator take; it is not a prediction for every wallet. Root rewards are basket holdings in this runtime: no automatic root liquidation is invented. Existing pending emissions, changes to future validator weights and activity, and individual lock distributions can cause further differences from full execution.

`--step 1` is the highest-resolution external model. The default 20-block step splits at gate boundaries; all simulation runs without further RPC queries. The runtime-498 fixture covers **all 134 live subnets** at block 9671240; the historical runtime-497 fixture covers 131 subnets, including those omitted by the old site's export. A 28-day replay took about five seconds on the development machine; acquisition and replay timings are separately recorded in `_meta`.

### Fields that need care

| Field | Meaning |
|---|---|
| `price`, `trading_price` | Weighted Balancer marginal spot price, TAO per alpha |
| `alpha_held` | `TotalAlphaStaked + SubnetProtocolAlpha`; pending unallocated emission is excluded |
| `alpha_burned` | The runtime's recorded `AlphaAssets.AlphaBurned` counter, whose historical baseline differs from implied legacy burn |
| `alpha_issuance` | The runtime's `SubnetAlphaIn + SubnetAlphaOut + BalancerAlphaReservoir`, **not** `AlphaAssets.TotalAlphaIssuance` |
| `tao_locked`, `low_price` | Analytical full-holder-sale scenario using weighted pool math, without order-book, fee or lock effects |
| `liq_price` | TAO reserve / held alpha; a ratio, not a guaranteed dissolution payout |
| `tao_dereg_excess` | `null`: the legacy custom threshold/legacy-versus-new dissolution calculation is not inferred |
| `burnpct` | Miner allocation times withheld fraction, expressed as a 0–1 fraction |
| `yield_4wpct` | Estimated combined return in percent, populated **only** for the 201600-block horizon |
| `forecast` | Explicit horizon, final price, representative staking yield, combined return |

`SubnetAlphaOut` is gross outstanding accounting; it need not equal recorded burned alpha plus staked holdings. Neither balance is manufactured to force that identity. Differences from the old website are expected because the underlying rules changed.

## Verification

```bash
python3 -m unittest discover -s tests -v
python3 tools/compare_runtime.py \
  --snapshot ../dtaostats_native/output/smoke/snapshot.json \
  --final ../dtaostats_native/output/smoke/final-state.json
```

Tests cover known Substrate hash vectors, malformed SCALE, live snapshot values, issuance definition, weighted swaps and conservation, reservoir limits, halvings, emission gates and fallback paths, step convergence, immutable inputs, and explicit unavailable values. The comparison command reports forecast error against a runtime run; it does not assert an unmeasured tolerance.

A full 201600-block convergence check over all 131 subnets is saved in `validation/convergence.json`: step 1 took 92.7 seconds, step 20 took 5.3 seconds, and the maximum relative final-price difference was 0.000592%. This measures integration-step sensitivity **within the aggregate model**, not agreement with the full chain. A repeated live acquisition at the fixture block matched every saved field; request counts and timings are in `validation/acquisition.json`.

Primary implementation references are pinned at [Subtensor 24e1fc7 / runtime 497](https://github.com/RaoFoundation/subtensor/tree/24e1fc7b12ea7ce9d390925dac602ba961997824): `coinbase/subnet_emissions.rs`, `coinbase/run_coinbase.rs`, `staking/stake_utils.rs`, `subnets/emission_weights.rs`, and `pallets/swap/src/pallet/{balancer,impls}.rs`.

## Submission

The registered public hotkey belongs in `coldev.json` **before the final commit**. Run the tests and `python3 tools/preflight.py`. Commit the final files, record the complete 40-character hash, then use the SDK-compatible `submit_work.py` from a compatible Bittensor SDK environment. Verify finalization and read back the commitment before block **9680000**. After committing the hash on-chain, push and open the PR no later than 24 hours after the deadline. The announcement does not require waiting until the deadline to publish and says submission order is not necessarily scored. Do not change the PR until evaluation. Preparing these sources performs no registration, signing, or chain transaction.

For the submission script only, create a separate Python 3.12 environment and install `requirements-submit.lock`. These compatibility pins avoid the legacy SDK's unbounded dependency resolving to an incompatible newer substrate interface. The application's dependency-free environment remains separate.

The original submission script is retained in `tools/upstream_submit_work.py`. The compatible `submit_work.py` preserves its UTF-8 Raw40 payload and whitelist, adds an offline `--dry-run`, checks a clean exact-HEAD checkout, waits for finalization and verifies the stored hash and commitment block. Install `requirements-submit.lock` in a separate Python 3.12 environment. The Raw40 call was successfully encoded against live Finney metadata. Live submission is a separate, explicit signing command; the application and tests never submit transactions.

Runtime 498 compatibility was audited against [v498 / 24df82f](https://github.com/RaoFoundation/subtensor/tree/24df82f16984c684f0380344c27c3715995cb1dd). Its new coldkey gamma balances and emission-weights v2 API do not change the aggregate storage layout used here. Both emission slots and gamma shares are read directly from storage; no deprecated runtime API is used. See `validation/runtime-498.json` for acquisition and cross-extractor evidence.
