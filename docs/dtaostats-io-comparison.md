# Accuracy against dtaostats.io

Both outputs are computed from the same block, 9630140, and cover 128
subnets. The reference is the fixture
`tests/fixtures/dtaostats_io_9630140.json`, and `tests/test_golden.py`
checks the rows.

| key | agreement | why it differs |
| --- | --- | --- |
| `price`, `trading_price`, `tao_in`, `alpha_in`, `alpha_protocol` | exact | |
| `liq_price` | ≤ 4e-15 relative | |
| `tao_dereg_excess` | ≤ 0.01 τ on the 104 subnets with the old dissolution rule | under the alpha_in-diluted rule, buying always lowers the payout per alpha, so we report 0 |
| `alpha_out` | exact on 63 | the original adds a fixed amount per netuid (17,473 α on 1-64). We report `SubnetAlphaOut` as stored; the chain applied its own per-netuid fix (`migrate_fix_rao_alpha_out_accounting.rs`, lines 106-125) |
| `alpha_burned` | median 1.3 % | follows from `alpha_out`, plus pending alpha counted as held |
| `root_prop` | median 5e-4 | ours is the chain's `RootProp`; the original derives it from its offset alpha_out |
| `alpha_held`, `alpha_ratio` | median 8e-5; exact with `--alpha-held staked-only` | pending alpha |
| `tao_locked`, `low_price`, `eq_price` | median 4e-5 to 8e-5 | pending alpha |
| takeover block | ≤ 7e-10 | `F`, `gain*` not reproduced ([takeover-columns.md](takeover-columns.md)) |
| `miner_burn` | equal on 123 | we use the `MinerBurned` that drives emission |
| `burnpct` | equal on 68 | the original uses a fixed 41 % miner share |
| `yield_per_day%` | median 6.2 % lower; with `--yield-base all-staked`, median 0.9996 and 92/128 within 1 % | the base is the validator take and the dividend-earning stake. Against the dividends the chain actually paid, ours / paid = 1.003 (median) |
| `price_drop_*`, `*_yield_*` | median 31 % (4w drop) | the old simulation predates miner-burn scaling, the gate, the V0·rp root share, gamma and chain buys |
| root selling, burned | 0.1170 vs 0.117, 0.073 vs 0.085 τ/block | fixed 41 % miner share in the original |
