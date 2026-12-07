"""Turn a snapshot and its forecast into the JSON and CSV rows.

Today's dtaostats.io columns come first, in their order and units (TAO and alpha, not
rao); new columns follow. Where today's definition is kept, it is noted; where it is
corrected, the README says why. Prices are TAO per alpha.
"""

import numpy as np

from . import output
from .chain.emission import block_emission, emit_set, moving_prices, root_proportion, tao_shares
from .chain.state import MINER, OWNER, VALIDATOR
from .config import BLOCKS_PER_DAY

RAO = 1e9
DAYS_PER_YEAR = 365.25
LEGACY_HORIZONS = {"1d": "one_day", "1w": "one_week", "4w": "four_weeks"}
LEGACY_YIELD = {"1d": "yield_per_day%", "1w": "yield_per_week%", "4w": "yield_per_4week%"}


def _after_selling(q, tao, alpha, sold):
    """Pool reserves after `sold` alpha is sold into it (negative: bought out of it),
    from the weighted invariant tao^q * alpha^(1-q) = const."""
    alpha2 = alpha + sold
    with np.errstate(divide="ignore", invalid="ignore"):
        tao2 = tao * (alpha / alpha2) ** ((1.0 - q) / q)
        price = (1.0 - q) / q * tao2 / alpha2
    return tao2, price


def _pct(x):
    return None if x is None or not np.isfinite(x) else round(float(x) * 100.0, 4)


def _f(x):
    return None if x is None or not np.isfinite(x) else float(x)


