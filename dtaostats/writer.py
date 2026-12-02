"""dtaostats.json and dtaostats.csv: today's layout plus the OBSERVED-H group, written atomically.

JSON (layout ruling + Addendum A, 88a188955258): `time` (the write time), `block`, one `sn<netuid>`
object per started non-root subnet in ascending price, each with today's 15 keys flat and every new
number in `observed`; then the new top-level keys, `totals` and a closed `meta`. `next` (PROJECTED-H+1)
and `sim` (SIMULATED) are left out until the block step and the simulation exist.
CSV: today's 48 columns, then the new ones.
"""

import csv
import io
import json
import os
import tempfile
import time

from . import __version__
from .selfcheck import spot_bits

RAO = 10**9
PERQUINTILL = 10**18  # Swap.SwapBalancer quote weight parts
FRAC32 = 1 << 32  # I96F32 / U96F32 fraction bits
FRAC64 = 1 << 64  # U64F64 fraction bits
MINER_SHARE = 0.41  # burnpct = the MinerBurned fraction x the miner share (SCHEMA r2 section 4)
SITE_REGISTERED_AT_FLOOR = 4_920_350  # site rule, fitted 128/128, NOT a chain value (CSV registered_at only)

LEGACY_KEYS = (
    "price", "trading_price", "low_price", "tao_in", "alpha_in", "alpha_out", "alpha_held",
    "alpha_burned", "alpha_ratio", "tao_locked", "tao_dereg_excess", "liq_price", "root_prop",
    "yield_4wpct", "burnpct",
)
LEGACY_COLUMNS = (
    "sn", "registered_at", "price", "low_price", "low_price/price%", "eq_price", "tao_in",
    "alpha_in", "alpha_out", "alpha_held", "alpha_protocol", "alpha_burned", "alpha_in/alpha_held",
    "alpha_burned%", "tao_locked", "tao_dereg_excess", "liq_price", "liq_price/price%", "root_prop",
    "yield_per_day%", "yield_per_week%", "yield_per_4week%", "yield_per_year%",
    "price_drop_one_day%", "price_drop_one_week%", "price_drop_four_weeks%",
    "net_yield_per_4week%", "miner_burn", "est_yield_per_4week%", "TH", "TH0f", "w2", "X1", "X2",
    "stakef", "phi", "adebt", "abought", "underwater", "F", "gain", "gain100", "gain300",
    "gain1000", "gain3000", "gain10000", "gain30000", "gain140000",
)
OBSERVED_KEYS = (
    "moving_price", "registered_at", "alpha_protocol", "balancer_weight", "fee_rate", "emission_enabled",
    "alpha_emission", "alpha_injected", "chain_buy_tao", "eq_price", "low_ratio_pct", "liq_ratio_pct",
    "alpha_burned_pct",
    "tao_in_rao", "alpha_in_rao", "alpha_out_rao", "alpha_held_rao", "alpha_burned_rao", "alpha_protocol_rao",
    "alpha_emission_rao", "alpha_injected_rao", "chain_buy_tao_rao",
    "tao_reservoir_rao", "alpha_reservoir_rao",
    "trading_price_bits", "root_prop_bits", "moving_price_bits", "balancer_weight_bits",
)
COLUMNS = LEGACY_COLUMNS + ("trading_price",) + OBSERVED_KEYS

LABELS = {"observed": "OBSERVED-H", "next": "PROJECTED-H+1 pre-drain", "sim": "SIMULATED"}
ALPHA_HELD_SOURCE = "alpha_out - AlphaAssets.AlphaBurned"
MODEL_PENDING = ("yield_4wpct", "root_sell_tao_per_block")  # null until the simulation exists
SELL_SCENARIO = {"yield_4wpct": "root_miner", "new_default": "none"}


def _div(numerator, denominator):
    """A ratio as a float; 0.0 when it is undefined (an empty pool), so legacy keys stay numbers."""
    return numerator / denominator if denominator else 0.0


def not_started(snapshot):
    """Netuids with FirstEmissionBlockNumber None AND SubtokenEnabled false: no row, as on the site."""
    return sorted(netuid for netuid, values in snapshot.subnets.items()
                  if values["FirstEmissionBlockNumber"] is None and not values["SubtokenEnabled"])


