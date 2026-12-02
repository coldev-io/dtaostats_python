# Test fixtures

Every file is a byte copy of its source unless its row says otherwise; sizes in bytes, sha12 = the first 12 hex
digits of its sha256.

## golden-9631888/ (1,223,937 B): the node's answers at block 9631888

Copied unchanged from a recorded B / B+1 pair at block 9631888 (`pair-9631888`, one locked node run, manifest
sha12 2233210ce8b6), with the extracts, the yield figures and the one rebuilt answer named below. `tests/fakes.py` loads
every recorded `<name>.req.json` / `<name>.resp.json` pair of the folder and serves them as a key -> value node:
storage by key, runtime calls by name and arguments, whatever the request order.

| file | size | sha12 | what |
|---|---|---|---|
| 9631888.req.json | 456,787 | f4f5c5bfbed1 | the recorded batch at B: header, runtime version, get_all_dynamic_info (not read by the product; tests/test_fields.py checks fields.snapshot_fields against it), current_alpha_price_all, NetworksAdded keys, state_queryStorageAt of the 16 globals + 45 maps x netuids 0..131 (the two other maps a run reads are in the files below) |
| 9631888.resp.json | 704,564 | 079072e4a104 | its answers |
| selfcheck.req.json | 970 | 20d45064e32e | get_subnet_to_prune, get_block_emission, and for netuid 72 get_subnet_emission_weights and both sim_swaps of 1e9 rao |
| selfcheck.resp.json | 572 | 833a1be65c5a | their answers |
| head.json | 203 | 37eee0b8fb16 | the answer to chain_getFinalizedHead: the hash of B (synthetic: the recorder read B by number) |
| unconverted-gamma.req.json | 225 | f54a6389f127 | the UnconvertedGammaEmission prefix walk at B (state_getKeysPaged, a page of 1,000), from a separate one-request node read at the same hash (`pair-9631888/uge-9631888/uge-1`, its summary sha12 fce51614a092) |
| unconverted-gamma.resp.json | 38 | 94cfd3441654 | its answer: no key |
| total-alpha-staked.req.json | 9,915 | 0a42b6b771b4 | state_queryStorageAt of the 132 TotalAlphaStaked keys (netuids 0..131) at B, from a separate one-request node read at the same hash (`pair-9631888/tas-9631888/tas-1`, its summary sha12 33071092205f) |
| total-alpha-staked.resp.json | 12,752 | cdae241cd22e | its answer: 129 values, 3 keys absent (netuids 57, 109, 131) |
| subnet-epoch-consensus.req.json | 9,915 | 6fb28ee17679 | rebuilt, not a node response: state_queryStorageAt of the 132 SubnetEpochConsensus keys at B, from a decoded seed of B (sha12 5cd598535b9f); subnet-epoch-consensus.README.md says how |
| subnet-epoch-consensus.resp.json | 10,704 | 29e7f4edf84f | its answer, rebuilt the same way: Null on 7 netuids, Yuma stored on 1, 124 absent |
| subnet-epoch-consensus.README.md | 1,544 | 4fc93dd65497 | the source and method of the two rebuilt files |
| 9631889-pending-validator.json | 4,191 | 47b0e6d90085 | extracted: the raw PendingValidatorEmission values of netuids 0..131 at B+1 from 9631889.resp.json (704,502 B, sha12 dce5b8684edf, not copied); the method is in tests/test_yields.py |
| yield-oracle.json | 11,557 | a5aebbb207b8 | numbers only: S0 and the daily yield of the 128 rows from an independent implementation of the yields (its README sha12 44d0cbb89846), run offline on B (tests/test_yields.py) |

## pair3-9632519/ (1,164,186 B): the node's answers at block 9632519, a gate-refresh pair

Copied unchanged from a recorded B / B+1 pair 9632519 / 9632520 (`pair-9632519`, one locked node run, manifest
sha12 88c582465797): the files a run at B reads, in the golden-9631888/ layout, except TotalAlphaStaked and
SubnetEpochConsensus, which that recording does not hold: the fake node answers their keys as absent (0 and Yuma). Of its addon/ folder
only the two gamma batches are copied; the B+1 files are not. 9,632,520 % 360 == 0, so B+1's hook refreshes the gate bar first;
tests/test_pair3.py checks the bar the writer computes at B against the one the chain stored at B+1.

| file | size | sha12 | what |
|---|---|---|---|
| 9632519.req.json | 456,787 | 616e02d25689 | the recorded batch at B, as golden-9631888/9631888.req.json |
| 9632519.resp.json | 704,596 | 8c89ebfe2145 | its answers |
| selfcheck.req.json | 970 | 542184de899d | the self-check calls at B (netuid 72) |
| selfcheck.resp.json | 572 | 9218f033edbc | their answers |
| head.json | 203 | d33672e7b44b | the answer to chain_getFinalizedHead: the hash of B (synthetic: the recorder read B by number) |
| 9632520-emission-gate-bar.json | 266 | 896dd1659e73 | extracted: the EmissionGateBar key and raw value at B+1 from 9632520.resp.json (704,586 B, sha12 c5449aa44358, not copied) |
| unconverted-gamma-keys.req.json | 225 | 03d00e9b2835 | the UnconvertedGammaEmission prefix walk at B (addon/9632519-5) |
| unconverted-gamma-keys.resp.json | 114 | 669eb4e0aae1 | its answer: one key, subnet 93 owing subnet 28 |
| unconverted-gamma-values.req.json | 225 | 3c42c9a9653a | state_queryStorageAt of that key at B (addon/9632519-6) |
| unconverted-gamma-values.resp.json | 228 | cbe769ab444c | its answer: 539,999,846 alpha rao |

