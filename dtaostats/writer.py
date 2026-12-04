"""dtaostats.json and dtaostats.csv: today's layout plus the OBSERVED-H group, written atomically.

JSON: `time` (the write time), `block`, one `sn<netuid>` object per started non-root subnet in ascending price,
each with today's 15 keys flat, every new number in `observed` and the row's `drain_note`; then the new top-level
keys, `totals`, `next` and a closed `meta`. The legacy keys follow the modelling choices (dtaostats.choices); `next`
(PROJECTED-H+1) is written only when the emission terms use a refreshed gate bar, and holds that bar; a row's
`sim` (SIMULATED) group is the chain forecast's (forecast.publish), with `sim_undefined` naming why any of its cells
is null, when the file shows a finished run; meta.forecast names that run.
CSV: today's 48 columns and `trading_price`, then every forecast cell of the `sim` group under its JSON path
(`sim.<output>.<horizon>.<cell>`, forecast.publish.columns), then `block` and `sim.run_id` in every row, then every
`observed` column under its JSON group path (`observed.<key>`, `observed.etao.<part>`), so no header name repeats and
each column carries its label; `drain_note` comes last. A forecast cell is the JSON's number in Python's shortest
round-trip text; an empty cell is a JSON null. The forecast also fills today's forecast columns (the price drops,
net_yield_per_4week% and est_yield_per_4week%: forecast.legacy) from the same run.
"""

import csv
import io
import json
import logging
import os
import tempfile
import time

from . import __version__, choices
from .chain.buys import injection_terms
from .chain.emission import Subnet, issuance_emission
from .chain.etao import accrue_split, canonical_weights
from .chain.fixed import U64_MAX, udiv, umul, whole_rao
from .chain.gate import gate_and_awards
from .fields import (ROOT_ZERO, drain_note, legacy_inputs, not_started, observed_yields, own_miner_share,
                     root_weight, site_metrics, site_yields, subnet_fields, yield_base)
from .forecast import publish
from .selfcheck import spot_bits

log = logging.getLogger("dtaostats")

RAO = 10**9
PERQUINTILL = 10**18  # Swap.SwapBalancer quote weight parts
FRAC32 = 1 << 32  # I96F32 / U96F32 fraction bits
FRAC64 = 1 << 64  # U64F64 fraction bits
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
    "alpha_emission", "alpha_injected", "chain_buy_tao", "tao_emission", "emission_share", "gate", "etao",
    "eq_price", "low_ratio_pct", "liq_ratio_pct", "alpha_burned_pct",
    "yield_per_day", "yield_per_week", "yield_per_4week", "yield_per_year",
    "alpha_out_unburned", "alpha_burned_counter", "root_prop_stored", "burn_share",
    "tao_in_rao", "alpha_in_rao", "alpha_out_rao", "alpha_held_rao", "alpha_burned_rao", "alpha_protocol_rao",
    "alpha_emission_rao", "alpha_injected_rao", "chain_buy_tao_rao", "tao_emission_rao",
    "tao_reservoir_rao", "alpha_reservoir_rao",
    "trading_price_bits", "root_prop_bits", "moving_price_bits", "balancer_weight_bits",
    "emission_share_bits", "gate_bits",
)
ETAO_PARTS = ("burn", "recycle", "owner", "validator", "miner", "gamma")
ETAO_KEYS = ETAO_PARTS + tuple(f"{part}_rao" for part in ETAO_PARTS)
OBSERVED_COLUMNS = tuple(
    f"observed.{column}" for key in OBSERVED_KEYS
    for column in ([f"etao.{name}" for name in ETAO_KEYS] if key == "etao" else [key])
)
RUN_COLUMNS = ("block", "sim.run_id")  # in every row: the file's block and the forecast run it shows


def columns(horizons=publish.DEFAULT_HORIZONS):
    """The CSV header for HORIZONS `horizons`: today's 48 columns and trading_price, the forecast's columns
    (forecast.publish.columns), block and sim.run_id, every observed column, then drain_note."""
    return (LEGACY_COLUMNS + ("trading_price",) + tuple(publish.columns(horizons)) + RUN_COLUMNS + OBSERVED_COLUMNS
            + ("drain_note",))