def subnet_record(values, refund_block):
    """(today's 15 keys, the `observed` group) of one subnet; amounts in rao, see r3 section 4.

    T = tao_in, A = alpha_in, Hd = alpha_held = alpha_out - AlphaBurned, P = alpha_protocol.
    """
    tao, alpha_in = values["SubnetTAO"], values["SubnetAlphaIn"]
    alpha_out, burned = values["SubnetAlphaOut"], values["AlphaAssets.AlphaBurned"]
    held = alpha_out - burned
    protocol = values["SubnetProtocolAlpha"]
    quote = values["Swap.SwapBalancer"]
    dump = alpha_in + held - protocol  # the alpha a full dump of the holders' alpha leaves in the pool
    price = _div(tao, alpha_in)
    eq_price = _div(4 * tao * alpha_in, (alpha_in + held) ** 2)
    if values["NetworkRegisteredAt"] <= refund_block:
        liq_price = _div(tao, held)
    else:  # the v497 dissolve split: subnets registered after TaoInRefundDeploymentBlock
        liq_price = _div(tao, alpha_in + held)
    # T - Hd x eq_price when eq_price > price, else 0; with T, A > 0 that is T (A - Hd)^2 / (A + Hd)^2
    # when A > Hd, computed here without the float cancellation.
    excess = tao * (alpha_in - held) ** 2 if alpha_in > held else 0
    legacy = {
        "price": price,
        "trading_price": _div((PERQUINTILL - quote) * tao, quote * alpha_in),
        "low_price": _div(tao * alpha_in, dump**2),
        "tao_in": tao / RAO,
        "alpha_in": alpha_in / RAO,
        "alpha_out": alpha_out / RAO,
        "alpha_held": held / RAO,
        "alpha_burned": burned / RAO,
        "alpha_ratio": _div(alpha_in, held),
        "tao_locked": _div(tao * alpha_in, dump * RAO),
        "tao_dereg_excess": excess / ((alpha_in + held) ** 2 * RAO) if excess else 0,
        "liq_price": liq_price,
        "root_prop": values["RootProp"] / FRAC32,
        "yield_4wpct": None,  # model_pending
        "burnpct": MINER_SHARE * (values["MinerBurned"] / FRAC32),
    }
    observed = {
        "moving_price": values["SubnetMovingPrice"] / FRAC32,
        "registered_at": values["NetworkRegisteredAt"],
        "alpha_protocol": protocol / RAO,
        "balancer_weight": quote / PERQUINTILL,
        "fee_rate": values["Swap.FeeRate"],  # the raw u16, parts of 65535
        "emission_enabled": values["SubnetEmissionEnabled"],
        "alpha_emission": values["SubnetAlphaOutEmission"] / RAO,
        "alpha_injected": values["SubnetAlphaInEmission"] / RAO,
        "chain_buy_tao": values["SubnetExcessTao"] / RAO,
        "eq_price": eq_price,
        "low_ratio_pct": _div(100 * legacy["low_price"], price),
        "liq_ratio_pct": _div(100 * liq_price, price),
        "alpha_burned_pct": _div(100 * burned, alpha_out),
        "tao_in_rao": str(tao),
        "alpha_in_rao": str(alpha_in),
        "alpha_out_rao": str(alpha_out),
        "alpha_held_rao": str(held),
        "alpha_burned_rao": str(burned),
        "alpha_protocol_rao": str(protocol),
        "alpha_emission_rao": str(values["SubnetAlphaOutEmission"]),
        "alpha_injected_rao": str(values["SubnetAlphaInEmission"]),
        "chain_buy_tao_rao": str(values["SubnetExcessTao"]),
        "tao_reservoir_rao": str(values["Swap.BalancerTaoReservoir"]),
        "alpha_reservoir_rao": str(values["Swap.BalancerAlphaReservoir"]),
        "trading_price_bits": str(spot_bits(values)),  # the chain's U64F64 spot (chain.amm.spot)
        "root_prop_bits": str(values["RootProp"]),
        "moving_price_bits": str(values["SubnetMovingPrice"]),
        "balancer_weight_bits": str(quote),
    }
    return legacy, observed


def rows(snapshot):
    """[(netuid, legacy, observed, values)] of the started non-root subnets in today's order: ascending price."""
    skip = set(not_started(snapshot))
    refund_block = snapshot.globals["TaoInRefundDeploymentBlock"]
    found = [(netuid, *subnet_record(values, refund_block), values)
             for netuid, values in snapshot.subnets.items() if netuid not in skip]
    return sorted(found, key=lambda row: (row[1]["price"], row[0]))


