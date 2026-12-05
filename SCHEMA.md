# Output schema (dtaostats.json / dtaostats.csv)

Document per block. `spec_version` and `schema` let Part 1 branch on format. Legacy keys are kept
for backward compatibility (owner: "bw compatibility helps"); new runtime-aware keys are the ones
the current dtaostats lacks, which is the point of the rebuild (it ignores the gate, chain buys,
eTAO and gamma).

Top level: `time` (unix), `block`, `spec_version` (498), `schema` (2), then one `sn<netuid>` object.

Per-subnet (TAO-denominated unless noted):
| key | source | exact? |
|---|---|---|
| `price`, `trading_price` | spot = balancer `calculate_price` on live reserves+weight | exact (0.00000% vs dtaostats) |
| `moving_price` | SubnetMovingPrice (I96F32) | exact  -  **new** (neither current file has it) |
| `tao_in` | SubnetTAO reserve | exact |
| `alpha_in` | SubnetAlphaIn reserve | exact |
| `alpha_out` | SubnetAlphaOut | exact |
| `root_prop` | root_proportion = root_tao.TaoWeight/(.+alpha_issuance) | exact |
| `burnpct` | (burn+recycle) emission-weight slots | exact |
| `mechanism`, `eligible` | SubnetMechanism, in subnets_to_emit_to | exact |
| `tao_in_emission`, `alpha_in_emission`, `alpha_out_emission` | this block's coinbase injection (verified 0 rao) | exact  -  **new** |
| `chain_buy` | SubnetExcessTao = protocol buy-back TAO this block | exact  -  **new** |
| `yield_1dpct/1wpct/4wpct` | alpha_out growth, holders-hold scenario (root selling on per chain) | projected (float64) |
| `est_yield_1dpct/1wpct/4wpct` | same, miners-sell scenario (miners sell emission on the pool) | projected (float64) |
| `price_1d/1w/4w`, `est_price_1d/1w/4w` | projected spot per horizon, hold vs miners-sell | projected (float64) |

Exact fields come from the integer engine (0-rao vs chain, SPEC.md). Projected fields come from the
fast float64 forecast (simulate_fast.py), which tracks the exact engine to ~1e-10 relative over a day
(devtools/compare_fast.py). Two yield extremes are reported like the current dtaostats: holders-hold (`yield_*`) and miners-sell
(`est_yield_*`); root selling follows the chain's rule in both. The forecast is the no-trading counterfactual with the actors model
(docs/ACTORS.md): oracle held, MinerBurned frozen, root claims by chain flag, registrations off.