COLUMNS = columns()  # the header with the default HORIZONS

LABELS = {"observed": "OBSERVED-H", "next": "PROJECTED-H+1 pre-drain", "sim": "SIMULATED"}
ALPHA_HELD_SOURCE = {  # meta.alpha_held_source, by ALPHA_HELD
    "site": "TotalAlphaStaked + SubnetProtocolAlpha: the alpha staked on the subnet plus the protocol's alpha, "
            "as the site counts it",
    "unburned": "SubnetAlphaOut - AlphaAssets.AlphaBurned: the subnet's outstanding alpha less the burned-alpha "
                "counter",
}
MODEL_PENDING = ("yield_4wpct", "root_sell_tao_per_block")  # null until the forecast reaches 4 weeks and 1 day
SELL_SCENARIO = {"yield_4wpct": "root_miner", "new_default": "none"}


def etao_split(alpha_out_q32, weights, gamma_targets):
    """{part: rao} of one block's alpha_out: chain.etao.accrue_split's slot amounts, before root's carve.

    weights = SubnetEmissionWeights (5 slots in u64::MAX parts; a short vector is zero-padded, absent =
    the default), gamma_targets = SubnetGammaEmission ((target netuid, parts) pairs). Each slot and the
    summed gamma parts are a U96F32 fraction of the whole alpha_out, floored to rao (run_coinbase.rs:313-392).
    Root's part comes out of the validator slot later in the hook, from the issuance after the pool step
    (emission_weights.rs:376-392); `validator` is the whole slot.
    """
    slots = canonical_weights() if weights is None else (tuple(weights) + (0,) * 5)[:5]
    gamma = min(U64_MAX, sum(parts for _, parts in gamma_targets))
    return {part: whole_rao(umul(alpha_out_q32, udiv(parts, U64_MAX, 32), 32))
            for part, parts in zip(ETAO_PARTS, slots + (gamma,))}


def emission_terms(snapshot):
    """(bar, {netuid: emission_share, gate, tao_emission_rao, etao, validator_alpha_rao}) for the subnets in the
    emit set.

    The chain's own functions (dtaostats.chain) on the state at H, which is the input of the block-start
    hook of H+1 (block_step.rs:21-31): emission.issuance_emission (the minted credit, from TotalIssuance
    capped by Balances.TotalIssuance, and each subnet's alpha schedule), gate.gate_and_awards (EMA shares,
    the MinerBurned discount, the Hill gate with EmissionGateBar / BarRank / BarQuantile / GateExponent,
    the enable switch), buys.injection_terms (the participant alpha_out), etao_split and validator_alpha.
    A subnet outside the emit set (subnet_emissions.rs:21-31) has no entry: the hook gives it nothing.
    bar = the EmissionGateBar those terms use: H's stored bar, or the one the hook refreshes first
    (every 360 blocks, or while the stored bar is 0: subnet_emissions.rs:399,418-425).
    """
    g = snapshot.globals
    supply = dict(total_issuance=g["TotalIssuance"], balances_total_issuance=g["Balances.TotalIssuance"])
    credit = issuance_emission(snapshot.block, alpha_in=0, alpha_out=0, alpha_reservoir=0, **supply)  # alpha unused
    rows = {
        netuid: Subnet(
            networks_added=values["NetworksAdded"], first_emission=values["FirstEmissionBlockNumber"],
            subtoken_enabled=values["SubtokenEnabled"], registration_allowed=values["NetworkRegistrationAllowed"],
            emission_enabled=values["SubnetEmissionEnabled"], mechanism=values["SubnetMechanism"],
            moving_price=values["SubnetMovingPrice"], miner_burned=values["MinerBurned"],
        )
        for netuid, values in snapshot.subnets.items()
    }
    step = gate_and_awards(
        snapshot.block, rows, credit_rao=int(credit["next"]["block_credit_rao"]), bar=g["EmissionGateBar"],
        rank=g["EmissionBarRank"], quantile=g["EmissionBarQuantile"], exponent=g["EmissionGateExponent"],
    )["next"]
    terms = {}
    for netuid, award in step["subnets"].items():
        values = snapshot.subnets[netuid]
        pool = dict(alpha_in=values["SubnetAlphaIn"], alpha_out=values["SubnetAlphaOut"],
                    alpha_reservoir=values["Swap.BalancerAlphaReservoir"])
        alpha = issuance_emission(snapshot.block, **pool, **supply)["next"]["alpha_emission_rao"]
        budget = injection_terms(
            snapshot.block, tao_award_q32=award["tao_award_q32"], alpha_emission_rao=int(alpha),
            spot_q64=spot_bits(values), root_tao=snapshot.root["SubnetTAO"], tao_weight_parts=g["TaoWeight"],
            **pool,
        )
        terms[netuid] = {
            "emission_share": award["emission_share"],
            # None for a zero demand share, whatever the bar: the chain computes no factor for it
            # (subnet_emissions.rs:475, :483); with a zero bar gate.apply_gate would return 1.0 here
            "gate": None if award["demand_share"] == 0 else award["gate"],
            "tao_emission_rao": int(award["tao_emission_rao"]),
            "etao": etao_split(budget["alpha_out_q32"], values["SubnetEmissionWeights"],
                               values["SubnetGammaEmission"]),
            "validator_alpha_rao": validator_alpha(snapshot, values, budget, step["root_allowed"]),
        }
    return step["emission_gate_bar"], terms


