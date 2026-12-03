"""Build the JSON document for one block."""

from __future__ import annotations

import time
from typing import Sequence

from . import __version__, metrics
from .simulate import (
    GATE_BAR_INTERVAL,
    TWO32,
    TWO64,
    Frame,
    Scenario,
    Simulation,
    emission_for_issuance,
    fixed_fraction,
    gamma_minting,
)
from .snapshot import Snapshot

SCHEMA = 2
CHECKED_SPEC = 498  # the runtime this model was last verified against
LEGACY_HORIZON = 201_600  # the four weeks behind `yield_4wpct`
LEGACY_SCENARIO = "miners_sell"  # the previous site's estimate assumed miners sell what they earn


def build(
    snap: Snapshot, horizons: dict[str, int], scenarios: Sequence[Scenario], check: dict | None = None
) -> dict:
    """Current figures plus a projection per horizon and scenario.

    The top level keeps the previous layout: `time`, `block` and one `snN`
    object per subnet. Everything that is not a subnet lives under `meta`.
    `check` is the outcome of testing the model on this very block
    (`verify.Check.summary`), when the caller has one.
    """
    started = time.perf_counter()
    names = [scenario.name for scenario in scenarios]
    simulation = Simulation(snap, tuple(scenarios))
    share, gated = simulation.shares()
    order = simulation.netuids
    now = metrics.current(snap, {netuid: (float(share[0, j]), float(gated[0, j])) for j, netuid in enumerate(order)})
    frames = simulation.run(list(horizons.values()))
    projections = {label: metrics.projected(frames[blocks], order, names, now) for label, blocks in horizons.items()}

    network = _network(snap, now)
    network["locked_increase"] = _locked_increase(now, frames)
    network["root_yield_pct"] = {
        label: metrics.root_yield_pct(frames[blocks], names, snap.root_tao) for label, blocks in horizons.items()
    }
    document = {
        "time": snap.values["Now"] / 1000.0,
        "block": snap.block,
        "meta": {
            "schema": SCHEMA,
            "generator": f"dtaostats-python {__version__}",
            "block_hash": snap.block_hash,
            "spec_version": snap.values["LastRuntimeUpgrade"],
            "checked_spec_version": CHECKED_SPEC,
            "check": check,
            "horizons": horizons,
            "scenarios": {
                scenario.name: {
                    "miners_sell": scenario.miners_sell,
                    "owner_sell": scenario.owner_sell,
                    "root_sell": scenario.root_sell,
                }
                for scenario in scenarios
            },
            "network": network,
        },
    }
    legacy = _legacy_yield(horizons, names)
    for netuid in sorted(now):
        subnet = now[netuid]
        subnet["proj"] = {label: projection[netuid] for label, projection in projections.items()}
        if legacy:
            label, scenario, scale = legacy
            subnet["yield_4wpct"] = subnet["proj"][label][scenario]["net_yield_pct"] * scale
        document[f"sn{netuid}"] = subnet
    document["meta"]["seconds"] = round(time.perf_counter() - started, 3)
    return document


def _network(snap: Snapshot, now: dict[int, dict]) -> dict:
    """Figures for the network as a whole. Rates are per block, in TAO."""
    values = snap.values
    subnets = now.values()
    price_sum = sum(subnet["moving_price"] for subnet in subnets if subnet["emits"])
    return {
        "subnets": len(now),
        "tao_issuance": values["TotalIssuance"] / metrics.RAO,
        "block_emission": emission_for_issuance(values["TotalIssuance"]) / metrics.RAO,
        "root_tao": snap.root_tao / metrics.RAO,
        "tao_weight": fixed_fraction(values["TaoWeight"]),
        "tao_in": sum(subnet["tao_in"] for subnet in subnets),
        "tao_locked": sum(subnet["tao_locked"] for subnet in subnets),
        # What the last coinbase did.
        "tao_emission": sum(subnet["tao_emission"] for subnet in subnets),
        "chain_buy": sum(subnet["chain_buy"] for subnet in subnets),
        # Alpha burned, recycled or withheld from miners, valued at each subnet's price.
        "burned_tao": sum(
            subnet["alpha_out_emission"] * subnet["burnpct"] * subnet["trading_price"]
            for subnet in subnets
            if subnet["emits"]
        ),
        "moving_price_sum": price_sum,
        "root_sell": price_sum > 1.0,  # root dividends are recycled while this is false
        "gamma_minting": gamma_minting(snap),  # gamma shares wait unconverted while this is false
        "gate_bar": values["EmissionGateBar"] / TWO64,
        "gate_rank": values["EmissionBarRank"],
        "gate_quantile": values["EmissionBarQuantile"] / TWO64,
        "gate_exponent": values["EmissionGateExponent"] / TWO64,
        "gate_update_in": GATE_BAR_INTERVAL - snap.block % GATE_BAR_INTERVAL,
        "moving_alpha": values["SubnetMovingAlpha"] / TWO32,
        "immunity_period": values["NetworkImmunityPeriod"],
        "max_epochs_per_block": values["MaxEpochsPerBlock"],
    }


def _locked_increase(now: dict[int, dict], frames: dict[int, Frame]) -> float | None:
    """Average growth per block of the locked TAO, over the shortest horizon in the first scenario."""
    if not frames:
        return None
    blocks = min(frames)
    locked_now = sum(subnet["tao_locked"] for subnet in now.values())
    return (metrics.locked_tao(frames[blocks])[0] - locked_now) / blocks


def _legacy_yield(horizons: dict[str, int], scenarios: list[str]) -> tuple[str, str, float] | None:
    """Where `yield_4wpct` comes from: (horizon label, scenario, scale to four weeks)."""
    if not horizons:
        return None
    scenario = LEGACY_SCENARIO if LEGACY_SCENARIO in scenarios else scenarios[0]
    for label, blocks in horizons.items():
        if blocks == LEGACY_HORIZON:
            return label, scenario, 1.0
    label = max(horizons, key=horizons.get)  # no four-week horizon: scale the longest one
    return label, scenario, LEGACY_HORIZON / horizons[label]
