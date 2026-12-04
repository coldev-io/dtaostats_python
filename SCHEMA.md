# Output schema

The data contract of `dtaostats.json` and `dtaostats.csv`. The frontend and
the native backend use the same names.

Rules:

* **Names.** A CSV column has the same name as its JSON key. The exception is
  a column of the original CSV that is a percentage: it keeps the original
  name, which is the key plus `%` (`yield_per_day%` = `yield_per_day`), and
  holds the same number. Three original ratio columns exist only in the CSV:
  `low_price/price%`, `alpha_burned%`, `liq_price/price%`. Three original
  columns are renamed: `alpha_in/alpha_held` = `alpha_ratio`,
  `w2` = `balancer_weight_tao`, `sn` = the netuid.
* **JSON.** Per subnet the default JSON has the **core** keys (C below). The
  others (X) are added with `--json-extras` (env `DTAOSTATS_JSON_EXTRAS=1`).
  The CSV always has every key.
* **Units.**
  * τ: TAO.
  * α: alpha of that subnet, not rao.
  * τ/α: a price.
  * %: a percentage, 0-100.
  * fraction: 0-1.
  * block: a block number.
  * bool: true/false (`True`/`False` in the CSV).
* **Complete.** Every subnet has every key. A forecast key is always a
  finite number; a document that would break this is not written
  (`output.check_complete`). Any other key is `null` in the JSON (an empty
  cell in the CSV) only when its value does not exist. On the live chain
  only two keys are ever null: `dereg_rank` (immune, so not eligible for
  deregistration) and `takeover_tao` (the pool holds less alpha than the
  takeover needs). In principle, `alpha_ratio` is null when nothing is held,
  and `yield_per_year` when no stake earned dividends at the last epoch.
  The CSV ratio columns are empty when their denominator is 0.
* **One block.** All keys of a document come from the block in `block`,
  and the forecast too: `meta.forecast_block` = `block`. Only
  `--forecast-every N` > 1 reuses an earlier block's forecast, and then
  `meta.forecast_block` says which. The CSV's last column, `block`, equals
  the JSON's `block`. Both files are replaced together, CSV first.
* **Simulated values.** They are rounded to 7 significant digits in the JSON.
* **Horizons.** The forecast keys below are for the default `--horizons
  1d,7d,28d`. The keys for another horizon are named after its label:
  `yield_per_<h>`, `price_drop_<h>`, and for the longest one
  `net_yield_per_<h>`, `est_yield_per_<h>`, `price_drop_<h>_no_root_sell`
  and `net_yield_per_<h>_no_root_sell`. Examples: `yield_per_3d`,
  `price_drop_12h`. These keys are core, and their CSV columns are named
  `<key>%`. `yield_4wpct` is present only when 28d is one of the horizons.
* x = `SubnetAlphaIn`, y = `SubnetTAO`, w = TAO weight of the balancer pool.
  "Held" is staked + protocol + pending alpha (DESIGN.md, "Metrics").

## Top level

