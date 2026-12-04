"""dtaostats.json and dtaostats.csv: today's keys and columns first, in today's order; new
fields after them. Both files are written to temp names and renamed into place."""
from __future__ import annotations

import csv
import io
import json
import math
import os
import tempfile

LEGACY_JSON = ["price", "trading_price", "low_price", "tao_in", "alpha_in", "alpha_out",
               "alpha_held", "alpha_burned", "alpha_ratio", "tao_locked", "tao_dereg_excess",
               "liq_price", "root_prop", "yield_4wpct", "burnpct"]

LEGACY_CSV = ["sn", "registered_at", "price", "low_price", "low_price/price%", "eq_price", "tao_in",
              "alpha_in", "alpha_out", "alpha_held", "alpha_protocol", "alpha_burned",
              "alpha_in/alpha_held", "alpha_burned%", "tao_locked", "tao_dereg_excess", "liq_price",
              "liq_price/price%", "root_prop", "yield_per_day%", "yield_per_week%",
              "yield_per_4week%", "yield_per_year%", "price_drop_one_day%", "price_drop_one_week%",
              "price_drop_four_weeks%", "net_yield_per_4week%", "miner_burn", "est_yield_per_4week%"]

LEGACY_DROP_NAMES = {1: "price_drop_one_day%", 7: "price_drop_one_week%", 28: "price_drop_four_weeks%"}

NEW_CSV = ["trading_price", "moving_price", "alpha_staked", "registered_at_block", "dereg",
           "emission_share", "tao_emission", "tao_injected", "alpha_injected", "chain_buy_tao",
           "alpha_emission", "root_alpha", "staker_alpha", "miner_alpha", "root_share",
           "validator_slot", "owner_slot", "miner_slot", "alpha_burned_counter"]


def _num(x):
    """Full-precision number (repr), exact zero as 0, None/NaN as empty."""
    if x is None:
        return ""
    if isinstance(x, bool):
        return "True" if x else "False"
    if isinstance(x, float):
        if not math.isfinite(x):
            return ""
        if x == 0:
            return "0"
        return repr(x)
    return str(x)


def _pct4(x):
    if x is None or (isinstance(x, float) and not math.isfinite(x)):
        return ""
    return f"{x:.4f}"


def _jnum(x):
    if x is None:
        return None
    if isinstance(x, float):
        if not math.isfinite(x):
            return None
        if x == 0:
            return 0
    return x


def drop_col(days: int) -> str:
    return LEGACY_DROP_NAMES.get(days, f"price_drop_{days}d%")


def csv_header(horizons: list[int], scenarios: list[str] = ()) -> list[str]:
    head = list(LEGACY_CSV)
    extra_drops = [d for d in horizons if d not in LEGACY_DROP_NAMES]
    head += NEW_CSV
    head += [drop_col(d) for d in extra_drops]
    head += [f"yield_per_{d}d%" for d in extra_drops]
    head += [f"est_price_drop_{d}d%" for d in horizons]
    for sc in scenarios:
        head += [f"price_drop_{sc}_{d}d%" for d in horizons]
        head += [f"net_yield_per_4week_{sc}%"]
    return head


def ordered(rows: dict[int, dict]) -> list[dict]:
    """Rows sorted by price, ascending, as on dtaostats.io."""
    return sorted(rows.values(), key=lambda r: (r["price"], r["netuid"]))


