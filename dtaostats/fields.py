"""The direct fields of the decoded snapshot at H, and the derived fields of today's dtaostats.io, each by the
formula the site's own rows fit.

snapshot_fields reads and decodes nothing: it names the values reads.snapshot decoded. site_metrics is
pure arithmetic on one row's inputs in any one amount unit, so the parity tests can feed it the site's
own rows (tests/test_site.py, the capture at block 9,631,888). The legacy inputs that the modelling choices
pick (alpha_held, alpha_burned, root_prop, the miner share; dtaostats.choices) are made here too.
"""

from .chain.etao import canonical_weights
from .chain.fixed import U64_MAX, udiv

# The site's TH column is "3000", and TH0f = TH / tao_in, on 128 of 128 rows of both cached captures:
# 034850Z (block 9,631,583; its excerpt is tests/fixtures/dtaostats-io) and 044910Z (block 9,631,888,
# tests/fixtures/dtaostats-io-044910Z, asserted in tests/test_site.py). Its meaning is open.
SITE_TH = 3000
# The site's burnpct is 0.41 x MinerBurned on 128 of 128 rows (tests/test_site.py): a fixed miner share, where the
# chain pays each subnet's own miner slot of SubnetEmissionWeights (run_coinbase.rs:380).
SITE_MINER_SHARE = 0.41

# name -> the snapshot field (storage item) it is, unchanged (rao, or raw fixed-point bits).
# Parity counts are on the site capture of golden block 2 (tests/test_site.py); cites are v497 subtensor.
DIRECT = {
    "registered_at": "NetworkRegisteredAt",  # lib.rs:2766; CSV max(this, 4,920,350) 128/128
    "mechanism": "SubnetMechanism",
    "tempo": "Tempo",
    "last_step": "LastMechansimStepBlock",
    "tao_in": "SubnetTAO",
    "alpha_in": "SubnetAlphaIn",
    "alpha_out": "SubnetAlphaOut",
    "alpha_burned": "AlphaAssets.AlphaBurned",
    "alpha_protocol": "SubnetProtocolAlpha",  # lib.rs:2169; 128/128
    "alpha_staked": "TotalAlphaStaked",  # lib.rs:2259-2262; + alpha_protocol = the site's alpha_held 128/128
    "quote": "Swap.SwapBalancer",  # swap pallet/mod.rs:110, Perquintill parts of 10^18; w2 128/128
    "fee_rate": "Swap.FeeRate",
    "tao_reservoir": "Swap.BalancerTaoReservoir",
    "alpha_reservoir": "Swap.BalancerAlphaReservoir",
    "emission_enabled": "SubnetEmissionEnabled",
    "root_prop": "RootProp",  # U96F32 bits, the last hook write
    "moving_price": "SubnetMovingPrice",  # lib.rs:2092, I96F32 bits; the page's m.price 128/128
    "miner_burned": "MinerBurned",  # lib.rs:2822, U96F32 bits, written per epoch run_coinbase.rs:887-892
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
    "epoch_consensus": "SubnetEpochConsensus",  # lib.rs:654-661, 3090: "Yuma" (the default) or "Null"
}
# The two items read last: a caller's map without them reads their storage defaults.
LATE_DEFAULTS = {"TotalAlphaStaked": 0, "SubnetEpochConsensus": "Yuma"}

# Fields whose formula is not known are null (JSON) / an empty cell (CSV), never a guessed number.
# No known formula: F does not match the site yet, and the site's gain = tao_in x (1 - F), so the gains wait for F
OPEN = (
    "F", "gain", "gain100", "gain300", "gain1000", "gain3000", "gain10000", "gain30000", "gain140000",
)
# The site's trade model of a TH-TAO position, the CSV columns stakef .. underwater: closed forms that fit the capture
# of golden block 2 on 128 of 128 rows (tests/test_site.py). SITE_PHI caps phi, the debt share.
SITE_PHI = 0.05
TRADE = ("stakef", "phi", "adebt", "X1", "X2", "abought", "underwater")
WEIGHT = "balancer weight w2 not in (0, 1)"


