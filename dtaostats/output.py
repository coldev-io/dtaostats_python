"""Build the dtaostats JSON + CSV document from the exact current state and the forecast.

Backward-compatible legacy keys are kept (tao_in, alpha_in, alpha_out, root_prop, price,
trading_price, yield_4wpct) so Part 1 keeps working; the new runtime-aware fields the current
dtaostats lacks are added (moving_price, chain_buy, gate_share, burnpct, per-block emission,
yield_1d/1w). Exact fields come from the integer engine; yields come from the fast projection.
See SCHEMA.md."""
from __future__ import annotations
import copy
from .balancer import current_alpha_price
from .terms import root_proportion
from . import simulate
from .actors import Actors

EMISSION_ONE = (1 << 64) - 1


def _rao_to_tao(x):
    return x / 1e9


def current_emission(cs):
    """One-block emission items for every emit subnet (exact), without advancing the output state."""
    rec = {}
    simulate.step(copy.deepcopy(cs), Actors(), record=rec)
    return rec


def build_document(cs, scenarios, horizons, timestamp):
    """scenarios = {'hold': (base, out), 'miners_sell': (base, out)} from
    simulate_fast.forecast_scenarios, or {} for a current-state-only document.
    yield_* / price_* come from the holders-hold run; est_yield_* / est_price_* from miners-sell."""
    rec = current_emission(cs)
    doc = {"time": timestamp, "block": cs.block, "spec_version": 498, "schema": 2}
    hmap = {h: lbl for h, lbl in zip(sorted(horizons), ("1d", "1w", "4w"))}
    hold_base, hold_out = scenarios.get("hold", ({}, {}))
    sell_base, sell_out = scenarios.get("miners_sell", ({}, {}))
    for nu, s in sorted(cs.subnets.items()):
        price = current_alpha_price(s.mechanism, s.quote_weight, s.alpha_in, s.tao)
        price_f = price / 2**64
        moving_f = (s.moving_price / 2**32) if s.moving_price >= 0 else 0.0
        iss = s.alpha_issuance()
        rp = root_proportion(cs.root_tao, cs.tao_weight, iss) / 2**32
        bw, rw, ow, vw, mw = s.emission_weights
        burnpct = (bw + rw) / EMISSION_ONE
        em = rec.get(nu, {})
        row = {
            "price": price_f,
            "trading_price": price_f,
            "moving_price": moving_f,
            "tao_in": _rao_to_tao(s.tao),
            "alpha_in": _rao_to_tao(s.alpha_in),
            "alpha_out": _rao_to_tao(s.alpha_out),
            "root_prop": rp,
            "burnpct": burnpct,
            "mechanism": int(s.mechanism),
            "eligible": bool(s.eligible),
            "tao_in_emission": _rao_to_tao(em.get("tao_in", 0)),
            "alpha_in_emission": _rao_to_tao(em.get("alpha_in", 0)),
            "alpha_out_emission": _rao_to_tao(em.get("alpha_out", 0)),
            "chain_buy": _rao_to_tao(em.get("excess", 0)),
        }
        hb = hold_base.get(nu)
        sb = sell_base.get(nu)
        for h, lbl in hmap.items():
            ho = hold_out.get(h, {}).get(nu)
            so = sell_out.get(h, {}).get(nu)
            if ho and hb and hb["alpha_out"]:
                row[f"yield_{lbl}pct"] = (ho["alpha_out"] - hb["alpha_out"]) / hb["alpha_out"] * 100
                row[f"price_{lbl}"] = ho["spot"]
            else:
                row[f"yield_{lbl}pct"] = None
                row[f"price_{lbl}"] = None
            if so and sb and sb["alpha_out"]:
                row[f"est_yield_{lbl}pct"] = (so["alpha_out"] - sb["alpha_out"]) / sb["alpha_out"] * 100
                row[f"est_price_{lbl}"] = so["spot"]
            else:
                row[f"est_yield_{lbl}pct"] = None
                row[f"est_price_{lbl}"] = None
        doc[f"sn{nu}"] = row
    return doc


# Legacy CSV column order (subset kept for bw-compat) + new columns.
CSV_COLUMNS = ["sn", "price", "trading_price", "moving_price", "tao_in", "alpha_in", "alpha_out",
               "root_prop", "burnpct", "chain_buy", "tao_in_emission", "alpha_in_emission",
               "alpha_out_emission", "yield_1dpct", "yield_1wpct", "yield_4wpct",
               "est_yield_1dpct", "est_yield_1wpct", "est_yield_4wpct",
               "price_4w", "est_price_4w", "mechanism", "eligible"]


def to_csv(doc) -> str:
    lines = [",".join(CSV_COLUMNS)]
    for key in sorted((k for k in doc if k.startswith("sn")), key=lambda k: int(k[2:])):
        r = doc[key]
        nu = key[2:]
        vals = [nu]
        for c in CSV_COLUMNS[1:]:
            v = r.get(c)
            vals.append("" if v is None else (f"{v:.12g}" if isinstance(v, float) else str(v)))
        lines.append(",".join(vals))
    return "\n".join(lines) + "\n"
