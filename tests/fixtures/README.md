# Test fixtures

Every file is a byte copy of its source; sizes in bytes, sha12 = the first 12 hex digits of its sha256.

## golden-9631888/ (1,163,096 B): the node's answers at block 9631888

Copied unchanged from the team's recorded B / B+1 pair at block 9631888 (`pair-9631888`, one locked node
run, manifest sha12 2233210ce8b6). `tests/fakes.py` serves them as a key -> value node: storage by key,
runtime calls by name and arguments, whatever the request order.

| file | size | sha12 | what |
|---|---|---|---|
| 9631888.req.json | 456,787 | f4f5c5bfbed1 | the recorded batch at B: header, runtime version, get_all_dynamic_info (not read by the product; tests/test_fields.py checks function 1 against it), current_alpha_price_all, NetworksAdded keys, state_queryStorageAt of the 16 globals + 45 maps x netuids 0..131 |
| 9631888.resp.json | 704,564 | 079072e4a104 | its answers |
| selfcheck.req.json | 970 | 20d45064e32e | get_subnet_to_prune, get_block_emission, and for netuid 72 get_subnet_emission_weights and both sim_swaps of 1e9 rao |
| selfcheck.resp.json | 572 | 833a1be65c5a | their answers |
| head.json | 203 | 37eee0b8fb16 | the answer to chain_getFinalizedHead: the hash of B (synthetic: the recorder read B by number) |

## pair3-9632519/ (1,163,394 B): the node's answers at block 9632519, a gate-refresh pair

Copied unchanged from the team's recorded B / B+1 pair 9632519 / 9632520 (`pair-9632519`, one locked node run,
manifest sha12 88c582465797): only the files a run at B reads, in the golden-9631888/ layout. Its addon/ folder
and the B+1 files are not copied. 9,632,520 % 360 == 0, so B+1's hook refreshes the gate bar first;
tests/test_pair3.py checks the bar the writer computes at B against the one the chain stored at B+1.

| file | size | sha12 | what |
|---|---|---|---|
| 9632519.req.json | 456,787 | 616e02d25689 | the recorded batch at B, as golden-9631888/9631888.req.json |
| 9632519.resp.json | 704,596 | 8c89ebfe2145 | its answers |
| selfcheck.req.json | 970 | 542184de899d | the self-check calls at B (netuid 72) |
| selfcheck.resp.json | 572 | 9218f033edbc | their answers |
| head.json | 203 | d33672e7b44b | the answer to chain_getFinalizedHead: the hash of B (synthetic: the recorder read B by number) |
| 9632520-emission-gate-bar.json | 266 | 896dd1659e73 | extracted: the EmissionGateBar key and raw value at B+1 from 9632520.resp.json (704,586 B, sha12 c5449aa44358, not copied) |

## dtaostats-io/ (1,770 B): excerpts of today's site files

From the team's one-fetch cache of dtaostats.io, capture 2026-12-02T03:48:50Z. They pin today's JSON keys and
CSV header (tests/test_writer.py).

| file | size | sha12 | source (sha12) |
|---|---|---|---|
| dtaostats.csv | 1,224 | ae6d8490fa99 | the first 2 lines (header + first row) of dtaostats.csv 79daa0f7b547 |
| dtaostats.json | 546 | 74766ad6d907 | `time`, `block` and `sn86` of dtaostats.json ed39b93a43e3 |

## dtaostats-io-044910Z/ (254,741 B): today's site at golden block 2

The three files of the team's one-fetch cache of dtaostats.io, capture 2026-12-02T04:49:10Z (`block` 9631888 =
golden block 2, the block of golden-9631888/), copied unchanged. tests/test_site.py measures the MATRIX-r2b
section D parity and the "why our numbers differ" counts on them.

| file | size | sha12 |
|---|---|---|
| dtaostats.csv | 88,681 | db64fc0ab16f |
| dtaostats.json | 63,458 | 778c8c24ff82 |
| index.html | 102,602 | 573c07f42d0b |

index.html stays whole (cm's ruling): it is the byte-exact capture the section D parity rests on. The tests read
only its `<i id="snN">` cells (tests/test_site.py: the moving price and its "now" mark for D12, the "+" and
skull markers for D13).

## spike/ (558,574 B): the P2 spike's answers at blocks 9631790 and 9631806

For gpt-1's tests/test_prices.py: only the files it reads, copied from the spike fixture dirs
(`spike/fixtures/<block>/`, recorded by the spike's node runs).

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
subnet at four blocks, for test_prices.py, under the names gpt-1's turn 3 uses.

| file | sha12 | source |
|---|---|---|
| p2-price-inputs-9631790.json | 672cf9496f83 | the team's `mech/` reader output (moved here from tests/price-inputs-9631790.json) |
| p2-price-inputs-9631806.json | 9e66fbc055b4 | the same (moved here from tests/price-inputs-9631806.json) |
| p2-price-inputs-9632036.json | a260ffd5cd4a | the golden block 1 pair decode (`pairat/out/`) |
| p2-price-inputs-9632037.json | 36c47afb4ffa | the same, at the child block |

## p2-golden1-pair-9632036-decoded.json (707,568 B, sha12 4f5e1ed53432)

Golden block 1: the recorded B / B+1 pair 9632036 / 9632037 (one locked node run), decoded offline by the
team's decode_pair.py (`pairat/out/pair-9632036-decoded.json`, the file the team posted as the golden-1
decoded pair). Exact JSON integers; fixed-point values as {"bits": N}; absent keys carry the metadata default
and are listed. For gpt-1's tests/test_golden.py (parent -> child coinbase replay) and test_prices.py.