ACCRUAL_STATE = {  # chain.etao.accrue_split's state names -> the snapshot fields
    "SubnetAlphaOut": "SubnetAlphaOut", "PendingServerEmission": "PendingServerEmission",
    "PendingValidatorEmission": "PendingValidatorEmission", "PendingRootAlphaDivs": "PendingRootAlphaDivs",
    "PendingGammaEmission": "PendingGammaEmission", "PendingOwnerCut": "PendingOwnerCut",
    "SubnetOwnerCutAccrued": "SubnetOwnerCutAccrued", "TotalAlphaIssuance": "AlphaAssets.TotalAlphaIssuance",
    "AlphaBurned": "AlphaAssets.AlphaBurned", "AlphaRecycled": "AlphaAssets.AlphaRecycled",
}


def validator_alpha(snapshot, values, budget, root_allowed):
    """The alpha rao that H+1's hook adds to PendingValidatorEmission: chain.etao.accrue_split's validator leg after
    root's carve (the validator slot of the whole alpha_out, less root's share; the validator take is paid later, out
    of this pending amount), run_coinbase.rs:313-406.

    Root's share uses the subnet's alpha issuance after the pool step (alpha_in + reservoir + alpha_out), which takes
    in the injected alpha (budget alpha_in_q32): it enters the reservoir and the pool releases part of it. A chain buy
    moves alpha from the pool to alpha_out and leaves the sum; whether the buy and the TAO injection resolve does not
    change it (chain.buys._pool_branch). So the leg is exact from H's state, on every funding branch.
    """
    split = accrue_split(
        snapshot.block, alpha_out_q32=budget["alpha_out_q32"], weights=values["SubnetEmissionWeights"],
        gamma_targets=values["SubnetGammaEmission"], root_allowed=root_allowed, root_tao=snapshot.root["SubnetTAO"],
        tao_weight_parts=snapshot.globals["TaoWeight"], alpha_in=values["SubnetAlphaIn"],
        alpha_reservoir=values["Swap.BalancerAlphaReservoir"] + whole_rao(budget["alpha_in_q32"]),
        state={name: values[field] for name, field in ACCRUAL_STATE.items()},
    )
    return int(split["split_alpha_rao"]["validator_local"])


def subnet_metrics(row, refund_block, inputs):
    """fields.site_metrics on one subnet's direct fields (fields.subnet_fields) and its legacy inputs
    (fields.legacy_inputs: alpha_out, alpha_held, alpha_burned and the miner share as the choices pick them),
    amounts in rao. MinerBurned is a U96F32 fraction.
    """
    return site_metrics(
        tao_in=row["tao_in"], alpha_in=row["alpha_in"], alpha_out=inputs["alpha_out"],
        alpha_held=inputs["alpha_held"], alpha_burned=inputs["alpha_burned"],
        alpha_protocol=row["alpha_protocol"], weight=(row["quote"], PERQUINTILL),
        registered_at=row["registered_at"], refund_block=refund_block,
        miner_burned=row["miner_burned"] / FRAC32, miner_slot=inputs["miner_share"], unit=RAO,
    )