def not_started(snapshot):
    """Netuids with FirstEmissionBlockNumber None AND SubtokenEnabled false: no row, as on the site."""
    return sorted(netuid for netuid, values in snapshot.subnets.items()
                  if values["FirstEmissionBlockNumber"] is None and not values["SubtokenEnabled"])


def subnet_fields(values):
    """One subnet's direct fields at H: its decoded storage values under the names above, plus
    miner_slot = the miner slot of SubnetEmissionWeights in u64::MAX parts (the default vector when absent,
    a short vector zero-padded: subnets/emission_weights.rs:256,284-290)."""
    row = {name: values[field] if field not in LATE_DEFAULTS else values.get(field, LATE_DEFAULTS[field])
           for name, field in DIRECT.items()}
    weights = values["SubnetEmissionWeights"]
    row["miner_slot"] = (canonical_weights() if weights is None else (tuple(weights) + (0,) * 5)[:5])[4]
    return row


def snapshot_fields(snapshot):
    """{netuid: subnet_fields} of the started non-root subnets at H, in netuid order.

    Root (netuid 0) is left out by its netuid, even when the caller's map holds it (its
    FirstEmissionBlockNumber is None but SubtokenEnabled is true, so not_started keeps it); the not-started
    subnets (not_started) are left out, as on the site. System.Events is not folded: the standard-library
    decoder cannot decode the event enum without the runtime metadata.
    """
    skip = set(not_started(snapshot))
    return {netuid: subnet_fields(values)
            for netuid, values in sorted(snapshot.subnets.items()) if netuid != 0 and netuid not in skip}


# The two undefined causes that are not a plain zero test: the pool's alpha once every holder but the protocol has
# sold, and a negative alpha_held. With ALPHA_HELD=unburned, alpha_held = SubnetAlphaOut - AlphaAssets.AlphaBurned,
# two counters v497 keeps apart and never compares: burn_subnet_alpha adds to AlphaBurned and leaves SubnetAlphaOut
# (coinbase/alpha.rs:52-58), recycle_subnet_alpha cuts SubnetAlphaOut and leaves AlphaBurned (:39-49), a migration
# adds past burns (migrate_backfill_historical_alpha_burned.rs:182). Nothing keeps AlphaBurned <= SubnetAlphaOut.
DUMP = "alpha_in + alpha_held - alpha_protocol <= 0"
HELD = "alpha_held < 0"
# alpha_held itself (the writer's legacy alpha_held and observed alpha_held_rao) and every output that uses it
USES_HELD = ("alpha_held", "low_price", "tao_locked", "eq_price", "alpha_ratio", "tao_dereg_excess", "liq_price",
             "low_ratio_pct", "liq_ratio_pct")

# The observed yields: the validator alpha a that the block-start hook of H+1 adds to PendingValidatorEmission (after
# root's share, the validator take included; writer.emission_terms) over the staked alpha base S0 at H (yield_base).
PENDING = ("pending_owner", "pending_server", "pending_gamma", "pending_validator", "pending_root_alpha")
BASE = "yield base S0 <= 0"
BLOCKS_PER_DAY = 7200
YIELDS = (  # (key, days as numerator / denominator): a day, a week, 4 weeks, a year of 365.25 days
    ("yield_per_day", 1, 1), ("yield_per_week", 7, 1), ("yield_per_4week", 28, 1), ("yield_per_year", 1461, 4))


def yield_base(row, gamma_arrears):
    """S0, alpha rao: SubnetAlphaOut - SubnetProtocolAlpha - AlphaAssets.AlphaBurned - the five pending emissions
    (PendingOwnerCut, PendingServerEmission, PendingGammaEmission, PendingValidatorEmission, PendingRootAlphaDivs) -
    gamma_arrears (the subnet's UnconvertedGammaEmission summed over its targets), all at H. That is the alpha staked
    at H: the outstanding alpha without the protocol's, the burned, and what the chain has minted but not yet paid
    out. row = subnet_fields."""
    return (row["alpha_out"] - row["alpha_protocol"] - row["alpha_burned"] - sum(row[key] for key in PENDING)
            - gamma_arrears)