| key | unit | meaning |
| --- | --- | --- |
| `time` | unix s | block timestamp (`Timestamp.Now`) |
| `block` | block | block the data was read at |
| `emission_per_block` | τ | TAO block emission, `get_block_emission_for_issuance(TotalIssuance)` |
| `emission_per_day` | τ | the same × 7200 |
| `tao_injected_per_block` | τ | Σ `SubnetTaoInEmission` |
| `chain_buy_per_block` | τ | Σ `SubnetExcessTao`: TAO the chain spent buying alpha back this block |
| `root_selling_per_block` | τ | spot value of one block of root alpha dividends, before the validator take |
| `root_claims_sold_last_block` | τ | Σ `SubnetRootSellTao`: root claims actually sold in this block |
| `burned_per_block` | τ | spot value of the alpha emission that reaches nobody |
| `alpha_burned_total` | α (mixed subnets) | Σ `alpha_burned` |
| `locked_increase_per_block` | τ | change of Σ `tao_locked` up to the shortest horizon, per block |
| `dereg_next` | netuid | the subnet `get_network_to_prune` would pick now. It may not be listed: subnets appear only after their first emission |
| `meta` | object | generator, `block_hash`, `spec_version`, `simulation_step_blocks` (`--step`), `simulation_steps` (`[{to_block, step}]`: the step used up to each horizon), `horizons`, `forecast_block` (block of the state the forecast keys were simulated from), `choices`, `settings` (every setting of the run, node URLs as scheme://host:port), `json_extras`, `subnets`, `emission_gate_bar`, `root_tao`, `tao_weight`, `tao_issuance` |
| `sn<N>` | object | per subnet, below |

## Per subnet

### Keys of the original JSON

| key | JSON | unit | definition (source) |
| --- | --- | --- | --- |
| `price` | C | τ/α | y / x |
| `trading_price` | C | τ/α | balancer spot (w1/w2)·y/x (`balancer.rs::calculate_price`) |
| `low_price` | C | τ/α | spot after every holder sold, protocol alpha excluded |
| `tao_in` | C | τ | `SubnetTAO` |
| `alpha_in` | C | α | `SubnetAlphaIn` |
| `alpha_out` | C | α | `SubnetAlphaOut` |
| `alpha_held` | C | α | staked + protocol + pending (`--alpha-held`) |
| `alpha_burned` | C | α | alpha_out − alpha_held (`--alpha-burned`) |
| `alpha_ratio` | C | ratio | alpha_in / alpha_held. CSV: `alpha_in/alpha_held` |
| `tao_locked` | C | τ | TAO left in the pool after every holder sold (protocol alpha excluded) |
| `tao_dereg_excess` | C | τ | profit of buying up to the liquidation price and then dissolving; 0 where the dissolution also counts alpha_in |
| `liq_price` | C | τ/α | y / dissolution base (`remove_stake.rs::destroy_alpha_in_out_stakes`) |
| `root_prop` | C | fraction | `RootProp` |
| `yield_4wpct` | C | % | = `est_yield_per_4week` (as in the original) |
| `burnpct` | C | fraction | share of alpha emission that reaches nobody: burn + recycle + miner share · `MinerBurned` |

### Columns of the original CSV

| key | CSV column | JSON | unit | definition |
| --- | --- | --- | --- | --- |
| `registered_at` | same | C | block | `NetworkRegisteredAt` |
| `eq_price` | same | C | τ/α | spot where spot = liquidation price |
| `alpha_protocol` | same | C | α | `SubnetProtocolAlpha` (chain-bought, part of held, never sold) |
| `yield_per_day` | `yield_per_day%` | C | % | simulated growth of a nominator's alpha stake after 1 day |
| `yield_per_week` | `yield_per_week%` | C | % | … after 7 days |
| `yield_per_4week` | `yield_per_4week%` | C | % | … after 28 days |
| `yield_per_year` | `yield_per_year%` | C | % | linear: per-block dividend · 7200 · 365.25 / dividend stake |
| `price_drop_one_day` | `price_drop_one_day%` | C | % | 1 − simulated spot / spot after 1 day, root dividends claimed and sold (`--root-sell`) |
| `price_drop_one_week` | `price_drop_one_week%` | C | % | … after 7 days |
| `price_drop_four_weeks` | `price_drop_four_weeks%` | C | % | … after 28 days |
| `net_yield_per_4week` | `net_yield_per_4week%` | C | % | (1 + 4w yield)(1 − 4w drop) − 1 |
| `miner_burn` | same | C | % | 100 · `MinerBurned` |
| `est_yield_per_4week` | `est_yield_per_4week%` | C | % | the same with miners also selling their incentive (`--miner-sell`: by default what lands on their own hotkey) |
| `TH` | same | X | τ | takeover budget (`--takeover-tao`) |
| `TH0f` | same | X | fraction | TH / tao_in |
| `balancer_weight_tao` | `w2` | X | fraction | w, `Swap.SwapBalancer` |
| `X1`, `X2` | same | X | ratio | takeover intermediates (docs/takeover-columns.md) |
| `stakef` | same | X | fraction | TH0f − phi |
| `phi` | same | X | fraction | min(0.05, TH0f) |
| `adebt` | same | X | α | phi · alpha_in |
| `abought` | same | X | α | alpha bought back by the chain with the budget |
| `underwater` | same | C | bool | abought < adebt |
| (CSV only) | `low_price/price%` | – | % | 100 · low_price / price |
| (CSV only) | `alpha_burned%` | – | % | 100 · alpha_burned / alpha_out |
| (CSV only) | `liq_price/price%` | – | % | 100 · liq_price / price |

The original's `F`, `gain` and `gain<N>` are not emitted (DESIGN.md).

### Additions

| key | JSON | unit | definition (source) |
| --- | --- | --- | --- |
| `moving_price` | C | τ/α | `SubnetMovingPrice`: orders deregistration and splits TAO emission |
| `dereg_rank` | C | rank | 1 = next to be deregistered (`get_network_to_prune`); null while immune |
| `immune` | C | bool | registered less than `NetworkImmunityPeriod` ago |
| `dereg_unfavorable` | C | bool | dissolution also counts alpha_in (registered after `TaoInRefundDeploymentBlock`) |
| `price_drop_four_weeks_no_root_sell` | C | % | 28-day drop with root dividends left in the baskets. CSV: `…%` |
| `net_yield_per_4week_no_root_sell` | C | % | net 4-week yield of that run. CSV: `…%` |
| `takeover_possible` | C | bool | subnet older than `ONE_YEAR` (`lock.rs`) |
| `immune_days_left` | X | days | days until immunity ends (0 when not immune) |
| `age_days` | X | days | days since registration |
| `owner_lock_refund` | X | bool | registered before `NetworkRegistrationStartBlock`: the lock is refunded on dissolution |
| `takeover_alpha` | X | α | 18 % of (alpha_out − protocol − `AlphaBurned`) |
| `takeover_tao` | X | τ | TAO to buy `takeover_alpha` from the pool now |
| `alpha_staked` | X | α | `TotalAlphaStaked` |
| `alpha_pending` | X | α | emitted, not yet staked: `Pending*` maps, `PendingBasketDeposits`, `UnconvertedGammaEmission` |
| `alpha_burned_counter` | X | α | `AlphaAssets.AlphaBurned` |
| `tao_emission` | X | τ | this block's TAO emission to the subnet (`SubnetTaoInEmission` + `SubnetExcessTao`) |
| `tao_in_emission` | X | τ | its part injected into the pool |
| `chain_buy_tao` | X | τ | its part spent on a chain buy (`SubnetExcessTao`) |
| `alpha_emission` | X | α | alpha emission per block |
| `alpha_in_emission` | X | α | `SubnetAlphaInEmission`: alpha injected into the pool per block |
| `burn_share`, `recycle_share`, `owner_share`, `validator_share`, `miner_share` | X | fraction | the eTAO emission weight vector `SubnetEmissionWeights` |
| `gamma_share` | X | fraction | Σ `SubnetGammaEmission` |
| `gamma_targets` | X | string | `netuid:fraction` pairs, space-separated |
| `root_share` | X | fraction | share of alpha emission paid to root: min(V, V0 · root_prop) |
| `dividend_stake` | X | α | alpha staked on the hotkeys that earned dividends at the last epoch |
| `validator_take` | X | fraction | dividend-weighted `Delegates` take of those hotkeys |
| `emitting` | X | bool | in `get_subnets_to_emit_to` |
| `owner` | X | string | `SubnetOwner`, SS58 |