def build_csv(rows: dict[int, dict], horizons: list[int], scenarios: list[str] = ()) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(csv_header(horizons, scenarios))
    extra = [d for d in horizons if d not in LEGACY_DROP_NAMES]
    for r in ordered(rows):
        pd = r["price_drop"]
        ew = r["emission_weights"]
        line = [
            r["netuid"], r["registered_at"], _num(r["price"]), _num(r["low_price"]),
            _pct4(100 * r["low_price"] / r["price"] if r["price"] else None), _num(r["eq_price"]),
            _num(r["tao_in"]), _num(r["alpha_in"]), _num(r["alpha_out"]), _num(r["alpha_held"]),
            _num(r["alpha_protocol"]), _num(r["alpha_burned"]), _num(r["alpha_ratio"]),
            _pct4(100 * r["alpha_burned"] / r["alpha_out"] if r["alpha_out"] else None),
            _num(r["tao_locked"]), _num(r["tao_dereg_excess"]), _num(r["liq_price"]),
            _pct4(100 * r["liq_price"] / r["price"] if r["price"] else None), _num(r["root_prop"]),
            _pct4(r["yield_day"]), _pct4(r["yield_week"]), _pct4(r["yield_4week"]), _pct4(r["yield_year"]),
            _pct4(pd.get("1")) if 1 in horizons else "",
            _pct4(pd.get("7")) if 7 in horizons else "",
            _pct4(pd.get("28")) if 28 in horizons else "",
            _pct4(r["net_yield_4week"]), _pct4(100 * r["miner_burned"]), _pct4(r["est_yield_4week"]),
            _num(r["trading_price"]), _num(r["moving_price"]), _num(r["alpha_staked"]),
            r["registered_at_block"], r["dereg"], _num(r["emission_share"]),
            _num(r["tao_emission"]), _num(r["tao_injected"]), _num(r["alpha_injected"]),
            _num(r["chain_buy_tao"]), _num(r["alpha_emission"]), _num(r["root_alpha"]),
            _num(r["staker_alpha"]), _num(r["miner_alpha"]), _num(r["root_share"]),
            _num(ew["validator"]), _num(ew["owner"]), _num(ew["miner"]), _num(r["alpha_burned_counter"]),
        ]
        line += [_pct4(pd.get(str(d))) for d in extra]
        line += [_pct4(r["yield_pct"].get(str(d))) for d in extra]
        line += [_pct4(r["est_price_drop"].get(str(d))) for d in horizons]
        for sc in scenarios:
            got = r.get("scenarios", {}).get(sc, {})
            line += [_pct4(got.get("price_drop_pct", {}).get(str(d))) for d in horizons]
            line += [_pct4(got.get("net_yield_4week"))]
        w.writerow(line)
    return buf.getvalue()


def subnet_json(r: dict) -> dict:
    legacy = {
        "price": r["price"], "trading_price": r["trading_price"], "low_price": r["low_price"],
        "tao_in": r["tao_in"], "alpha_in": r["alpha_in"], "alpha_out": r["alpha_out"],
        "alpha_held": r["alpha_held"], "alpha_burned": r["alpha_burned"],
        "alpha_ratio": r["alpha_ratio"], "tao_locked": r["tao_locked"],
        "tao_dereg_excess": r["tao_dereg_excess"], "liq_price": r["liq_price"],
        "root_prop": r["root_prop"], "yield_4wpct": r["est_yield_4week"], "burnpct": r["burnpct"],
    }
    out = {k: _jnum(v) for k, v in legacy.items()}
    for k in ("registered_at", "registered_at_block", "eq_price", "alpha_protocol", "alpha_staked",
              "moving_price", "fast_moving_price", "miner_burned", "yield_day", "yield_week",
              "yield_4week", "yield_year", "net_yield_4week", "est_yield_4week", "dereg",
              "immune_until", "tempo", "emitting", "emission_enabled", "emission_share",
              "tao_emission", "tao_injected", "alpha_injected", "chain_buy_tao", "chain_buy_alpha",
              "alpha_emission", "root_alpha", "staker_alpha", "miner_alpha", "root_share",
              "alpha_burned_counter", "alpha_recycled_counter", "symbol"):
        v = r.get(k)
        out[k] = v if isinstance(v, (bool, str, int)) or v is None else _jnum(v)
    out["emission_weights"] = r["emission_weights"]
    out["price_drop_pct"] = {k: _jnum(v) for k, v in r["price_drop"].items()}
    out["est_price_drop_pct"] = {k: _jnum(v) for k, v in r["est_price_drop"].items()}
    out["yield_pct"] = {k: _jnum(v) for k, v in r["yield_pct"].items()}
    out["scenarios"] = {sc: {"price_drop_pct": {k: _jnum(v) for k, v in x["price_drop_pct"].items()},
                             "net_yield_4week": _jnum(x["net_yield_4week"])}
                        for sc, x in r.get("scenarios", {}).items()}
    return out


def build_json(block: int, write_time: float, rows: dict[int, dict], meta: dict, totals: dict) -> str:
    doc = {"time": write_time, "block": block}
    for r in ordered(rows):
        doc[f"sn{r['netuid']}"] = subnet_json(r)
    for k in ("emission", "locked_increase", "root_selling", "burned"):  # read by the frontend
        if k in totals:
            doc[k] = _jnum(totals[k])
    doc["totals"] = {k: _jnum(v) if isinstance(v, float) else v for k, v in totals.items()}
    doc["meta"] = meta
    return json.dumps(doc, allow_nan=False)


def atomic_write(path: str, text: str) -> None:
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-", suffix=os.path.basename(path))
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