## dtaostats-io/ (1,770 B): excerpts of today's site files

From a one-fetch cache of dtaostats.io, capture 2026-12-02T03:48:50Z. They pin today's JSON keys and
CSV header (tests/test_writer.py).

| file | size | sha12 | source (sha12) |
|---|---|---|---|
| dtaostats.csv | 1,224 | ae6d8490fa99 | the first 2 lines (header + first row) of dtaostats.csv 79daa0f7b547 |
| dtaostats.json | 546 | 74766ad6d907 | `time`, `block` and `sn86` of dtaostats.json ed39b93a43e3 |

## dtaostats-io-044910Z/ (254,741 B): today's site at golden block 2

The three files of a one-fetch cache of dtaostats.io, capture 2026-12-02T04:49:10Z (`block` 9631888 = golden
block 2, the block of golden-9631888/), copied unchanged. tests/test_site.py measures the parity of the site's
formulas, the modelling choices and the "why our numbers differ" counts on them.

| file | size | sha12 |
|---|---|---|
| dtaostats.csv | 88,681 | db64fc0ab16f |
| dtaostats.json | 63,458 | 778c8c24ff82 |
| index.html | 102,602 | 573c07f42d0b |

index.html stays whole: it is the byte-exact capture the site parity rests on. The tests read only its
`<i id="snN">` cells (tests/test_site.py: the moving price and its "now" mark, the "+" and skull markers).

## recorded-reads/ (558,574 B): the node's answers at blocks 9631790 and 9631806, the first recordings

For tests/test_prices.py: only the files it reads, copied from the first recorded node runs, one a block (their
`fixtures/<block>/` folders).

| file | size | sha12 |
|---|---|---|
| 9631790/run_stats.json | 316 | 448b51685fb6 |
| 9631790/04-runtime_apis-networksadded.req.json | 594 | 425bb9329f03 |
| 9631790/04-runtime_apis-networksadded.resp.json | 125,945 | 11edb31b3f87 |
| 9631790/05-qsa-0.resp.json | 152,450 | a2abf69ec4c6 |
| 9631806/run_stats.json | 316 | 3a8bc1ef2787 |
| 9631806/03-runtime_apis-networksadded.req.json | 594 | 4ff8d0d1b71f |
| 9631806/03-runtime_apis-networksadded.resp.json | 125,909 | ba97f940493c |
| 9631806/04-qsa-0.resp.json | 152,450 | 68ad0392c4b3 |

## p2-price-inputs-<block>.json (4 x 10,914 B)

The decoded pool inputs (SubnetMechanism, SubnetTAO, SubnetAlphaIn, Swap.SwapBalancer quote) of every
subnet at four blocks, for test_prices.py, under the names it uses.

| file | sha12 | source |
|---|---|---|
| p2-price-inputs-9631790.json | 672cf9496f83 | the `mech/` reader's output (moved here from tests/price-inputs-9631790.json) |
| p2-price-inputs-9631806.json | 9e66fbc055b4 | the same (moved here from tests/price-inputs-9631806.json) |
| p2-price-inputs-9632036.json | a260ffd5cd4a | the golden block 1 pair decode (`pairat/out/`) |
| p2-price-inputs-9632037.json | 36c47afb4ffa | the same, at the child block |

## p2-golden1-pair-9632036-decoded.json (707,611 B, sha12 5e4a082afedf)

Golden block 1: the recorded B / B+1 pair 9632036 / 9632037 (one locked node run), decoded offline by
decode_pair.py (`pairat/out/pair-9632036-decoded.json`, the golden-1 decoded pair). Exact JSON integers; fixed-point values as {"bits": N}; absent keys carry the metadata default
and are listed. For tests/test_golden.py (parent -> child coinbase replay) and test_prices.py.

## forecast-cells.schema.json (2,960 B, sha12 21bf97b22103)

Written for the tests, not copied: a small schema of one subnet's forecast as the chain forecast's `simulate_yield`
gives it at the default horizons (every scenario at every horizon, and the four observed yields), in the forms the
validator of tests/test_forecast.py reads (object, required, properties, $ref, number). The files' contract is
schema/dtaostats.schema.json.

## The note fields of nine recorded files

The `note` field of p2-golden1-pair-9632036-decoded.json, p2-golden2-pair-9631888-decoded.json,
p2-pair3-9632519-decoded.json, p2-golden2-addon-summary.json, p2-pair3-addon-summary.json,
p2-golden2-escrow-9631888-summary.json, p2-golden2-uge-9631888-summary.json, p2-pair3-basket-9632520-summary.json and
p2-pair3-sn107-epoch-facts.json says in plain words what the file holds; every other value is as recorded (each file
loaded without `note` equals its source loaded without `note`). The sha12s that name a source, in the golden-9631888
table and inside the files (`source_sha12`, `sources`), are the sources' own.