def subnet_record(values, refund_block, terms=None, gamma_arrears=0, netuid=0, chosen=choices.DEFAULT,
                  weighted_root=0.0):
    """(today's 15 keys, the `observed` group, the site_metrics fields) of one subnet.

    terms = this subnet's emission_terms entry; None outside the emit set, where the TAO emission, the
    share, every etao part and the validator alpha are 0 and there is no gate factor (no `gate` / `gate_bits`
    keys). gamma_arrears = the subnet's UnconvertedGammaEmission summed over its targets, alpha rao. netuid picks
    the site's alpha_out patch; chosen = the run's choices; weighted_root = R w of the site's root_prop
    (fields.root_weight).

    The legacy keys alpha_out, alpha_held, alpha_burned, root_prop and burnpct, every legacy key and column made
    from them, the observed alpha_held_rao and ratios eq_price, low_ratio_pct, liq_ratio_pct and alpha_burned_pct,
    and today's four yield columns follow the choices (fields.legacy_inputs, fields.site_yields); `observed` carries
    the chain's own numbers (alpha_out_rao, alpha_out_unburned, alpha_burned_counter, root_prop_stored, burn_share
    and the observed yields) whatever the choices. trading_price is the chain's spot (chain.amm.spot, with the subnet's mechanism:
    1.0 when it is not 1), the same U64F64 bits as observed.trading_price_bits, / 2^64. A ratio site_metrics names
    undefined keeps its 0.0 in the legacy keys (and today's CSV columns) and is null in `observed`; so does a
    negative alpha_held itself (legacy alpha_held 0.0, observed alpha_held_rao null). The observed yields are null
    when their base S0 <= 0, and a yield column is an empty cell when its yield is undefined; site["undefined"]
    names each.
    """
    row = subnet_fields(values)
    inputs = legacy_inputs(netuid, row, chosen, weighted_root)
    site = subnet_metrics(row, refund_block, inputs)
    if terms is None:
        terms = {"emission_share": 0, "gate": None, "tao_emission_rao": 0, "etao": dict.fromkeys(ETAO_PARTS, 0),
                 "validator_alpha_rao": 0}
    yields, undefined = observed_yields(terms["validator_alpha_rao"], yield_base(row, gamma_arrears))
    site.update(yields)
    site["undefined"].update(undefined)
    if chosen.yield_base == "site":
        site["legacy_yields"], undefined = site_yields(row, inputs["site_root_prop"])
        site["undefined"].update(undefined)
    else:  # stake: the observed yields, named above when undefined
        site["legacy_yields"] = dict(yields)
    if inputs["root_prop"] is None:
        site["undefined"]["root_prop"] = ROOT_ZERO
    site["drain_note"] = drain_note(row)
    tao, alpha_in, alpha_out, burned = row["tao_in"], row["alpha_in"], row["alpha_out"], row["alpha_burned"]
    held = inputs["alpha_held"]
    protocol, quote = row["alpha_protocol"], row["quote"]
    spot = spot_bits(values)

    def defined(key):
        return None if key in site["undefined"] else site[key]

    legacy = {
        "price": site["price"],
        "trading_price": spot / FRAC64,
        "low_price": site["low_price"],
        "tao_in": tao / RAO,
        "alpha_in": alpha_in / RAO,
        "alpha_out": inputs["alpha_out"] / RAO,
        "alpha_held": 0.0 if "alpha_held" in site["undefined"] else held / RAO,
        "alpha_burned": inputs["alpha_burned"] / RAO,
        "alpha_ratio": site["alpha_ratio"],
        "tao_locked": site["tao_locked"],
        "tao_dereg_excess": site["tao_dereg_excess"],
        "liq_price": site["liq_price"],
        "root_prop": 0.0 if inputs["root_prop"] is None else inputs["root_prop"],
        "yield_4wpct": None,  # model_pending
        "burnpct": site["burnpct"],
    }
    tao_emission, share, gate = terms["tao_emission_rao"], terms["emission_share"], terms["gate"]
    etao = {part: amount / RAO for part, amount in terms["etao"].items()}
    etao.update((f"{part}_rao", str(amount)) for part, amount in terms["etao"].items())
    observed = {
        "moving_price": row["moving_price"] / FRAC32,
        "registered_at": row["registered_at"],
        "alpha_protocol": protocol / RAO,
        "balancer_weight": quote / PERQUINTILL,
        "fee_rate": row["fee_rate"],  # the raw u16, parts of 65535
        "emission_enabled": row["emission_enabled"],
        "alpha_emission": row["last_participant_alpha"] / RAO,
        "alpha_injected": row["last_pool_alpha"] / RAO,
        "chain_buy_tao": row["last_chain_buy_tao"] / RAO,
        "tao_emission": tao_emission / RAO,
        "emission_share": share / FRAC64,
        "gate": None if gate is None else gate / FRAC64,
        "etao": etao,
        "eq_price": defined("eq_price"),
        "low_ratio_pct": defined("low_ratio_pct"),
        "liq_ratio_pct": defined("liq_ratio_pct"),
        "alpha_burned_pct": defined("alpha_burned_pct"),
        **yields,
        "alpha_out_unburned": (alpha_out - burned) / RAO,
        "alpha_burned_counter": burned / RAO,
        "root_prop_stored": row["root_prop"] / FRAC32,
        "burn_share": own_miner_share(row) * (row["miner_burned"] / FRAC32),  # as burnpct with BURN_PCT=slot
        "tao_in_rao": str(tao),
        "alpha_in_rao": str(alpha_in),
        "alpha_out_rao": str(alpha_out),
        "alpha_held_rao": None if "alpha_held" in site["undefined"] else str(held),
        "alpha_burned_rao": str(burned),
        "alpha_protocol_rao": str(protocol),
        "alpha_emission_rao": str(row["last_participant_alpha"]),
        "alpha_injected_rao": str(row["last_pool_alpha"]),
        "chain_buy_tao_rao": str(row["last_chain_buy_tao"]),
        "tao_emission_rao": str(tao_emission),
        "tao_reservoir_rao": str(row["tao_reservoir"]),
        "alpha_reservoir_rao": str(row["alpha_reservoir"]),
        "trading_price_bits": str(spot),  # the chain's U64F64 spot (chain.amm.spot)
        "root_prop_bits": str(row["root_prop"]),
        "moving_price_bits": str(row["moving_price"]),
        "balancer_weight_bits": str(quote),
        "emission_share_bits": str(share),
        "gate_bits": None if gate is None else str(gate),
    }
    if gate is None:  # gate is a number in the schema: no factor, no key
        del observed["gate"], observed["gate_bits"]
    return legacy, observed, site


