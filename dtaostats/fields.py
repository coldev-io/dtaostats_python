"""Functions 1 and 14 of the module design (gpt-1 T1 e919e0768f31): the direct fields of the decoded
snapshot at H, and the derived fields of today's dtaostats.io, each by its MATRIX-r2b section D rule.

snapshot_fields reads and decodes nothing: it names the values reads.snapshot decoded. site_metrics is
pure arithmetic on one row's inputs in any one amount unit, so the parity tests can feed it the site's
own rows (tests/test_site.py, the capture at block 9,631,888).
"""

from .chain.etao import canonical_weights

# D06: the site's TH column is "3000", and TH0f = TH / tao_in, on 128 of 128 rows of both cached captures:
# 034850Z (block 9,631,583; its excerpt is tests/fixtures/dtaostats-io) and 044910Z (block 9,631,888,
# tests/fixtures/dtaostats-io-044910Z, asserted in tests/test_site.py). Its meaning is open.
SITE_TH = 3000

# Function 1: name -> the snapshot field (storage item) it is, unchanged (rao, or raw fixed-point bits).
# Parity counts are on the site capture of golden block 2 (tests/test_site.py); cites are v497 subtensor.
DIRECT = {
    "registered_at": "NetworkRegisteredAt",  # D13 lib.rs:2766; CSV max(this, 4,920,350) 128/128
    "mechanism": "SubnetMechanism",
    "tempo": "Tempo",
    "last_step": "LastMechansimStepBlock",
    "tao_in": "SubnetTAO",
    "alpha_in": "SubnetAlphaIn",
    "alpha_out": "SubnetAlphaOut",
    "alpha_burned": "AlphaAssets.AlphaBurned",
    "alpha_protocol": "SubnetProtocolAlpha",  # D14 lib.rs:2169; 128/128
    "quote": "Swap.SwapBalancer",  # D09 swap pallet/mod.rs:110, Perquintill parts of 10^18; w2 128/128
    "fee_rate": "Swap.FeeRate",
    "tao_reservoir": "Swap.BalancerTaoReservoir",
    "alpha_reservoir": "Swap.BalancerAlphaReservoir",
    "emission_enabled": "SubnetEmissionEnabled",
    "root_prop": "RootProp",  # U96F32 bits, the last hook write
    "moving_price": "SubnetMovingPrice",  # D12 lib.rs:2092, I96F32 bits; the page's m.price 128/128
    "miner_burned": "MinerBurned",  # D15 lib.rs:2822, U96F32 bits, written per epoch run_coinbase.rs:887-892
    "last_pool_tao": "SubnetTaoInEmission",
    "last_pool_alpha": "SubnetAlphaInEmission",
    "last_participant_alpha": "SubnetAlphaOutEmission",
    "last_chain_buy_tao": "SubnetExcessTao",
    "root_sell_tao": "SubnetRootSellTao",
    "pending_server": "PendingServerEmission",
    "pending_validator": "PendingValidatorEmission",
    "pending_root_alpha": "PendingRootAlphaDivs",
    "pending_owner": "PendingOwnerCut",
    "pending_gamma": "PendingGammaEmission",
}

# D00: fields whose formula is not known are null (JSON) / an empty cell (CSV), never a guessed number.
OPEN = (
    "stakef", "phi",  # D07 (TH0f = stakef + phi holds on the site, but neither term is known)
    "adebt",  # D08 (= alpha_in x phi, open while phi is)
    "X1", "X2", "abought", "underwater", "F",  # D10
    "gain", "gain100", "gain300", "gain1000", "gain3000", "gain10000", "gain30000", "gain140000",  # D06, D11
)


def not_started(snapshot):
    """Netuids with FirstEmissionBlockNumber None AND SubtokenEnabled false: no row, as on the site."""
    return sorted(netuid for netuid, values in snapshot.subnets.items()
                  if values["FirstEmissionBlockNumber"] is None and not values["SubtokenEnabled"])


def subnet_fields(values):
    """One subnet's direct fields at H: its decoded storage values under the names above, plus
    miner_slot = the miner slot of SubnetEmissionWeights in u64::MAX parts (the default vector when absent,
    a short vector zero-padded: subnets/emission_weights.rs:256,284-290)."""
    row = {name: values[field] for name, field in DIRECT.items()}
    weights = values["SubnetEmissionWeights"]
    row["miner_slot"] = (canonical_weights() if weights is None else (tuple(weights) + (0,) * 5)[:5])[4]
    return row


