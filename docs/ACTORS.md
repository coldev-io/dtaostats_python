# Forecast actors model

The owner's directive: *"exclude trading but otherwise the chain and associated actors behave
normally... explain such issues and the trade-off when selecting a solution."* This file lists every
non-trading behaviour the forecast keeps alive, the approach chosen, the alternatives, and the
effect. Each is a parameter in `dtaostats/actors.py`.

The forecast advances the **verified** per-block coinbase (balancer injection, chain buys, emission
gate, root-proportion cap, moving-price EMA  -  each reproduced to 0 rao against the chain, see
SPEC.md). Over a horizon it is the no-trading counterfactual that dtaostats reports yields from.

| Behaviour | Choice (default) | Why / trade-off | Effect if ignored (void) |
|---|---|---|---|
| **User trading** (stake/unstake swaps) | **Excluded** | This is the metric's definition  -  "yield if the chain ran for N weeks without alpha trading". Reserves move only via the coinbase. | n/a (excluding it is the point) |
| **TAO/USD oracle** | **Held at last price** (`oracle_hold`) | Gamma emission mints each epoch at the oracle price; the live feed arrives in an extrinsic every ~25 blocks. In a void the feed ages and gamma minting stops after ~300 blocks. Holding the last price keeps gamma alive. Its pool round-trip (sell subnet alpha -> buy target alpha) is modelled as net-neutral on reserves  -  a documented simplification; the per-epoch gamma volume is a small fraction of alpha_out. | Gamma stops; owner/gamma recipients under-credited; alpha_out split drifts |
| **Validator weight-setting** | **Held -> `MinerBurned` frozen** (`freeze_miner_burn`) | Without validators re-committing weights, each epoch reads stale/empty weights and the withheld-miner proportion (`MinerBurned`) decays toward 0, which silently inflates the miner emission share and the price path. Freezing `MinerBurned` at its last on-chain value per subnet is equivalent, for aggregates, to validators holding their last weights. | Miner share inflates; emission gate reweight (1-MinerBurned) wrong; prices drift high |
| **Root-dividend claims** | **Follow chain `root_sell_flag`** (`root_claims='chain_flag'`) | Root alpha accrues or recycles by the live rule (sum eligible EMA prices > 1.0 -> accrue/sellable; else recycle). We force no extra claims. `'hold'`/`'all'` are available to bound the sell-pressure sensitivity. | Over- or under-states root sell pressure on the 4-week horizon |
| **Subnet registrations** | **Off** (`registrations`) | A registration burn comes bundled with trades that take TAO back out; modelling only the burn side made the backtested price path worse (owner's measurement). Off by default; an opt-in actor can be added for sensitivity. | Burn-only distortion; prices too low |
| **Emission split vector** | **Held** (`freeze_emission_weights`) | Owners change the `[burn,recycle,owner,validator,miner]` vector at most ~weekly, so it is constant over a 1d-4w horizon. | Spurious split changes |

## Known approximations (first-order, documented)
- **Epoch-internal distribution** (per-hotkey dividends, parent/child, collateral) does not change
  subnet aggregates (reserves, issuance, price), so the forecast applies the epoch's **aggregate**
  recycle/burn (recycle slot, un-sold root alpha, withheld-miner) and skips the per-hotkey split.
- **Gamma pool impact** treated net-neutral (see oracle row).
- **Non-emit mech-1 subnets** keep their moving-price EMA but receive no emission (correct: they are
  outside `subnets_to_emit_to`).

Validation: the stateful one-block `simulate.step()` reproduces the chain's recorded
SubnetTaoInEmission / AlphaInEmission / AlphaOutEmission / ExcessTao / MovingPrice (see
`devtools/verify_step.py`), so the forecast's per-block engine is the chain's own, iterated.