def rows(snapshot, terms=None, chosen=choices.DEFAULT):
    """[(netuid, legacy, observed, site, values)] of the started non-root subnets (fields.snapshot_fields)
    in today's order: ascending price. terms = emission_terms(snapshot)[1], computed when not given; chosen = the
    run's choices."""
    skip = set(not_started(snapshot))
    refund_block = snapshot.globals["TaoInRefundDeploymentBlock"]
    if terms is None:
        _, terms = emission_terms(snapshot)
    arrears = {}
    for (source, _), amount in snapshot.unconverted_gamma.items():
        arrears[source] = arrears.get(source, 0) + amount
    weighted_root = root_weight(snapshot.root["SubnetTAO"], snapshot.globals["TaoWeight"])
    found = [(netuid, *subnet_record(values, refund_block, terms.get(netuid), arrears.get(netuid, 0), netuid, chosen,
                                     weighted_root), values)
             for netuid, values in snapshot.subnets.items() if netuid not in skip]
    return sorted(found, key=lambda row: (row[1]["price"], row[0]))


def _iso_ms(ms):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ms // 1000)) + f".{ms % 1000:03d}Z"


def totals(snapshot, found, sim=None):
    """tao_in_total: the TAO in the pools of the written rows; root_sell_tao_observed_rao: the sum of
    SubnetRootSellTao at H over root and every subnet, each netuid once (root once, from snapshot.root, also when
    the subnets hold netuid 0 too); root_sell_tao_per_block: the forecast's (sim: forecast.publish.View), None
    without one."""
    every = {**snapshot.subnets, 0: snapshot.root}
    root_sell = sum(values["SubnetRootSellTao"] for values in every.values())
    return {
        "tao_in_total": sum(values["SubnetTAO"] for *_, values in found) / RAO,
        "root_sell_tao_observed_rao": str(root_sell),
        "root_sell_tao_per_block": None if sim is None else sim.root_sell(),
    }