def _iso_ms(ms):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ms // 1000)) + f".{ms % 1000:03d}Z"


def totals(snapshot, found):
    """tao_in_total: the TAO in the pools of the written rows; root_sell_tao_observed_rao: the sum of
    SubnetRootSellTao at H over root and every subnet; root_sell_tao_per_block: SIMULATED, not built yet."""
    root_sell = sum(values["SubnetRootSellTao"] for values in (snapshot.root, *snapshot.subnets.values()))
    return {
        "tao_in_total": sum(values["SubnetTAO"] for *_, values in found) / RAO,
        "root_sell_tao_observed_rao": str(root_sell),
        "root_sell_tao_per_block": None,  # model_pending
    }


def render_json(snapshot, found, run, now):
    """run: the run's counters (calls ... wall_seconds) and its selfcheck; now: the write time."""
    doc = {"time": now, "block": snapshot.block}
    for netuid, legacy, observed, _ in found:
        doc[f"sn{netuid}"] = {**legacy, "observed": observed}
    doc.update(
        emission_gate_bar=snapshot.globals["EmissionGateBar"] / FRAC64,
        emission_gate_bar_bits=str(snapshot.globals["EmissionGateBar"]),
        emission_bar_rank=snapshot.globals["EmissionBarRank"],
        block_emission=snapshot.block_emission / RAO,
        block_emission_rao=str(snapshot.block_emission),
        dereg_next=snapshot.subnet_to_prune,
        totals=totals(snapshot, found),
    )
    doc["meta"] = {
        "block": snapshot.block,
        "hash": snapshot.block_hash,
        "time": _iso_ms(snapshot.globals["Timestamp.Now"]),
        "spec_version": snapshot.spec_version,
        **{key: run[key] for key in ("calls", "requests", "bytes_up", "bytes_down", "http_seconds",
                                     "wall_seconds")},
        "sim_s": 0.0,  # no simulation yet
        "step": 1,
        "sell_scenario": SELL_SCENARIO,
        "oracle": "maintained",
        "version": __version__,
        "labels": LABELS,
        "not_started": not_started(snapshot),
        "model_pending": list(MODEL_PENDING),
        "rejected_lots": {},  # per scenario, the count of burned claim slices: no simulation, no scenario
        "alpha_held_source": ALPHA_HELD_SOURCE,
        "selfcheck": run["selfcheck"],
    }
    return json.dumps(doc, allow_nan=False)


def _csv_row(netuid, legacy, observed, values):
    cells = {
        "sn": netuid,
        **legacy,
        **observed,
        "registered_at": max(observed["registered_at"], SITE_REGISTERED_AT_FLOOR),
        "low_price/price%": f"{observed['low_ratio_pct']:.4f}",
        "alpha_protocol": observed["alpha_protocol"] or 0,  # the site writes an exact zero as 0
        "alpha_in/alpha_held": legacy["alpha_ratio"],
        "alpha_burned%": f"{observed['alpha_burned_pct']:.4f}",
        "liq_price/price%": f"{observed['liq_ratio_pct']:.4f}",
        "miner_burn": f"{100 * values['MinerBurned'] / FRAC32:.4f}",
        "est_yield_per_4week%": None,  # model_pending
        "w2": observed["balancer_weight"],
    }
    return ["" if cells.get(column) is None else cells[column] for column in COLUMNS]


def render_csv(found):
    out = io.StringIO()
    rows_out = csv.writer(out, lineterminator="\n")
    rows_out.writerow(COLUMNS)
    rows_out.writerows(_csv_row(*row) for row in found)
    return out.getvalue()


def write(out_dir, snapshot, run, now):
    """Render both files first, then replace each one atomically; return (JSON path, rows written)."""
    found = rows(snapshot)
    texts = {
        "dtaostats.json": render_json(snapshot, found, run, now),
        "dtaostats.csv": render_csv(found),
    }
    for name, text in texts.items():
        replace_file(os.path.join(out_dir, name), text)
    return os.path.join(out_dir, "dtaostats.json"), len(found)


def replace_file(path, text):
    """Write text to a temp file in the same directory, then os.replace it over path."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)  # mkstemp creates 0600; the files are served to others
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise
