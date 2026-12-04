"""dtaostats.json / dtaostats.csv: today's shape plus named fields (same schema as dtaostats_native)."""

import csv
import io
import json
import os
import tempfile

from . import __version__
from .model import Pool, block_emission, dereg_excess, emission_shares, equilibrium
from .simulate import BLOCKS_PER_DAY, pending

SCENARIOS = {"hold": "nobody trades; only the chain acts",
             "sell": "miners sell their incentive and root dividends are sold, at every epoch"}


def _at(horizons, days):
    return next((h for h in horizons if h.blocks == days * BLOCKS_PER_DAY), None)


def _drop(now, horizon, netuid):
    later = horizon.price.get(netuid) if horizon else None
    return (now - later) / now * 100.0 if later is not None and now > 0 else None


def _combine(yield_pct, drop_pct):
    if yield_pct is None or drop_pct is None:
        return None
    return ((1 + yield_pct / 100) * (1 - drop_pct / 100) - 1) * 100


def _views(subnets):
    return [{"netuid": n, "emits": s["first_emission_block"] is not None and s["subtoken_enabled"] and s["registration_allowed"],
             "emission_enabled": s["emission_enabled"], "miner_burned": min(s["miner_burned"], 1.0),
             "moving_price_used": s["moving_price"] if s["mechanism"] == 1 else 1.0} for n, s in subnets.items()]


def build(snapshot, hold, sell, now: float) -> dict:
    g = snapshot.globals
    subnets = snapshot.subnets
    shares, _ = emission_shares(_views(subnets), g["gate_bar"], g["gate_exponent"], False, g["bar_rank"], g["bar_quantile"])
    emission = block_emission(g["total_issuance"])
    non_immune = sorted((s["moving_price"], s["registered_at"], n) for n, s in subnets.items()
                        if snapshot.block >= s["registered_at"] + g["immunity_period"])
    rank = {n: i + 1 for i, (_, _, n) in enumerate(non_immune)}
    d1, d7, d28, s28 = _at(hold, 1), _at(hold, 7), _at(hold, 28), _at(sell, 28)
    doc = {"time": now, "block": snapshot.block}
    locked_now = 0.0
    for n, s in sorted(subnets.items(), key=lambda kv: kv[1]["alpha_in"] and kv[1]["tao_in"] / kv[1]["alpha_in"]):
        pool = Pool(s["alpha_in"], s["tao_in"], s["w_quote"] or 0.5)
        price = pool.price()
        held = s["alpha_staked"] + s["alpha_protocol"] + pending(s)
        burned = max(s["alpha_out"] - held, 0.0)
        dilutes = s["registered_at"] > g["refund_block"]
        claims = s["alpha_staked"] + s["alpha_protocol"] + (s["alpha_in"] if dilutes else 0.0)
        liq = s["tao_in"] / claims if claims > 0 else 0.0
        locked = pool.tao_after_sell(held) if pool.alpha > 0 else 0.0
        locked_now += locked
        low = pool.r * locked / (pool.alpha + held) if pool.alpha + held > 0 else 0.0
        eq = equilibrium(pool, claims, dilutes) if pool.alpha > 0 else None
        pct = lambda v: v / price * 100 if price > 0 else 0.0  # noqa: E731
        yld = lambda h: (h.validator_alpha.get(n, 0.0) / s["alpha_staked"] * 100) if h and s["alpha_staked"] > 0 else None  # noqa: E731
        y1, y7, y28 = yld(d1), yld(d7), yld(d28)
        drop28_sell = _drop(price, s28, n)
        weights = s["emission_weights"]
        split = [w / (2**64 - 1) for w in weights] if weights else None
        doc[f"sn{n}"] = {
            "price": price, "trading_price": price, "low_price": low, "tao_in": s["tao_in"],
            "alpha_in": s["alpha_in"], "alpha_out": s["alpha_out"], "alpha_held": held,
            "alpha_burned": burned, "alpha_ratio": s["alpha_in"] / held if held > 0 else 0.0,
            "tao_locked": locked,
            "tao_dereg_excess": 0.0 if dilutes or pool.alpha <= 0 else dereg_excess(pool, claims),
            "liq_price": liq, "root_prop": s["root_prop"],
            "yield_4wpct": _combine(y28, drop28_sell),
            "burnpct": (split[4] if split else 0.41) * s["miner_burned"],
            "netuid": n, "name": s["name"], "symbol": s["symbol"], "registered_at": s["registered_at"],
            "moving_price": s["moving_price"], "mcap": price * (s["alpha_in"] + held),
            "low_pct": pct(low), "eq_price": eq[2] if eq else None,
            "eq_trade": {"alpha": eq[0], "tao": eq[1], "price": eq[2]} if eq else None,
            "liq_pct": pct(liq), "alpha_staked": s["alpha_staked"], "alpha_protocol": s["alpha_protocol"],
            "alpha_pending": pending(s), "burned_pct": burned / s["alpha_out"] * 100 if s["alpha_out"] > 0 else 0.0,
            "yield_day": y1, "yield_week": y7, "yield_4w": y28, "yield_year": y1 * 365 if y1 is not None else None,
            "drop_day": _drop(price, d1, n), "drop_week": _drop(price, d7, n), "drop_4w": _drop(price, d28, n),
            "drop_4w_sell": drop28_sell, "net_yield_4w": _combine(y28, _drop(price, d28, n)),
            "est_yield_4w": _combine(y28, drop28_sell), "miner_burn": s["miner_burned"] * 100,
            "emission_split": dict(zip(["burn", "recycle", "owner", "validator", "miner"], split)) if split else None,
            "tao_emission": shares.get(n, 0.0) * emission, "chain_buy_tao": s["chain_buy_tao"],
            "w_quote": s["w_quote"], "dereg_rank": rank.get(n),
            "dereg_unfavorable": dilutes, "immunity_left_blocks": s["registered_at"] + g["immunity_period"] - snapshot.block,
        }
    day1 = _at(sell, 1)
    doc["summary"] = {
        "generator": f"dtaostats_python {__version__}", "spec_version": snapshot.spec_version,
        "block_hash": snapshot.block_hash, "block_emission": emission,
        "tao_in_total": sum(s["tao_in"] for s in subnets.values()), "tao_locked_total": locked_now,
        "chain_buy_tao_per_block": sum(s["chain_buy_tao"] for s in subnets.values()),
        "locked_increase_tao_per_block": (d1.tao_locked - locked_now) / BLOCKS_PER_DAY if d1 else None,
        "sold_tao_per_block": day1.sold_tao / BLOCKS_PER_DAY if day1 else None,
        "forecast_from_block": snapshot.block if hold else None, "scenarios": SCENARIOS,
    }
    return doc


CSV_COLUMNS = [
    ("sn", "netuid"), ("registered_at", "registered_at"), ("price", "price"), ("low_price", "low_price"),
    ("low_price/price%", "low_pct"), ("eq_price", "eq_price"), ("tao_in", "tao_in"), ("alpha_in", "alpha_in"),
    ("alpha_out", "alpha_out"), ("alpha_held", "alpha_held"), ("alpha_protocol", "alpha_protocol"),
    ("alpha_burned", "alpha_burned"), ("alpha_in/alpha_held", "alpha_ratio"), ("alpha_burned%", "burned_pct"),
    ("tao_locked", "tao_locked"), ("tao_dereg_excess", "tao_dereg_excess"), ("liq_price", "liq_price"),
    ("liq_price/price%", "liq_pct"), ("root_prop", "root_prop"), ("yield_per_day%", "yield_day"),
    ("yield_per_week%", "yield_week"), ("yield_per_4week%", "yield_4w"), ("yield_per_year%", "yield_year"),
    ("price_drop_one_day%", "drop_day"), ("price_drop_one_week%", "drop_week"), ("price_drop_four_weeks%", "drop_4w"),
    ("net_yield_per_4week%", "net_yield_4w"), ("miner_burn", "miner_burn"), ("est_yield_per_4week%", "est_yield_4w"),
    ("w2", "w_quote"), ("moving_price", "moving_price"), ("alpha_staked", "alpha_staked"),
    ("alpha_pending", "alpha_pending"), ("drop_4w_sell%", "drop_4w_sell"), ("tao_emission", "tao_emission"),
    ("chain_buy_tao", "chain_buy_tao"), ("dereg_rank", "dereg_rank"), ("dereg_unfavorable", "dereg_unfavorable"),
    ("immunity_left_blocks", "immunity_left_blocks"), ("name", "name"),
]


def to_csv(doc: dict) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow([c for c, _ in CSV_COLUMNS])
    for key, row in doc.items():
        if key.startswith("sn"):
            writer.writerow(["" if row.get(f) is None else ("True" if row[f] is True else "False" if row[f] is False else row[f])
                             for _, f in CSV_COLUMNS])
    return out.getvalue()


def write(doc: dict, out_dir: str):
    """Write both files atomically (temp file + rename)."""
    os.makedirs(out_dir, exist_ok=True)
    for name, text in (("dtaostats.json", json.dumps(doc, separators=(",", ":"))), ("dtaostats.csv", to_csv(doc))):
        fd, tmp = tempfile.mkstemp(dir=out_dir, prefix=f".{name}.")
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.chmod(tmp, 0o644)  # readable by the web server serving the directory
        os.replace(tmp, os.path.join(out_dir, name))
