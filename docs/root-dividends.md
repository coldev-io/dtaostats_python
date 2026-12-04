# Root dividends: from accrual to sale

The original page modelled root dividends as sold every block. In v497 the
chain sells nothing on its own. A root dividend passes through these stages
before anyone can sell it. Paths are relative to subtensor v497 `pallets/`.

1. **Accrual.** Every block, the root part of the validator slot,
   min(V, V0·root_prop), is added to `PendingRootAlphaDivs`
   (`subtensor/src/coinbase/run_coinbase.rs::emit_to_subnets`). If the sum
   of EMA prices is ≤ 1 it is recycled instead
   (`get_network_root_sell_flag`).
2. **Epoch.** At the subnet's epoch (every `Tempo` blocks after
   `LastEpochBlock`, `drain_pending`), the pending amount is split over root
   validators. Each validator's take is staked to the validator itself and
   stays held. The rest is queued in `PendingBasketDeposits`
   (`distribute_dividends_and_incentives`, `enqueue_root_dividend`).
   The simulation takes the take per subnet from the last epoch: it compares
   `RootAlphaDividendsPerSubnet` (after take) with the `Delegates` take. The
   median is about 9 %. New credits are split over validators in the same
   proportions as at the last epoch.
3. **Basket flush.** Each block, the flush deposits one validator's whole
   queue, round-robin over the queued hotkeys
   (`staking/basket_flush.rs::flush_pending_basket_deposits_block`, cursor
   `PendingBasketFlushCursor`, at most 256 rows). A queue is therefore
   visited once every hotkeys + 1 blocks: 62 blocks at block 9631100, with
   2,303 α queued over 61 hotkeys. The simulation deposits a share
   step / (hotkeys + 1) of every admitted queue per step.
4. **Price checks.** `ensure_basket_dividend_price_impact` values each credit
   at spot and references it at the fast EMA (`SubnetFastMovingPrice`,
   half-life 600 blocks; `basket_dividend_reference_value`). It refuses the
   whole batch, which then stays queued, in either case:
   * the gross error of the credits exceeds 2 % of their reference value
     (`BASKET_DIVIDEND_MINT_IMPACT_BPS`);
   * holdings whose spot is outside ±2 % of their EMA
     (`BASKET_DIVIDEND_REFERENCE_BAND_BPS`) move the basket's NAV by more
     than 0.1 % (`BASKET_DIVIDEND_PRICE_IMPACT_BPS`).

   A third check caps the combined effect on the mint ratio at 2 %. It is
   not modelled separately, because it binds only when the other two nearly
   do.

   A basket that holds a crashing subnet therefore takes no dividends at all
   until that subnet's EMA catches up, so the selling pressure limits itself.
   The simulation applies both checks to every validator's queue at every
   step (`chain.py::basket_admits`).
5. **Claim.** Deposits become stake of the escrow account
   (`PalletId(*b"subtensr").into_sub_account_truncating(b"beta/esc")`) on
   the validator's hotkey. Root stakers claim and sell basket alpha
   (`staking/claim_root.rs`). `--root-sell` is the share of what reaches the
   baskets that is assumed claimed and sold: 1 by default (the original's
   meaning), 0 for the `_no_root_sell` columns. A partial fraction leaves
   the unsold part in the basket, where it counts towards the NAV check.

## Reading the baskets

Each basket's holdings are the escrow account's stake on the validator's
hotkey per subnet, root slot included. Stake is share-based:

    stake = AlphaV2[(hotkey, escrow, netuid)] / TotalHotkeySharesV2[(hotkey, netuid)]
            · TotalHotkeyAlpha[(hotkey, netuid)]

`AlphaV2` and `TotalHotkeySharesV2` are `SafeFloat { mantissa: u128,
exponent: i64 }` = mantissa · 10^exponent. With
`LegacyAlphaCompatibility` false, only the V2 maps are used. At block
9631100 the 60 baskets held 43,959 τ of value, 3.1 % of it in the root
slot.

## Checks

* The native runtime's 6-hour trace from block 9631100 sells 71 % of the
  root dividends that accrued. Its baskets received about 73 % of the alpha
  drained at the epochs. The rest stays queued, and the queue grows from
  2,258 to 7,773 α.
* Against the native 28-day forecast, the 1-day drop moved from a median
  ratio of 0.842 (per-subnet check, Little's-law drain) to 1.03 with the
  per-basket model ([native-comparison.md](native-comparison.md)).

Earlier versions of this backend sold every root dividend at accrual, take
included.