def snapshot_fields(snapshot):
    """Function 1: {netuid: subnet_fields} of the started non-root subnets at H, in netuid order.

    Root (netuid 0) is left out by its netuid, even when the caller's map holds it (its
    FirstEmissionBlockNumber is None but SubtokenEnabled is true, so not_started keeps it); the not-started
    subnets (not_started) are left out, as on the site. System.Events is not folded: the standard-library
    decoder cannot decode the event enum without the runtime metadata.
    """
    skip = set(not_started(snapshot))
    return {netuid: subnet_fields(values)
            for netuid, values in sorted(snapshot.subnets.items()) if netuid != 0 and netuid not in skip}


def _div(numerator, denominator):
    """A ratio as a float; 0.0 when it is undefined (an empty pool), so legacy keys stay numbers."""
    return numerator / denominator if denominator else 0.0


def site_metrics(*, tao_in, alpha_in, alpha_out, alpha_held, alpha_burned, alpha_protocol, weight,
                 registered_at, refund_block, miner_burned, miner_slot, unit=1):
    """Function 14: one row's derived fields, each by its MATRIX-r2b section D rule (D id in the comment).

    Amounts in one unit (rao, or TAO / alpha); `unit` is that unit per TAO, for the amount outputs.
    weight = (quote, scale): the pool's quote weight is quote / scale (w2). miner_burned and miner_slot
    are fractions 0..1. T = tao_in, A = alpha_in, Hd = alpha_held, P = alpha_protocol.

    Each output: its D id, its v497 cite where the chain defines it, and its parity count on the site capture
    of golden block 2 (rel 1e-9 on the site's own inputs unless stated; tests/test_site.py).
    """
    T, A, Hd, P = tao_in, alpha_in, alpha_held, alpha_protocol
    quote, scale = weight
    dump = A + Hd - P  # the pool's alpha once every holder but the protocol has sold
    price = _div(T, A)
    low_price = _div(T * A, dump**2)
    eq_price = _div(4 * T * A, (A + Hd) ** 2)
    # D04: the dissolve split (staking/remove_stake.rs:733-744): a subnet registered after
    # TaoInRefundDeploymentBlock shares the pot with the pool alpha (the site's 24 skull rows).
    regime_b = registered_at > refund_block
    liq_price = _div(T, A + Hd) if regime_b else _div(T, Hd)
    # D05: T - Hd x eq_price when eq_price > price (that is, A > Hd), else 0; with T, A > 0 it equals
    # T (A - Hd)^2 / (A + Hd)^2, computed here without the float cancellation.
    excess = T * (A - Hd) ** 2 if A > Hd else 0
    return {
        "price": price,  # T / A; 128/128
        # D09 swap pallet/balancer.rs:215-228 (price = (w1 / w2) y / x): price x (1 - w2) / w2; 128/128
        "trading_price": _div((scale - quote) * T, quote * A),
        "w2": quote / scale,  # D09: the quote weight
        "low_price": low_price,  # D02: tao_locked / (A + Hd - P); 128/128
        "eq_price": eq_price,  # D03: 4 T A / (A + Hd)^2; 128/128
        "alpha_ratio": _div(A, Hd),  # A / Hd; 128/128
        "tao_locked": _div(T * A, dump * unit),  # D01: T A / (A + Hd - P), NOT SubnetLocked; 128/128
        # D05 (remove_stake.rs:733-744): sign mask 128/128 (47 + 81 zeros), abs <= 2.5e-4 128/128
        "tao_dereg_excess": excess / ((A + Hd) ** 2 * unit) if excess else 0,
        "liq_price": liq_price,  # D04: 104/104 regime a + 24/24 regime b
        "dissolve_regime_b": regime_b,  # D04 / D13: the skull marker; the same 24 rows
        # D15 (SubnetEmissionWeights miner slot, run_coinbase.rs:380; MinerBurned): the subnet's own slot.
        # Today's fixed 0.41 x miner_burn / 100 fits 128/128; ours differs where the slot is not 0.41.
        "burnpct": miner_slot * miner_burned,
        "miner_burn": 100 * miner_burned,  # CSV miner_burn, percent
        "low_ratio_pct": _div(100 * low_price, price),  # D16: 4-decimal text 128/128
        "liq_ratio_pct": _div(100 * liq_price, price),  # D16: 4-decimal text 128/128
        "alpha_burned_pct": _div(100 * alpha_burned, alpha_out),  # D16: 4-decimal text 128/128
        "TH": SITE_TH,  # D06 site-fitted, kept: 128/128
        "TH0f": _div(SITE_TH * unit, T),  # D07 site-fitted, kept: TH / tao_in, 128/128
        **dict.fromkeys(OPEN),  # D06-D08, D10, D11: OPEN (D00)
    }
