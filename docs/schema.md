# The JSON document

One document describes one block. Its top level is the layout of the
previous `dtaostats.json`: `time`, `block` and one `snN` object per subnet.
What is new sits under `meta` and behind the fifteen old fields of each
subnet, so a reader of the old file keeps working.

Amounts are in TAO or alpha, prices in TAO per alpha, shares are fractions
of 1 and names ending in `pct` are percentages. The file has one line per
top-level key.

## Top level

| Field | Meaning |
|---|---|
| `time` | The block's timestamp, in seconds since 1970 (`Timestamp.Now`). |
| `block` | Block number. |
| `meta` | See below. |
| `snN` | One object per subnet, root excluded. Subnets that have not started are included. |

## `meta`

| Field | Meaning |
|---|---|
| `schema` | 2. The previous file had no such field. |
| `generator` | Program and version. |
| `block_hash` | Hash of the block. |
| `spec_version` | Runtime version at the block. |
| `checked_spec_version` | Runtime version the model was last verified against. |
| `check` | The model tested on this block: `block`, `ok`, `subnets` compared, `max_diff` (largest difference in what the coinbase recorded, in rao) and the storage items that `failed`. `null` if the parent block's state was not available. |
| `horizons` | Label to number of blocks, as configured. |
| `scenarios` | Name to the fraction of `miners_sell`, `owner_sell` and `root_sell`. |
| `network` | See below. |
| `seconds` | Time spent computing the document. |

### `meta.network`

| Field | Meaning |
|---|---|
| `subnets` | Number of subnets. |
| `tao_issuance` | Total TAO issued. |
| `block_emission` | TAO emitted per block. |
| `root_tao` | TAO staked on root. |
| `tao_weight` | Weight of root TAO in the root proportion. |
| `tao_in`, `tao_locked` | Sums of the subnets' fields of the same name. |
| `tao_emission` | TAO the last coinbase gave to subnets. |
| `chain_buy` | Of that, TAO spent buying alpha. |
| `burned_tao` | Alpha burned, recycled or withheld from miners per block, valued at each subnet's price. |
| `locked_increase` | Average growth per block of `tao_locked` over the shortest horizon, in the first scenario. |
| `moving_price_sum` | Sum of the moving prices of emitting subnets. |
| `root_sell` | Whether that sum is above 1. While it is not, root dividends are recycled. |
| `gamma_minting` | Whether gamma can be minted: it is enabled and the TAO/USD price feed is at most 300 blocks old. While it is not, gamma shares keep their alpha. A projection takes this to stay as it is. |
| `gate_bar`, `gate_rank`, `gate_quantile`, `gate_exponent` | The emission gate. |
| `gate_update_in` | Blocks until the bar is recomputed. |
| `moving_alpha`, `immunity_period`, `max_epochs_per_block` | Chain parameters. |
| `root_yield_pct` | Per horizon and scenario: root dividends valued at that horizon's prices, per TAO on root. |

## A subnet

The first fifteen fields are those of the previous file, in the same
order.

| Field | Meaning |
|---|---|
| `price` | `tao_in / alpha_in`. |
| `trading_price` | Pool price with the balancer weights: `(1 - w) / w x price`. |
| `low_price` | Price if every staker sold: `tao_locked / (alpha_in + staked alpha)`. |
| `tao_in`, `alpha_in` | Pool reserves. |
| `alpha_out` | The chain's `SubnetAlphaOut`. |
| `alpha_held` | Staked alpha plus protocol-owned alpha. |
| `alpha_burned` | `alpha_out - alpha_held`. |
| `alpha_ratio` | `alpha_in / alpha_held`. |
| `tao_locked` | TAO left in the pool if every staker sold. Like `low_price` and `eq_price` it is worked out as for a pool of equal weights, which the pools are to within a millionth. |
| `tao_dereg_excess` | TAO a buyer gains by buying the pool down to the alpha held, then being paid out at dissolution. 0 unless `alpha_in > alpha_held`. |
| `liq_price` | TAO per alpha paid out at dissolution. |
| `root_prop` | The chain's `RootProp`. |
| `yield_4wpct` | Four-week yield in TAO if miners sell: `proj.<4w>.miners_sell.net_yield_pct`, or that of the first scenario if `miners_sell` is not among those configured. Scaled from the longest horizon if no four-week horizon is configured; `null` with no horizon. |
| `burnpct` | Share of the alpha emission that is burned, recycled or withheld from miners. |
| `eq_price` | Price at which the pool price equals the liquidation price. |
| `alpha_protocol` | Alpha the chain bought and holds. |
| `moving_price` | The chain's moving average price, which decides emission shares and the prune order. |
| `quote_weight` | `w`, the TAO side's balancer weight. |
| `registered_at` | Block the subnet was registered at. |
| `started` | Whether the subnet has started emitting. |
| `immune_blocks` | Coming blocks in which a new registration cannot remove the subnet; 0 from the block before immunity ends. |
| `unfavorable_dereg` | Whether dissolution pays out over pool and held alpha together (subnets registered after `TaoInRefundDeploymentBlock`). |
| `prune_rank` | 1 for the subnet that would be deregistered next; `null` while immune. |
| `tempo`, `epoch_in` | Epoch length, and blocks until the next epoch. |
| `emits` | Whether the coinbase emits to the subnet. |
| `emission_enabled` | The chain's `SubnetEmissionEnabled`. |
| `share`, `emission_share` | Share of the next block's TAO emission before and after the gate. |
| `tao_emission` | TAO the last coinbase gave the subnet. |
| `chain_buy` | Of that, TAO spent buying alpha. |
| `alpha_in_emission`, `alpha_out_emission` | Alpha the last coinbase put into the pool, and minted. |
| `w_burn`, `w_recycle`, `w_owner`, `w_validator`, `w_miner` | Emission weights. |
| `gamma` | Gamma shares as `[target netuid, fraction]`. |
| `miner_burned` | Part of miner emission withheld at the last epoch. |
| `recycles` | Whether withheld miner emission is recycled, not burned. |
| `proj` | Per horizon label, per scenario: see below. |

### `proj.<horizon>.<scenario>`

| Field | Meaning |
|---|---|
| `price` | Trading price at the horizon. |
| `price_chg_pct` | Its change from now. |
| `yield_pct` | Growth of one staked alpha from validator dividends. |
| `net_yield_pct` | The same valued in TAO: yield and price change together. |
| `tao_in` | TAO in the pool. |
| `tao_emission` | TAO the chain put into the pool over the horizon. |
| `chain_buy` | Of that, TAO spent buying alpha. |
| `emission_share` | Share of the TAO emission in the horizon's last block. |

## The CSV

`dtaostats.csv` has one row per subnet. Columns of the previous CSV that
this program computes keep their names: `sn` to `root_prop`, then
`yield_per_day%`, `yield_per_week%`, `yield_per_4week%`, `yield_per_year%`,
`price_drop_one_day%`, `price_drop_one_week%`, `price_drop_four_weeks%` and
`net_yield_per_4week%` from the first scenario, `miner_burn` in percent,
`est_yield_per_4week%` (the JSON's `yield_4wpct`) and `w2`. A projection
column is present only if a horizon of that length is configured. The
previous file's working columns (`TH` to `gain140000`) are not produced.

New columns follow: `trading_price`, `moving_price`, `emission_share`,
`tao_emission`, `chain_buy`, `burnpct`, `epoch_in`, `immune_blocks`,
`prune_rank`, `unfavorable_dereg`, then `price_`, `yield_` and
`net_yield_` for every horizon and scenario.