def observed_yields(validator_alpha, base):
    """({key: percent or None}, {key: cause}) of the four yields: 100 x 7200 x a / S0 a day, and 7, 28 and 365.25
    times that, each one exact integer ratio rounded once to a float. S0 <= 0: all four undefined (None)."""
    if base <= 0:
        return dict.fromkeys(key for key, *_ in YIELDS), dict.fromkeys((key for key, *_ in YIELDS), BASE)
    return {key: 100 * BLOCKS_PER_DAY * days * validator_alpha / (parts * base) for key, days, parts in YIELDS}, {}


# The drain note: one fixed text, on the rows whose SubnetEpochConsensus is Null, written the same by every program
# that writes these files. Under Null consensus, when no UID holds stake the epoch pays the validator share to the
# miners.
DRAIN_NOTE = "null consensus: if no UID holds stake, this drain goes to miners, not validators"


def drain_note(row):
    """DRAIN_NOTE on a subnet whose SubnetEpochConsensus is Null; None (JSON null, an empty CSV cell) otherwise. A
    missing value reads as the storage default, Yuma."""
    return DRAIN_NOTE if row["epoch_consensus"] == "Null" else None


# The site's alpha_out adds a fixed amount by netuid to SubnetAlphaOut: 17,473 alpha on netuids 1 to 64, 4,950 on 65
# and 2,003 on 66 (the capture of golden block 2, 128 of 128 rows; tests/test_site.py). It is the site's own patch
# for the undercount of SubnetAlphaOut after the RAO launch. The chain has carried its own correction since runtime
# 446, a one-time migration (migrations/migrate_fix_rao_alpha_out_accounting.rs: the per-subnet table at :23-80,
# applied at :105-126, run from macros/hooks.rs:222 at v497), so with the patch the site counts it twice. Alpha rao.
SITE_ALPHA_OUT_PATCH = {**dict.fromkeys(range(1, 65), 17_473 * 10**9), 65: 4_950 * 10**9, 66: 2_003 * 10**9}
ROOT_ZERO = "root weight + alpha_in + alpha_out = 0"


def root_weight(root_tao, tao_weight):
    """R w of the site's root_prop, in TAO: root's SubnetTAO / 10^9 x TaoWeight / (2^64 - 1)."""
    return root_tao / 10**9 * (tao_weight / U64_MAX)


def legacy_inputs(netuid, row, chosen, weighted_root):
    """The legacy inputs of one subnet as the choices pick them (dtaostats.choices): alpha_out, alpha_held and
    alpha_burned in alpha rao, root_prop (a share, None when its denominator is 0) and the miner share (a fraction).

    alpha_out: site = SubnetAlphaOut + SITE_ALPHA_OUT_PATCH; chain = SubnetAlphaOut.
    alpha_held: site = TotalAlphaStaked + SubnetProtocolAlpha (128 of 128 rows); unburned = SubnetAlphaOut -
    AlphaAssets.AlphaBurned (it can be below zero, see above).
    alpha_burned: site = the legacy alpha_out - the site's alpha_held (the site's alpha_burned is its alpha_out less
    its alpha_held on 128 of 128 rows); counter = AlphaAssets.AlphaBurned.
    root_prop: site = R w / (R w + alpha_in + alpha_out) with the legacy alpha_out, amounts in TAO and alpha (it fits
    the site's rows 128 of 128 on the site's own numbers); stored = RootProp, the share the block-start hook stored.
    miner share: site = SITE_MINER_SHARE; slot = the subnet's own miner slot of SubnetEmissionWeights, as the
    U96F32 fraction the chain applies (run_coinbase.rs:380).
    """
    alpha_out = row["alpha_out"] + (SITE_ALPHA_OUT_PATCH.get(netuid, 0) if chosen.alpha_out == "site" else 0)
    site_held = row["alpha_staked"] + row["alpha_protocol"]
    denominator = weighted_root + row["alpha_in"] / 10**9 + alpha_out / 10**9
    return {
        "alpha_out": alpha_out,
        "alpha_held": site_held if chosen.alpha_held == "site" else row["alpha_out"] - row["alpha_burned"],
        "alpha_burned": alpha_out - site_held if chosen.alpha_burned == "site" else row["alpha_burned"],
        "site_root_prop": weighted_root / denominator if denominator else None,
        "root_prop": (weighted_root / denominator if denominator else None) if chosen.root_prop == "site"
        else row["root_prop"] / 2**32,
        "miner_share": SITE_MINER_SHARE if chosen.burn_pct == "site" else own_miner_share(row),
    }