def render_json(snapshot, found, run, now, bar):
    """run: the run's counters (calls ... wall_seconds), its selfcheck and, when the program hands them, its
    settings and choices; now: the write time; bar: the EmissionGateBar of the emission terms. When it is not H's
    stored bar (a refresh block), the top-level `next` (PROJECTED-H+1, complete: its one key) shows it. run["sim"]
    (forecast.publish.View; none when absent) gives each row its `sim` group and yield_4wpct,
    totals.root_sell_tao_per_block and the forecast's meta keys."""
    sim = run.get("sim") or publish.View(snapshot.block)
    chosen = run.get("choices", {})
    doc = {"time": now, "block": snapshot.block}
    for netuid, legacy, observed, site, values in found:
        row = {**legacy, "observed": observed, "drain_note": site["drain_note"]}
        row["yield_4wpct"] = sim.legacy(netuid, values["NetworkRegisteredAt"], chosen)["yield_4wpct"]
        group = sim.sim(netuid, values["NetworkRegisteredAt"])
        if group is not None:
            row["sim"] = group
            row["sim_undefined"] = sim.undefined(netuid, values["NetworkRegisteredAt"])
        doc[f"sn{netuid}"] = row
    doc.update(
        emission_gate_bar=snapshot.globals["EmissionGateBar"] / FRAC64,
        emission_gate_bar_bits=str(snapshot.globals["EmissionGateBar"]),
        emission_bar_rank=snapshot.globals["EmissionBarRank"],
        block_emission=snapshot.block_emission / RAO,
        block_emission_rao=str(snapshot.block_emission),
        dereg_next=snapshot.subnet_to_prune,
        totals=totals(snapshot, found, sim),
    )
    if bar != snapshot.globals["EmissionGateBar"]:
        doc["next"] = {"EmissionGateBar": str(bar)}
    missing = {"yield_4wpct": any(doc[f"sn{netuid}"]["yield_4wpct"] is None for netuid, *_ in found),
               "root_sell_tao_per_block": doc["totals"]["root_sell_tao_per_block"] is None}
    pending = [key for key in MODEL_PENDING if missing[key]] + ([] if sim.complete else ["sim"])
    doc["meta"] = {
        "block": snapshot.block,
        "hash": snapshot.block_hash,
        "time": _iso_ms(snapshot.globals["Timestamp.Now"]),
        "spec_version": snapshot.spec_version,
        "spec_warning": run.get("spec_warning"),  # set when the runtime is not the one the layouts are written for
        **{key: run[key] for key in ("calls", "requests", "bytes_up", "bytes_down", "http_seconds",
                                     "wall_seconds")},
        **sim.meta(),  # sim_s, horizons, sim_block, sim_age_blocks, sim_labels
        "forecast": sim.forecast(),  # the run every row shows: run_id, base_block, step_k ...; null with none
        "step": sim.step_k,
        "sell_scenario": SELL_SCENARIO,
        "oracle": "maintained",
        "version": __version__,
        "labels": LABELS,
        "not_started": not_started(snapshot),
        "model_pending": pending,
        "rejected_lots": {},  # per scenario, the count of burned claim slices: no simulation, no scenario
        "alpha_held_source": ALPHA_HELD_SOURCE[choices.parse(run.get("choices", {})).alpha_held],
        "selfcheck": run["selfcheck"],
        # the run's settings and the modelling choices, when the run hands them (every run of the program does)
        **{key: run[key] for key in ("settings", "choices") if key in run},
    }
    return json.dumps(doc, allow_nan=False)