def build(snap, fc, cfg):
    st = fc.start
    n = len(st.netuids)
    spot = st.spot()
    ratio_price = np.divide(st.tao, st.alpha_in, out=np.zeros(n), where=st.alpha_in > 0)
    held = st.held()
    sellable = st.staked                  # protocol alpha is never sold (only dissolution touches it)

    tao_locked, low_price = _after_selling(st.q, st.tao, st.alpha_in, sellable)
    _, eq_price = _after_selling(st.q, st.tao, st.alpha_in, (held - st.alpha_in) / 2.0)
    liq_price = np.divide(st.tao, st.alpha_in + held, out=np.zeros(n), where=(st.alpha_in + held) > 0)

    # Dissolution (remove_stake.rs:733): the pool's TAO is shared pro rata by staked alpha,
    # protocol alpha and, for subnets registered after TaoInRefundDeploymentBlock, the pool's
    # own alpha. The excess is what stakers get that way beyond selling everything.
    late = st.registered_at > snap.glob["refund_deployment_block"]
    claimants = st.staked + st.protocol + np.where(late, st.alpha_in, 0.0)
    dereg_payout = np.divide(st.tao * st.staked, claimants, out=np.zeros(n), where=claimants > 0)
    dereg_excess = dereg_payout - (st.tao - tao_locked)

    emit = emit_set(st)
    shares = tao_shares(st.copy(), emit, snap.block + 1)
    tao_per_day = shares * float(block_emission(st.total_issuance)) * BLOCKS_PER_DAY
    rp = root_proportion(st, st.issuance())

    horizons = [label for label, _ in fc.horizons]
    main, est = fc.at["main"], fc.at["miners_sell"]
    price = {name: {label: s.spot() for label, s in at.items()} for name, at in fc.at.items()}

    rows = {}
    for i, netuid in enumerate(st.netuids):
        netuid = int(netuid)
        # Today's fields are always present, in today's order; a value needing a horizon
        # that is not configured (1d, 1w, 4w) is null.
        j = dict.fromkeys(output.LEGACY_JSON)
        c = dict.fromkeys(output.LEGACY_CSV[2:])
        # ---- today's columns -------------------------------------------------------
        j["price"] = c["price"] = _f(ratio_price[i])              # TAO / alpha in the pool, as today
        j["trading_price"] = _f(spot[i])                           # the pool's actual price (weights)
        j["low_price"] = c["low_price"] = _f(low_price[i])
        c["low_price/price%"] = _pct(low_price[i] / ratio_price[i]) if ratio_price[i] else None
        c["eq_price"] = _f(eq_price[i])
        j["tao_in"] = c["tao_in"] = st.tao[i] / RAO
        j["alpha_in"] = c["alpha_in"] = st.alpha_in[i] / RAO
        j["alpha_out"] = c["alpha_out"] = st.alpha_out[i] / RAO
        j["alpha_held"] = c["alpha_held"] = held[i] / RAO
        c["alpha_protocol"] = st.protocol[i] / RAO
        burned = st.alpha_out[i] - held[i]                     # outside any stake: burned, pending, unowned
        j["alpha_burned"] = c["alpha_burned"] = burned / RAO
        j["alpha_ratio"] = c["alpha_in/alpha_held"] = _f(st.alpha_in[i] / held[i]) if held[i] else None
        c["alpha_burned%"] = _pct(burned / st.alpha_out[i]) if st.alpha_out[i] else None
        j["tao_locked"] = c["tao_locked"] = _f(tao_locked[i] / RAO)
        j["tao_dereg_excess"] = c["tao_dereg_excess"] = _f(dereg_excess[i] / RAO)
        j["liq_price"] = c["liq_price"] = _f(liq_price[i])
        c["liq_price/price%"] = _pct(liq_price[i] / ratio_price[i]) if ratio_price[i] else None
        j["root_prop"] = c["root_prop"] = float(rp[i])
        for label in LEGACY_YIELD:
            if label in main:
                c[LEGACY_YIELD[label]] = _pct(main[label].acc["yield"][i])
        if "4w" in main:
            c["yield_per_year%"] = _pct(main["4w"].acc["yield"][i] * DAYS_PER_YEAR / 28.0)
        for label, word in LEGACY_HORIZONS.items():
            if label in main:
                c[f"price_drop_{word}%"] = _pct(1.0 - price["main"][label][i] / spot[i]) if spot[i] else None
        if "4w" in main:
            p4, y4 = price["main"]["4w"][i], main["4w"].acc["yield"][i]
            c["net_yield_per_4week%"] = _pct((1.0 + y4) * p4 / spot[i] - 1.0) if spot[i] else None
        c["miner_burn"] = round(float(st.miner_burned[i]) * 100.0, 4)
        if "4w" in est:
            p4, y4 = price["miners_sell"]["4w"][i], est["4w"].acc["yield"][i]
            j["yield_4wpct"] = c["est_yield_per_4week%"] = _pct((1.0 + y4) * p4 / spot[i] - 1.0) if spot[i] else None
        j["burnpct"] = float(st.w[i, MINER] * min(st.miner_burned[i], 1.0))

        # ---- new columns -------------------------------------------------------------
        new = {
            "trading_price": _f(spot[i]),
            "moving_price": float(st.ema[i]),
            "fast_price": _f(st.fast[i]),
            "pool_tao_weight": float(st.q[i]),
            "emission_share%": _pct(shares[i]),
            "tao_emission_per_day": float(tao_per_day[i] / RAO),
            "emitting": bool(emit[i]),
            "tempo": int(st.tempo[i]),
            "owner_cut%": _pct(st.w[i, OWNER]),
            "validator_share%": _pct(st.w[i, VALIDATOR]),
            "miner_share%": _pct(st.w[i, MINER]),
            "gamma_share%": _pct(st.gamma_frac[i]),
        }
        for label in horizons:
            sm, se = main[label], est[label]
            pm, pe = price["main"][label], price["miners_sell"][label]
            new[f"price_{label}"] = _f(pm[i])
            new[f"price_change_{label}%"] = _pct(pm[i] / spot[i] - 1.0) if spot[i] else None
            new[f"yield_{label}%"] = _pct(sm.acc["yield"][i])
            new[f"moving_price_{label}"] = float(sm.ema[i])
            new[f"chain_buy_tao_{label}"] = float(sm.acc["chain_buy_tao"][i] / RAO)
            new[f"root_sold_alpha_{label}"] = float(sm.acc["root_sold_alpha"][i] / RAO)
            new[f"root_sold_tao_{label}"] = float(sm.acc["root_sold_tao"][i] / RAO)
            new[f"est_price_{label}"] = _f(pe[i])
            new[f"est_price_change_{label}%"] = _pct(pe[i] / spot[i] - 1.0) if spot[i] else None
            new[f"est_miner_sold_alpha_{label}"] = float(se.acc["miner_sold_alpha"][i] / RAO)
        j.update(new)
        c.update(new)
        c = {"sn": netuid, "registered_at": int(st.registered_at[i]), **c}
        rows[netuid] = {"json": j, "csv": c}

    meta = {
        "block": snap.block,
        "spec_version": snap.spec_version,
        "horizons": {label: blocks for label, blocks in fc.horizons},
        "scenarios": {
            "main": "no trading; root dividends claimed and sold as paid; oracle fed; weights held",
            "miners_sell (est_)": "main, and miners sell each epoch's incentive",
        },
        "step_blocks": fc.step or "auto (1, then 20 for a day, then 100)",
        "forecast_ms": {k: round(v) for k, v in fc.ms.items()},
        "tao_usd": (snap.glob["tao_usd"] or {}).get("feed", 0) / 1e9,
        # Root dividends are paid only while the EMA prices sum above 1 (run_coinbase.rs:581);
        # below it, root's alpha is recycled every block.
        "sum_moving_prices": {"now": float(moving_prices(st)[emit].sum()),
                              **{label: float(moving_prices(s)[emit_set(s)].sum())
                                 for label, s in main.items()}},
        "root_tao": st.root_tao / RAO,
        "subnets": n,
    }
    return rows, meta