def own_miner_share(row):
    """The subnet's own miner slot of SubnetEmissionWeights as the U96F32 fraction the chain applies to it."""
    return udiv(row["miner_slot"], U64_MAX, 32) / 2**32


# The site's four yield columns: 0.41 alpha of each block's alpha-out emission (a fixed validator slot, no take), less
# the site's root share, over TotalAlphaStaked alone; percent a day, and 7, 28 and 365.25 times that. It fits the
# capture of golden block 2 on 128 of 128 rows within the site's 4 printed decimals (tests/test_site.py).
NO_STAKE = "TotalAlphaStaked = 0"


def site_yields(row, site_root_prop):
    """({key: percent or None}, {CSV column: cause}) of the site's four yields."""
    columns = [f"{key}%" for key, *_ in YIELDS]
    why = NO_STAKE if not row["alpha_staked"] else ROOT_ZERO if site_root_prop is None else None
    if why is not None:
        return dict.fromkeys(key for key, *_ in YIELDS), dict.fromkeys(columns, why)
    day = (100 * BLOCKS_PER_DAY * (row["last_participant_alpha"] / 10**9) * SITE_MINER_SHARE * (1 - site_root_prop)
           / (row["alpha_staked"] / 10**9))
    return {key: day * days / parts for key, days, parts in YIELDS}, {}


def trade_model(th0f, alpha_in, w2):
    """The site's trade-model columns from TH0f = TH / tao_in, alpha_in (alpha) and the pool's quote weight w2,
    0 < w2 < 1: stakef = max(0, TH0f - 0.05), phi = TH0f - stakef, adebt = alpha_in x phi; Q = (1 - phi)^(-1 / w2),
    X1 = 1 / (1 + stakef x Q), X2 = 1 + X1 x (Q - 1); with e = w2 / (1 - w2), abought = alpha_in x X1^e x
    (1 - X2^-e); underwater = abought < adebt. Q and abought are computed in the float order closest to the site's
    numbers (tests/test_site.py)."""
    stakef = max(0, th0f - SITE_PHI)  # an int 0 when nothing is staked, written "0" as the site writes it
    phi = th0f - stakef
    q = 1 / (1 - phi) ** (1 / w2)
    x1 = 1 / (1 + stakef * q)
    x2 = 1 + x1 * (q - 1)
    e = w2 / (1 - w2)
    abought = alpha_in * x1 ** e * (1 - 1 / x2 ** e)
    adebt = alpha_in * phi
    return {"stakef": stakef, "phi": phi, "adebt": adebt, "X1": x1, "X2": x2, "abought": abought,
            "underwater": abought < adebt}


