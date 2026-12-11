# Forecast against the native runtime

The native backend (`dtaostats_native`) produces the same 28-day forecast by
executing the v497 runtime itself on empty blocks. Its output at block
9631100 is the reference here: everything this backend models by hand
(coinbase, epochs, basket flush, price checks) the native one gets from the
runtime.

## Method

Both backends start from block 9631100. This backend ran with
`--block 9631100 --json-extras` on the archive endpoint. Then, per key and
over the 128 subnets both list:

* the median and the 10th-90th percentiles of native / this backend;
* how many subnets agree within 5 % (relative to the native value).

The comparison script is the native project's `compare_forecast.py`:
`python3 compare_forecast.py native-28d.json dtaostats.json key1,key2,...`.

## Results

| key | fb01466 (round 2) | 0c19b22 (round 3) | now |
| --- | --- | --- | --- |
| `price_drop_one_day` | 0.758 (0.73-1.07), 24/128 | 0.842 (0.80-1.05), 32/128 | 1.030 (0.98-1.06), 87/128 |
| `price_drop_one_week` | 0.907 (0.89-1.03), 37/128 | 0.991 (0.97-1.00), 118/128 | 0.989 (0.97-1.00), 118/128 |
| `price_drop_four_weeks` | 0.882 (0.85-1.02), 40/128 | 0.948 (0.92-1.02), 57/128 | 0.947 (0.92-1.02), 57/128 |
| `yield_per_day` | 1.000 (0.99-1.00), 120/128 | 1.000 (0.99-1.00), 120/128 | 1.000 (1.00-1.00), 123/128 |
| `yield_per_4week` | 0.990 (0.86-1.00), 100/128 | 0.990 (0.86-1.00), 100/128 | 1.000 (0.99-1.00), 120/128 |
| `net_yield_per_4week` | 1.011 (0.83-1.26), 65/128 | 1.004 (0.92-1.08), 92/128 | 1.007 (0.90-1.10), 85/128 |
| `est_yield_per_4week` | 1.006 (0.70-1.36), 43/128 | 1.008 (0.69-1.39), 41/128 | 1.001 (0.96-1.11), 98/128 |

`locked_increase_per_block`: native −0.0282 τ, this backend −0.0272 τ.

## What closed the gaps

* **1-day drop (0.842 → 1.03).** Root dividends are flushed per validator
  basket, each validator's queue in one deposit, gated by both of the mint's
  price checks: the 2 % gross budget over the batch's credits and the 0.1 %
  NAV budget for holdings outside the band. A crashing subnet then holds back
  the dividends of every basket that owns it, not only its own. This needs
  each basket's holdings, which are read from the escrow account's stake
  (see [root-dividends.md](root-dividends.md)).
* **4-week yields of young subnets (sn130 65 % → 28 %, native 28 %).** The
  stake that nominator dividends are shared over also grows by the root take
  staked to validators and by the owner cut when the owner hotkey validates.
* **`est_yield_per_4week` (41 → 98 of 128 within 5 %).** Miners sell what an
  epoch pays them, at the epoch. This comparison used `--miner-sell own-hotkey`
  (only the incentive that lands on their own hotkey), as the native run does;
  on sn58 and sn120 all incentive is autostaked to another hotkey, and on sn99
  half goes to the owner's hotkey. The default is now `all`. A subnet whose epoch
  pays no incentive gives the miner slot to its validators
  (`run_coinbase.rs::drain_pending`).

## What remains

* **Null-consensus subnets** (`SubnetEpochConsensus` = 1: sn24, 37, 42, 57,
  58, 116, 120). The native yield is measured as share-value growth, and on
  these subnets `try_credit_sole_member` credits the sole staker without
  minting shares. That shows up as yield there: sn58 14.6 % against 4.8 %
  here. This comes from how the native side measures yield. No nominator
  receives that yield.
* **4-week drop (0.947).** This backend's 28-day drop is about 5 % higher.
  This is not explained yet. In the native trace the basket queue keeps
  growing (2,258 → 7,773 α in 6 hours), so a growing share of root
  dividends is never sold within the month. A queue that grows like that is
  a candidate cause; it has not been measured over 28 days.
* **`net_yield_per_4week`.** It is close to zero on many subnets, so the
  5 % band is tight. The median ratio is 1.007.