def _csv_row(netuid, legacy, observed, site, values, forecast=None, group=None, block=None, run_id=None,
             header=COLUMNS):
    """One CSV row: today's columns from the legacy keys and site_metrics (TH, TH0f, the trade model; the OPEN
    ones empty), with today's text rules; then the `observed` group as JSON writes it, under `observed.` names.
    forecast: the row's forecast columns (forecast.legacy.cells), in today's 4-decimal text; empty cells without one.
    group: the row's `sim` group as the JSON writes it, under its `sim.` paths (csv writes a float as its shortest
    round-trip text); block and run_id: the file's block and its forecast's run id."""
    cells = {
        "sn": netuid,
        **site,
        **legacy,
        "registered_at": max(observed["registered_at"], SITE_REGISTERED_AT_FLOOR),
        "low_price/price%": f"{site['low_ratio_pct']:.4f}",
        "alpha_protocol": observed["alpha_protocol"] or 0,  # the site writes an exact zero as 0
        "alpha_in/alpha_held": legacy["alpha_ratio"],
        "alpha_burned%": f"{site['alpha_burned_pct']:.4f}",
        "liq_price/price%": f"{site['liq_ratio_pct']:.4f}",
        "miner_burn": f"{site['miner_burn']:.4f}",
        # today's 4-decimal text (YIELD_BASE); an empty cell when the yield is undefined
        **{f"{key}%": None if value is None else f"{value:.4f}" for key, value in site["legacy_yields"].items()},
        "est_yield_per_4week%": None,  # the forecast's (next line); empty without one
        **{column: None if value is None else f"{value:.4f}" for column, value in (forecast or {}).items()},
        "w2": observed["balancer_weight"],
        **{f"observed.{key}": value for key, value in observed.items() if key != "etao"},
        **{f"observed.etao.{key}": value for key, value in observed["etao"].items()},
        **{f"sim.{name}.{horizon}.{cell}": value for name, by_horizon in (group or {}).items()
           for horizon, found in by_horizon.items() for cell, value in found.items()},
        "block": block,
        "sim.run_id": run_id,
    }
    return ["" if cells.get(column) is None else cells[column] for column in header]


def render_csv(found, sim=None, chosen=None, block=None):
    """sim: the forecast the JSON shows (forecast.publish.View), or None; chosen: meta.choices; block: the file's
    block, in every row."""
    header = columns(publish.DEFAULT_HORIZONS if sim is None else sim.horizons)
    run_id = None if sim is None else sim.run_id
    out = io.StringIO()
    rows_out = csv.writer(out, lineterminator="\n")
    rows_out.writerow(header)
    for row in found:
        registered = row[-1]["NetworkRegisteredAt"]
        forecast = None if sim is None else sim.legacy(row[0], registered, chosen or {})
        group = None if sim is None else sim.sim(row[0], registered)
        rows_out.writerow(_csv_row(*row, forecast, group, block, run_id, header))
    return out.getvalue()


def undefined_ratios(found):
    """'sn<netuid> <denominator>: <outputs>' joined by '; ', in netuid order, for the rows that have an undefined
    site_metrics ratio; "" when none has."""
    parts = []
    for netuid, *_, site, _ in sorted(found, key=lambda row: row[0]):
        outputs = {}
        for output, why in site["undefined"].items():
            outputs.setdefault(why, []).append(output)
        parts += [f"sn{netuid} {why}: {', '.join(names)}" for why, names in outputs.items()]
    return "; ".join(parts)


def write(out_dir, snapshot, run, now, terms=None):
    """Render both files first, then replace each one atomically; return (JSON path, rows written).
    terms = emission_terms(snapshot), computed when not given. One WARN line a run names every undefined ratio.
    run["choices"] = the run's choices as meta.choices records them (choices.Choices.as_meta; the defaults when
    absent); when it is given, the JSON records every choice, filled in with the defaults. The caller's run is not
    changed."""
    chosen = choices.parse(run.get("choices", {}))
    if "choices" in run:
        run = {**run, "choices": chosen.as_meta()}
    bar, terms = emission_terms(snapshot) if terms is None else terms
    found = rows(snapshot, terms, chosen)
    undefined = undefined_ratios(found)
    if undefined:
        log.warning("undefined ratios (legacy 0.0 or an empty yield cell, observed null): %s", undefined)
    texts = {
        "dtaostats.json": render_json(snapshot, found, run, now, bar),
        "dtaostats.csv": render_csv(found, run.get("sim"), run.get("choices"), snapshot.block),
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