def site_metrics(*, tao_in, alpha_in, alpha_out, alpha_held, alpha_burned, alpha_protocol, weight,
                 registered_at, refund_block, miner_burned, miner_slot, unit=1):
    """One row's derived fields, each by the formula the site's rows fit.

    Amounts in one unit (rao, or TAO / alpha); `unit` is that unit per TAO, for the amount outputs.
    weight = (quote, scale): the pool's quote weight is quote / scale (w2). miner_burned and miner_slot
    are fractions 0..1. T = tao_in, A = alpha_in, Hd = alpha_held, P = alpha_protocol.

    UNDEFINED: a ratio whose denominator is 0, the two whose A + Hd - P <= 0 (low_price, tao_locked), every output
    that uses Hd when Hd < 0 (USES_HELD: inconsistent holdings, never a negative or sign-flipped number), and a ratio
    of an undefined one. Each is 0.0 here (a legacy key is never null) and named in `undefined` ({output: its first
    cause}); the writer makes its `observed` key null and logs one WARN line a run.

    Each output: its v497 cite where the chain defines it, and its parity count on the site capture of golden block
    2 (rel 1e-9 on the site's own inputs unless stated; tests/test_site.py). The trading price is the chain's own
    spot, written by the writer (chain.amm.spot), not a row formula.
    """
    T, A, Hd, P = tao_in, alpha_in, alpha_held, alpha_protocol
    quote, scale = weight
    undefined = {}
    if Hd < 0:
        undefined.update(dict.fromkeys(USES_HELD, HELD))

    def ratio(output, numerator, denominator, name, of=()):
        """numerator / denominator; 0.0, named in `undefined`, for an output named already (Hd < 0), an undefined
        input or a zero denominator."""
        why = undefined.get(output) or next((undefined[key] for key in of if key in undefined), None)
        if why is None and not denominator:
            why = f"{name} = 0"
        if why is not None:
            undefined[output] = why
            return 0.0
        return numerator / denominator

    dump = A + Hd - P  # the pool's alpha once every holder but the protocol has sold
    if dump > 0:
        low_price = ratio("low_price", T * A, dump**2, DUMP)
        tao_locked = ratio("tao_locked", T * A, dump * unit, DUMP)
    else:
        for output in ("low_price", "tao_locked"):
            undefined.setdefault(output, DUMP)
        low_price = tao_locked = 0.0
    price = ratio("price", T, A, "alpha_in")
    eq_price = ratio("eq_price", 4 * T * A, (A + Hd) ** 2, "alpha_in + alpha_held")
    # the dissolve split (staking/remove_stake.rs:733-744): a subnet registered after
    # TaoInRefundDeploymentBlock shares the pot with the pool alpha (the site's 24 skull rows).
    regime_b = registered_at > refund_block
    liq_price = (ratio("liq_price", T, A + Hd, "alpha_in + alpha_held") if regime_b
                 else ratio("liq_price", T, Hd, "alpha_held"))
    # T - Hd x eq_price when eq_price > price (that is, A > Hd), else 0; with T, A > 0 it equals
    # T (A - Hd)^2 / (A + Hd)^2, computed here without the float cancellation.
    excess = T * (A - Hd) ** 2 if A > Hd else 0
    th0f = ratio("TH0f", SITE_TH * unit, T, "tao_in")  # site-fitted: TH / tao_in, 128/128
    w2 = quote / scale
    why = undefined.get("TH0f") or (None if 0 < w2 < 1 else WEIGHT)
    if why is None:
        trade = trade_model(th0f, A / unit, w2)
    else:  # 0.0 (False for underwater) and named, as an undefined ratio
        trade = {**dict.fromkeys(TRADE, 0.0), "underwater": False}
        undefined.update(dict.fromkeys(TRADE, why))
    return {
        "price": price,  # T / A; 128/128
        "w2": w2,  # the quote weight
        "low_price": low_price,  # tao_locked / (A + Hd - P); 128/128
        "eq_price": eq_price,  # 4 T A / (A + Hd)^2; 128/128
        "alpha_ratio": ratio("alpha_ratio", A, Hd, "alpha_held"),  # A / Hd; 128/128
        "tao_locked": tao_locked,  # T A / (A + Hd - P), NOT SubnetLocked; 128/128
        # remove_stake.rs:733-744: sign mask 128/128 (47 + 81 zeros), abs <= 2.5e-4 128/128
        "tao_dereg_excess": (ratio("tao_dereg_excess", excess, (A + Hd) ** 2 * unit, "alpha_in + alpha_held")
                             if excess else 0),
        "liq_price": liq_price,  # 104/104 before the refund block + 24/24 after
        "dissolve_regime_b": regime_b,  # the page's skull marker; the same 24 rows
        # the miner share (SITE_MINER_SHARE, or the subnet's own slot, run_coinbase.rs:380) x MinerBurned
        "burnpct": miner_slot * miner_burned,
        "miner_burn": 100 * miner_burned,  # CSV miner_burn, percent
        # 4-decimal text 128/128 (each of the three)
        "low_ratio_pct": ratio("low_ratio_pct", 100 * low_price, price, "price", of=("low_price", "price")),
        "liq_ratio_pct": ratio("liq_ratio_pct", 100 * liq_price, price, "price", of=("liq_price", "price")),
        "alpha_burned_pct": ratio("alpha_burned_pct", 100 * alpha_burned, alpha_out, "alpha_out"),
        "TH": SITE_TH,  # site-fitted, kept: 128/128
        "TH0f": th0f,
        **trade,  # the site's trade model (trade_model), each column 128/128
        **dict.fromkeys(OPEN),  # no known formula
        "undefined": undefined,  # filled as the outputs above are computed
    }
