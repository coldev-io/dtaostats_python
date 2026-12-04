"""Writer tests. tests/fixtures/dtaostats-io/ holds excerpts of today's site files (see tests/fixtures/README.md)."""

import csv
import dataclasses
import io
import json
import logging
import os

import pytest

from dtaostats import __version__, fields, reads, writer
from dtaostats.chain.emission import alpha_issuance, schedule
from dtaostats.chain.etao import accrue_split
from dtaostats.chain.fixed import Q32, Q64, U64_MAX
from dtaostats.forecast import publish
from dtaostats.reads import Snapshot
from .fakes import FIXTURES, SELFCHECK_NETUID
from .test_main import golden_run

RAO = 10**9
QUARTER = U64_MAX // 4  # 4 slot parts: a U96F32 fraction of 2^30 - 1, just under 1/4
SITE = FIXTURES / "dtaostats-io"
CAPTURE = FIXTURES / "dtaostats-io-044910Z"  # the site's own files at golden block 2 (9,631,888)
VALUES = {
    "SubnetTAO": 300 * RAO,
    "SubnetAlphaIn": 1000 * RAO,
    "SubnetAlphaOut": 600 * RAO,
    "AlphaAssets.AlphaBurned": 100 * RAO,
    "SubnetProtocolAlpha": 5 * RAO,
    "TotalAlphaStaked": 495 * RAO,  # the site's alpha_held: 495 + 5 = 500 = 600 - 100, the chain's counters
    "Swap.SwapBalancer": 4 * 10**17,
    "Swap.FeeRate": 65_535,
    "RootProp": 1 << 31,
    "MinerBurned": 1 << 32,
    "SubnetMovingPrice": -(1 << 30),
    "NetworkRegisteredAt": 7,
    "SubnetEmissionEnabled": False,
    "SubnetAlphaOutEmission": 2 * RAO,
    "SubnetAlphaInEmission": 3 * RAO,
    "SubnetExcessTao": 1 << 70,
    "FirstEmissionBlockNumber": 8,
    "SubtokenEnabled": True,
    "Swap.BalancerTaoReservoir": 11,
    "Swap.BalancerAlphaReservoir": 12,
    "SubnetRootSellTao": 7 * RAO,
    "SubnetMechanism": 1,
    "SubnetEpochConsensus": "Yuma",
    "NetworksAdded": True,
    "NetworkRegistrationAllowed": True,
    "SubnetEmissionWeights": (0, 0, QUARTER, QUARTER, U64_MAX - 2 * QUARTER),
    "SubnetGammaEmission": (),
    "Tempo": 360,
    "LastMechansimStepBlock": 9_631_700,
    "SubnetTaoInEmission": 4 * RAO,
    **dict.fromkeys(("PendingServerEmission", "PendingValidatorEmission", "PendingRootAlphaDivs", "PendingOwnerCut",
                     "PendingGammaEmission", "SubnetOwnerCutAccrued", "AlphaAssets.TotalAlphaIssuance",
                     "AlphaAssets.AlphaRecycled"), 0),
}
UNDEFINED = "undefined ratios (legacy 0.0 or an empty yield cell, observed null): "  # the one WARN line's prefix
GLOBALS = {"TaoInRefundDeploymentBlock": 10, "EmissionGateBar": 1 << 62, "EmissionBarRank": 32,
           "Timestamp.Now": 1_796_183_253_104, "TotalIssuance": 0, "Balances.TotalIssuance": 0,
           "TaoWeight": U64_MAX, "EmissionBarQuantile": 3 << 62, "EmissionGateExponent": 3 << 64}
# One subnet's emission_terms entry: share 1/4, gate 3/4, 5 TAO, the slots of VALUES at 1 alpha, and 0.2 alpha of
# validator alpha after root's share.
TERMS = {"emission_share": 1 << 62, "gate": 3 << 62, "tao_emission_rao": 5 * RAO,
         "etao": {"burn": 0, "recycle": 0, "owner": 249_999_999, "validator": 249_999_999,
                  "miner": 500_000_000, "gamma": 0},
         "validator_alpha_rao": 200_000_000}
S0 = (600 - 5 - 100) * RAO  # VALUES: alpha_out - protocol - AlphaBurned, no pending emission, no gamma arrears
RUN = {"calls": 3, "requests": 13, "bytes_up": 100, "bytes_down": 900, "http_seconds": 0.5,
       "wall_seconds": 3.5, "selfcheck": {"netuid": 5, "ok": True, "mismatches": 0}}
# alpha_held and alpha_burned from the chain's two counters, SubnetAlphaOut and AlphaAssets.AlphaBurned
COUNTERS = {**RUN, "choices": {"ALPHA_HELD": "unburned", "ALPHA_BURNED": "counter"}}
META_KEYS = [
    "block", "hash", "time", "spec_version", "spec_warning", "calls", "requests", "bytes_up", "bytes_down",
    "http_seconds", "wall_seconds", "sim_s", "horizons", "sim_block", "sim_age_blocks", "sim_labels", "forecast",
    "step", "sell_scenario",
    "oracle", "version", "labels", "not_started",
    "model_pending", "rejected_lots", "alpha_held_source", "selfcheck",
]


def snapshot(subnets, **globals_):
    return Snapshot(
        block=9_631_806, block_hash="0xabc", spec_version=497, globals={**GLOBALS, **globals_},
        root={"SubnetRootSellTao": 1, "SubnetTAO": 100 * RAO},
        subnets=subnets, alpha_prices={}, block_emission=500_000_000, subnet_to_prune=None, selfcheck={},
    )


def test_legacy_keys_are_todays():
    site = json.loads((SITE / "dtaostats.json").read_text())
    assert writer.LEGACY_KEYS == tuple(site["sn86"])


def test_legacy_columns_are_todays():
    with open(SITE / "dtaostats.csv", newline="") as f:
        assert writer.LEGACY_COLUMNS == tuple(next(csv.reader(f)))


def test_the_written_golden_2_files_lead_with_the_sites_keys_and_columns_of_the_same_block(tmp_path):
    """Against the site's own capture of golden block 2: the written golden-2 JSON has the capture's 128 rows, and
    each row's first 15 keys are that row's keys there, in order; the written CSV's first 48 headers are the
    capture's."""
    files, _ = golden_run(tmp_path)
    ours = json.loads(files["dtaostats.json"])
    site = json.loads((CAPTURE / "dtaostats.json").read_text())
    rows = [key for key in site if key.startswith("sn")]
    assert len(rows) == 128 and set(rows) == {key for key in ours if key.startswith("sn")}
    assert sum(len(site[key]) == 15 and list(ours[key])[:15] == list(site[key]) for key in rows) == 128
    with open(CAPTURE / "dtaostats.csv", newline="") as f:
        header = next(csv.reader(f))
    assert len(header) == 48
    assert next(csv.reader(io.StringIO(files["dtaostats.csv"].decode())))[:48] == header


def site_day(alpha_emission, root_prop, staked):
    """The site's yield_per_day%: 0.41 of the alpha a block, less root's share, over the alpha staked (fields.py)."""
    return 100 * 7200 * alpha_emission * 0.41 * (1 - root_prop) / staked


def test_subnet_record_follows_the_default_choices():
    """T 300, A 1000, P 5, TotalAlphaStaked 495 (in TAO / alpha), R w 1600. The site's alpha_held Hd = 495 + 5 = 500,
    its alpha_burned = alpha_out - Hd = 100, its root_prop = 1600 / (1600 + 1000 + 600) = 1/2, its burnpct = 0.41 x
    MinerBurned 1 and its yields = 0.41 of the 2 alpha a block, less root's half, over the 495 staked."""
    legacy, observed, site = writer.subnet_record(VALUES, refund_block=10, terms=TERMS, weighted_root=1600.0)
    assert tuple(legacy) == writer.LEGACY_KEYS
    assert legacy == {
        "price": 0.3,
        "trading_price": 0.45,  # the chain's spot, trading_price_bits / 2^64: price x (1 - w2) / w2, w2 = 0.4
        "low_price": 300_000 / 1495**2,  # tao_locked / (A + Hd - P)
        "tao_in": 300.0,
        "alpha_in": 1000.0,
        "alpha_out": 600.0,
        "alpha_held": 500.0,
        "alpha_burned": 100.0,
        "alpha_ratio": 2.0,
        "tao_locked": 300_000 / 1495,  # T x A / (A + Hd - P)
        "tao_dereg_excess": 300 / 9,  # T - Hd x eq_price = 300 - 500 x 1.2e6 / 1500^2
        "liq_price": 0.6,  # T / Hd: registered at 7 <= TaoInRefundDeploymentBlock 10
        "root_prop": 0.5,
        "yield_4wpct": None,
        "burnpct": 0.41,  # the site's flat 0.41 miner share x MinerBurned 1
    }
    day = site_day(2, 0.5, 495)
    assert site["legacy_yields"] == {"yield_per_day": day, "yield_per_week": day * 7, "yield_per_4week": day * 28,
                                     "yield_per_year": day * 1461 / 4}
    assert site["drain_note"] is None
    assert tuple(observed) == writer.OBSERVED_KEYS
    assert observed == {
        "moving_price": -0.25,
        "registered_at": 7,
        "alpha_protocol": 5.0,
        "balancer_weight": 0.4,
        "fee_rate": 65_535,
        "emission_enabled": False,
        "alpha_emission": 2.0,
        "alpha_injected": 3.0,
        "chain_buy_tao": (1 << 70) / RAO,
        "tao_emission": 5.0,
        "emission_share": 0.25,
        "gate": 0.75,
        "etao": {"burn": 0.0, "recycle": 0.0, "owner": 0.249999999, "validator": 0.249999999, "miner": 0.5,
                 "gamma": 0.0, "burn_rao": "0", "recycle_rao": "0", "owner_rao": "249999999",
                 "validator_rao": "249999999", "miner_rao": "500000000", "gamma_rao": "0"},
        "eq_price": 1_200_000 / 1500**2,
        "low_ratio_pct": 100 * (300_000 / 1495**2) / 0.3,
        "liq_ratio_pct": 100 * 0.6 / 0.3,
        "alpha_burned_pct": 100 / 6,
        "yield_per_day": 100 * 7200 * 200_000_000 / S0,  # a / S0 over 7200 blocks
        "yield_per_week": 100 * 7200 * 7 * 200_000_000 / S0,
        "yield_per_4week": 100 * 7200 * 28 * 200_000_000 / S0,
        "yield_per_year": 100 * 7200 * 1461 * 200_000_000 / (4 * S0),
        "alpha_out_unburned": 500.0,
        "alpha_burned_counter": 100.0,
        "root_prop_stored": 0.5,
        "burn_share": 0.5,  # the own miner slot (2^63 + 1 parts: U96F32 fraction 1/2) x MinerBurned 1
        "tao_in_rao": "300000000000",
        "alpha_in_rao": "1000000000000",
        "alpha_out_rao": "600000000000",
        "alpha_held_rao": "500000000000",
        "alpha_burned_rao": "100000000000",
        "alpha_protocol_rao": "5000000000",
        "alpha_emission_rao": "2000000000",
        "alpha_injected_rao": "3000000000",
        "chain_buy_tao_rao": "1180591620717411303424",
        "tao_emission_rao": "5000000000",
        "tao_reservoir_rao": "11",
        "alpha_reservoir_rao": "12",
        # U64F64: weight ratio 0.6 / 0.4 = 1.5 exactly, times the floored 0.3, floored
        "trading_price_bits": str(((3 << 63) * ((300 << 64) // 1000)) >> 64),
        "root_prop_bits": str(1 << 31),
        "moving_price_bits": str(-(1 << 30)),
        "balancer_weight_bits": "400000000000000000",
        "emission_share_bits": str(1 << 62),
        "gate_bits": str(3 << 62),
    }


def test_outside_the_emit_set_the_emission_is_zero_and_there_is_no_gate():
    _, observed, _ = writer.subnet_record(VALUES, refund_block=10)
    assert "gate" not in observed and "gate_bits" not in observed
    assert (observed["tao_emission"], observed["tao_emission_rao"]) == (0.0, "0")
    assert (observed["emission_share"], observed["emission_share_bits"]) == (0.0, "0")
    assert observed["etao"] == {**dict.fromkeys(writer.ETAO_PARTS, 0.0),
                                **{f"{part}_rao": "0" for part in writer.ETAO_PARTS}}
    assert [observed[key] for key, *_ in fields.YIELDS] == [0.0] * 4  # no validator alpha; S0 > 0


def test_the_validator_alpha_is_the_validator_slot_less_roots_share():
    """With no root stake, root's share is 0 and the hook adds the whole validator slot (etao validator); with root
    stake, root takes its share of the slot first."""
    subnets = {4: EMITTING, 5: EMITTING}
    _, staked = writer.emission_terms(snapshot(subnets, EmissionGateBar=1 << 63))
    unstaked = dataclasses.replace(snapshot(subnets, EmissionGateBar=1 << 63), root={"SubnetTAO": 0})
    _, terms = writer.emission_terms(unstaked)
    assert terms[4]["validator_alpha_rao"] == terms[4]["etao"]["validator"] == 249_999_999
    assert 0 < staked[4]["validator_alpha_rao"] < 249_999_999


def test_a_yield_base_at_or_below_zero_leaves_the_yields_null_the_cells_empty_and_one_warn_line(tmp_path, caplog):
    """sn9's pending owner cut is its whole base (S0 = 495 - 495 = 0): its four observed yields are null (empty
    observed cells) and the run's one WARN line names them; sn4 keeps its numbers. Today's four yield columns are
    the site's yields over TotalAlphaStaked (YIELD_BASE=site, both rows the same), or the observed yields with
    YIELD_BASE=stake (sn9's cells empty)."""
    subnets = {4: VALUES, 9: {**VALUES, "PendingOwnerCut": 495 * RAO}}
    keys = [key for key, *_ in fields.YIELDS]
    day = site_day(2, 100 / 1700, 495)  # root's R w = 100 at TaoWeight 1: 100 / (100 + 1000 + 600)
    for base in ("site", "stake"):
        caplog.clear()
        caplog.set_level(logging.DEBUG)
        writer.write(str(tmp_path), snapshot(subnets), {**RUN, "choices": {"YIELD_BASE": base}}, 1_796_183_300.25)
        assert [(r.levelno, r.getMessage()) for r in caplog.records if r.levelno >= logging.WARNING] == [
            (logging.WARNING, f"{UNDEFINED}sn9 yield base S0 <= 0: " + ", ".join(keys))]
        doc = json.loads((tmp_path / "dtaostats.json").read_text())
        assert [doc["sn9"]["observed"][key] for key in keys] == [None] * 4
        sn4 = [doc["sn4"]["observed"][key] for key in keys]
        assert all(value > 0 for value in sn4)  # in the emit set: the hook adds validator alpha
        with open(tmp_path / "dtaostats.csv", newline="") as f:
            table = {row["sn"]: row for row in csv.DictReader(f)}
        assert [table["9"][f"observed.{key}"] for key in keys] == [""] * 4
        if base == "site":
            cells = [f"{value:.4f}" for value in (day, day * 7, day * 28, day * 1461 / 4)]
            assert [table[n][f"{key}%"] for n in ("4", "9") for key in keys] == cells * 2
        else:
            assert [table["9"][f"{key}%"] for key in keys] == [""] * 4
            assert [table["4"][f"{key}%"] for key in keys] == [f"{value:.4f}" for value in sn4]


def test_a_zero_demand_share_under_a_positive_bar_has_no_gate_key():
    _, observed, _ = writer.subnet_record(VALUES, refund_block=10, terms={**TERMS, "gate": None})
    assert tuple(observed) == tuple(key for key in writer.OBSERVED_KEYS if key not in ("gate", "gate_bits"))


def test_etao_split_takes_each_slot_and_the_summed_gamma_parts_of_the_whole_alpha_out():
    """run_coinbase.rs:313-392: every slot is a fraction of alpha_out; gamma parts are summed, then converted."""
    gamma = ((3, U64_MAX // 16), (9, U64_MAX // 16))
    split = writer.etao_split(1000 * Q32, (QUARTER, 0, 0, QUARTER), gamma)
    # floor(1000 x (2^30 - 1) / 2^32) = 249; the padded slots are 0; 2 x 1/16 summed = 1/8 - 2^-32 -> 124
    assert split == {"burn": 249, "recycle": 0, "owner": 0, "validator": 249, "miner": 0, "gamma": 124}
    assert writer.etao_split(8 * Q32, None, ()) == writer.etao_split(8 * Q32, writer.canonical_weights(), ())


EMITTING = {**VALUES, "SubnetEmissionEnabled": True, "MinerBurned": 0, "SubnetMovingPrice": 1 << 32}


def test_emission_terms_runs_the_chain_functions_on_the_state_at_h():
    """Two emitting subnets at the same moving price: demand shares 1/2. The bar 1/2 (no refresh: H+1 =
    9,631,807 is not a multiple of 360) gives theta / s = 1, so the Hill factor is exactly 1 / (1 + 1^3) =
    1/2 for both; renormalised, the shares stay 1/2 of the 1 TAO credit at TotalIssuance 0.
    Subnet 6 is outside the emit set (registration closed): no entry."""
    subnets = {4: EMITTING, 5: EMITTING, 6: {**EMITTING, "NetworkRegistrationAllowed": False}}
    _, terms = writer.emission_terms(snapshot(subnets, EmissionGateBar=1 << 63))
    assert sorted(terms) == [4, 5]
    assert [terms[n]["emission_share"] for n in (4, 5)] == [Q64 // 2, Q64 // 2]
    assert [terms[n]["gate"] for n in (4, 5)] == [Q64 // 2, Q64 // 2]
    assert [terms[n]["tao_emission_rao"] for n in (4, 5)] == [RAO // 2, RAO // 2]
    # alpha issuance 1600 alpha + 12 rao is far from a halving: alpha_out = 1 alpha
    assert terms[4]["etao"] == TERMS["etao"]
    assert terms[4]["validator_alpha_rao"] == terms[5]["validator_alpha_rao"] < terms[4]["etao"]["validator"]


def test_the_disabled_emission_switch_moves_the_share_to_the_enabled_subnets():
    """gate.gate_and_awards: a disabled subnet keeps its alpha (etao) but its TAO share goes to the others."""
    subnets = {4: EMITTING, 5: {**EMITTING, "SubnetEmissionEnabled": False}}
    _, terms = writer.emission_terms(snapshot(subnets, EmissionGateBar=1 << 63))
    assert [terms[n]["emission_share"] for n in (4, 5)] == [Q64, 0]
    assert [terms[n]["tao_emission_rao"] for n in (4, 5)] == [RAO, 0]
    assert terms[5]["etao"] == TERMS["etao"]


def test_on_a_bar_refresh_block_the_terms_use_the_new_bar_and_next_shows_it(tmp_path):
    """subnet_emissions.rs:399,418-425: H+1 = 9,631,800 is a multiple of 360, so H+1's hook first refreshes the
    bar to the rank-32 demand share (both are 1/2: the bar becomes 1/2), then gates with it: 1 / (1 + 1^3) = 1/2.
    The top level keeps H's stored bar 1/4; next.EmissionGateBar (PROJECTED-H+1) is the refreshed one."""
    snap = dataclasses.replace(snapshot({4: EMITTING, 5: EMITTING}), block=9_631_799)
    bar, terms = writer.emission_terms(snap)
    assert (bar, snap.globals["EmissionGateBar"]) == (1 << 63, 1 << 62)
    assert [terms[n]["gate"] for n in (4, 5)] == [Q64 // 2, Q64 // 2]
    writer.write(str(tmp_path), snap, RUN, 1_796_183_300.25)
    doc = json.loads((tmp_path / "dtaostats.json").read_text())
    assert (doc["emission_gate_bar"], doc["emission_gate_bar_bits"]) == (0.25, str(1 << 62))
    assert doc["next"] == {"EmissionGateBar": str(1 << 63)}
    assert list(doc)[-3:] == ["totals", "next", "meta"]
    assert doc["sn4"]["observed"]["gate"] == 0.5


def test_a_zero_demand_share_has_no_gate_even_when_the_bar_is_zero():
    """subnet_emissions.rs:475,483: a zero bar skips the gate (factor 1) and a zero share gets no factor. Both
    rows have moving price < 0, so every demand share is 0, the refresh finds no positive candidate and the bar
    stays 0. One rule for the gate keys: a zero demand share carries none, whatever the bar."""
    snap = snapshot({4: VALUES, 5: {**VALUES, "SubnetTAO": 900 * RAO}}, EmissionGateBar=0)
    bar, terms = writer.emission_terms(snap)
    assert bar == 0 and sorted(terms) == [4, 5]
    assert [terms[n]["emission_share"] for n in (4, 5)] == [0, 0]
    assert [terms[n]["gate"] for n in (4, 5)] == [None, None]
    for _, _, observed, _, _ in writer.rows(snap, terms):
        assert "gate" not in observed and "gate_bits" not in observed


def test_the_dereg_excess_is_int_zero_when_eq_price_is_not_above_price():
    held_more = {**VALUES, "SubnetAlphaOut": 1200 * RAO, "TotalAlphaStaked": 1095 * RAO}  # Hd 1100 >= A 1000
    legacy, *_ = writer.subnet_record(held_more, refund_block=10)
    assert legacy["tao_dereg_excess"] == 0 and type(legacy["tao_dereg_excess"]) is int
    assert 4 * 300 * 1000 / 2100**2 <= legacy["price"]


def test_liq_price_after_the_refund_deployment_block_uses_alpha_in_plus_held():
    legacy, observed, _ = writer.subnet_record({**VALUES, "NetworkRegisteredAt": 11}, refund_block=10)
    assert legacy["liq_price"] == 300 / 1500
    assert observed["registered_at"] == 11


def test_an_empty_pool_keeps_numbers():
    legacy, *_ = writer.subnet_record({**VALUES, "SubnetAlphaIn": 0}, refund_block=10)
    assert legacy["price"] == legacy["trading_price"] == legacy["tao_dereg_excess"] == 0
    assert None not in [value for key, value in legacy.items() if key != "yield_4wpct"]


def test_the_trading_price_is_the_chains_spot_one_on_a_mechanism_0_subnet():
    """Reserves 120 / 60, quote weight 1/4. The site's row formula, price x (1 - w2) / w2 (swap
    pallet/balancer.rs:215-228), gives 6 whatever the mechanism; the chain's spot (swap pallet/impls.rs:22-35) is 1
    on a mechanism-0 subnet. The legacy float is the observed U64F64 bits / 2^64 on both."""
    pool = {**VALUES, "SubnetTAO": 120 * RAO, "SubnetAlphaIn": 60 * RAO, "Swap.SwapBalancer": 25 * 10**16}
    stable, observed, _ = writer.subnet_record({**pool, "SubnetMechanism": 0}, refund_block=10)
    assert (stable["trading_price"], observed["trading_price_bits"]) == (1.0, str(Q64))
    dynamic, observed, _ = writer.subnet_record(pool, refund_block=10)
    assert (dynamic["trading_price"], observed["trading_price_bits"]) == (6.0, str(6 * Q64))


def test_inconsistent_holdings_keep_legacy_numbers_null_observed_ratios_and_one_warn_line(tmp_path, caplog):
    """Through the writer, with alpha_held from the chain's counters (the site's own, TotalAlphaStaked + P, keeps
    A + Hd - P > 0): T 120, A 60, Hd = 70 - 10 = 60; P 121 (sn7, P > A + Hd) and P 120 (sn8, P = A + Hd). The legacy
    keys and today's columns keep 0.0 (a legacy key is never null), the observed ratio made from them is null (an
    empty CSV cell), and the run logs one WARN line naming each subnet and its denominator."""
    pool = {**VALUES, "SubnetTAO": 120 * RAO, "SubnetAlphaIn": 60 * RAO, "SubnetAlphaOut": 70 * RAO,
            "AlphaAssets.AlphaBurned": 10 * RAO}
    subnets = {8: {**pool, "SubnetProtocolAlpha": 120 * RAO}, 4: VALUES, 7: {**pool, "SubnetProtocolAlpha": 121 * RAO}}
    caplog.set_level(logging.DEBUG)
    writer.write(str(tmp_path), snapshot(subnets), COUNTERS, 1_796_183_300.25)
    why = "alpha_in + alpha_held - alpha_protocol <= 0: low_price, tao_locked, low_ratio_pct"
    base = "yield base S0 <= 0: " + ", ".join(key for key, *_ in fields.YIELDS)  # S0 = 70 - 121 (or 120) - 10 < 0
    assert [(r.levelno, r.getMessage()) for r in caplog.records if r.levelno >= logging.WARNING] == [
        (logging.WARNING, f"{UNDEFINED}sn7 {why}; sn7 {base}; sn8 {why}; sn8 {base}")]
    doc = json.loads((tmp_path / "dtaostats.json").read_text())
    with open(tmp_path / "dtaostats.csv", newline="") as f:
        table = {row["sn"]: row for row in csv.DictReader(f)}
    for netuid in (7, 8):
        legacy, row = doc[f"sn{netuid}"], table[str(netuid)]
        assert (legacy["tao_locked"], legacy["low_price"], legacy["price"]) == (0.0, 0.0, 2.0)
        assert (legacy["observed"]["low_ratio_pct"], legacy["observed"]["eq_price"]) == (None, 2.0)
        assert [row[c] for c in ("tao_locked", "low_price", "low_price/price%", "eq_price",
                                 "observed.low_ratio_pct", "observed.eq_price")] == [
            "0.0", "0.0", "0.0000", "2.0", "", "2.0"]
    assert doc["sn4"]["observed"]["low_ratio_pct"] == 100 * (300_000 / 1495**2) / 0.3
    caplog.clear()
    writer.write(str(tmp_path), snapshot({4: VALUES}), RUN, 1_796_183_300.25)
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_a_negative_alpha_held_keeps_legacy_zeros_null_observed_and_one_warn_line(tmp_path, caplog):
    """Through the writer, with the chain's counters: sn9 has AlphaAssets.AlphaBurned 150 above SubnetAlphaOut 100,
    so alpha_held = -50. The legacy alpha_held and every legacy key and column made from it are 0.0, alpha_held_rao
    and the observed ratios made from it are null; the raw counters and the outputs without it stay."""
    subnets = {4: VALUES, 9: {**VALUES, "SubnetAlphaOut": 100 * RAO, "AlphaAssets.AlphaBurned": 150 * RAO}}
    caplog.set_level(logging.DEBUG)
    writer.write(str(tmp_path), snapshot(subnets), COUNTERS, 1_796_183_300.25)
    assert [(r.levelno, r.getMessage()) for r in caplog.records if r.levelno >= logging.WARNING] == [
        (logging.WARNING, f"{UNDEFINED}sn9 alpha_held < 0: "
                          f"{', '.join(fields.USES_HELD)}; sn9 yield base S0 <= 0: "
                          f"{', '.join(key for key, *_ in fields.YIELDS)}")]  # S0 = 100 - 5 - 150 < 0
    doc = json.loads((tmp_path / "dtaostats.json").read_text())
    legacy, observed = doc["sn9"], doc["sn9"]["observed"]
    keys = ("alpha_held", "low_price", "alpha_ratio", "tao_locked", "tao_dereg_excess", "liq_price")
    assert [legacy[key] for key in keys] == [0.0] * 6
    assert (legacy["price"], legacy["alpha_out"], legacy["alpha_burned"]) == (0.3, 100.0, 150.0)
    assert [observed[key] for key in ("alpha_held_rao", "eq_price", "low_ratio_pct", "liq_ratio_pct")] == [None] * 4
    assert (observed["alpha_out_rao"], observed["alpha_burned_rao"], observed["alpha_burned_pct"]) == (
        "100000000000", "150000000000", 150.0)
    with open(tmp_path / "dtaostats.csv", newline="") as f:
        row = {row["sn"]: row for row in csv.DictReader(f)}["9"]
    assert [row[c] for c in ("alpha_held", "alpha_in/alpha_held", "liq_price/price%", "observed.alpha_held_rao")] == [
        "0.0", "0.0", "0.0000", ""]
    assert doc["sn4"]["observed"]["alpha_held_rao"] == "500000000000"


def test_not_started_subnets_get_no_row():
    subnets = {
        3: {**VALUES, "FirstEmissionBlockNumber": None, "SubtokenEnabled": False},
        4: {**VALUES, "FirstEmissionBlockNumber": None, "SubtokenEnabled": True},
        5: {**VALUES, "FirstEmissionBlockNumber": 9, "SubtokenEnabled": False},
    }
    snap = snapshot(subnets)
    assert writer.not_started(snap) == [3]
    found = writer.rows(snap)
    assert [row[0] for row in found] == [4, 5]
    # Both are started but outside the emit set (it needs both): no TAO, no alpha split, no gate.
    assert writer.emission_terms(snap) == (1 << 62, {})  # H's bar: 9,631,807 is no refresh block
    assert all("gate" not in observed and observed["tao_emission_rao"] == "0" for _, _, observed, *_ in found)


def test_rows_are_in_ascending_price():
    snap = snapshot({5: {**VALUES, "SubnetTAO": 900 * RAO}, 4: VALUES, 6: {**VALUES, "SubnetTAO": 30 * RAO}})
    assert [row[0] for row in writer.rows(snap)] == [6, 4, 5]


def test_write(tmp_path):
    subnets = {
        5: {**VALUES, "SubnetTAO": 900 * RAO, "NetworkRegisteredAt": 9_000_000},
        4: {**VALUES, "SubnetProtocolAlpha": 0, "SubnetAlphaOut": 1200 * RAO, "TotalAlphaStaked": 1100 * RAO},
        2: {**VALUES, "FirstEmissionBlockNumber": None, "SubtokenEnabled": False},
    }
    path, count = writer.write(str(tmp_path), snapshot(subnets), RUN, 1_796_183_300.25)
    assert (path, count) == (str(tmp_path / "dtaostats.json"), 2)
    doc = json.loads((tmp_path / "dtaostats.json").read_text())
    assert list(doc) == ["time", "block", "sn4", "sn5", "emission_gate_bar", "emission_gate_bar_bits",
                         "emission_bar_rank", "block_emission", "block_emission_rao", "dereg_next", "totals",
                         "meta"]
    assert (doc["time"], doc["block"]) == (1_796_183_300.25, 9_631_806)
    assert list(doc["sn4"]) == [*writer.LEGACY_KEYS, "observed", "drain_note"]
    assert doc["sn4"]["drain_note"] is None
    assert doc["sn4"]["tao_dereg_excess"] == 0 and type(doc["sn4"]["tao_dereg_excess"]) is int
    assert [doc[key] for key in list(doc)[4:10]] == [0.25, str(1 << 62), 32, 0.5, "500000000", None]
    assert doc["totals"] == {"tao_in_total": 1200.0, "root_sell_tao_observed_rao": str(1 + 3 * 7 * RAO),
                             "root_sell_tao_per_block": None}
    assert list(doc["meta"]) == META_KEYS
    assert doc["meta"] == {
        "block": 9_631_806, "hash": "0xabc", "time": "2026-12-02T03:47:33.104Z", "spec_version": 497,
        "spec_warning": None, "calls": 3, "requests": 13, "bytes_up": 100, "bytes_down": 900, "http_seconds": 0.5,
        "wall_seconds": 3.5, "sim_s": 0.0, "horizons": [7200, 50400, 201600], "sim_block": None,
        "sim_age_blocks": None, "sim_labels": None, "forecast": None, "step": 1,
        "sell_scenario": {"yield_4wpct": "root_miner", "new_default": "none"}, "oracle": "maintained",
        "version": __version__,
        "labels": {"observed": "OBSERVED-H", "next": "PROJECTED-H+1 pre-drain", "sim": "SIMULATED"},
        "not_started": [2], "model_pending": ["yield_4wpct", "root_sell_tao_per_block", "sim"], "rejected_lots": {},
        "alpha_held_source": "TotalAlphaStaked + SubnetProtocolAlpha: the alpha staked on the subnet plus the "
                             "protocol's alpha, as the site counts it",
        "selfcheck": {"netuid": 5, "ok": True, "mismatches": 0},
    }
    with open(tmp_path / "dtaostats.csv", newline="") as f:
        header, first, second = csv.reader(f)
    assert tuple(header) == writer.COLUMNS
    row = dict(zip(header, first))
    assert [row[c] for c in ("sn", "registered_at", "price", "alpha_protocol", "tao_dereg_excess", "w2",
                             "miner_burn", "alpha_in/alpha_held", "alpha_burned%", "liq_price/price%")] == [
        "4", "4920350", "0.3", "0", "0", "0.4", "100.0000", "0.9090909090909091", "8.3333", "90.9091"]
    assert row["est_yield_per_4week%"] == row["F"] == row["gain140000"] == row["drain_note"] == ""
    assert (float(row["stakef"]), row["underwater"]) == (10.0 - 0.05, "True")  # TH0f = 3000 / 300
    yields = [doc["sn4"]["observed"][key] for key, *_ in fields.YIELDS]  # alpha still splits: validator alpha > 0
    assert all(value > 0 for value in yields)
    day = site_day(2, 100 / 2300, 1100)  # the site's yields: root's R w 100 over 100 + 1000 + 1200
    assert [row[f"{key}%"] for key, *_ in fields.YIELDS] == [
        f"{value:.4f}" for value in (day, day * 7, day * 28, day * 1461 / 4)]
    assert [row["TH"], row["TH0f"]] == ["3000", "10.0"]  # site-fitted: TH / tao_in
    assert [row["trading_price"], row["observed.emission_enabled"], row["observed.chain_buy_tao_rao"]] == [
        "0.45", "False", "1180591620717411303424"]
    # MinerBurned 1 and a negative moving price: no demand, so no TAO and no gate factor; alpha still splits
    assert [row[f"observed.{c}"] for c in ("tao_emission_rao", "emission_share", "gate", "etao.miner_rao",
                                           "etao.owner")] == ["0", "0.0", "", "500000000", "0.249999999"]
    assert doc["sn4"]["observed"]["etao"]["validator_rao"] == "249999999"
    # the legacy column keeps today's floor; observed.registered_at is the chain's block
    assert [row["observed.registered_at"], row["observed.alpha_protocol"]] == ["7", "0.0"]
    later = dict(zip(header, second))
    assert later["registered_at"] == later["observed.registered_at"] == "9000000"


def test_csv_header_names_are_unique_and_new_columns_carry_their_group():
    """48 legacy + trading_price + the forecast's columns (forecast.publish.columns) + block and sim.run_id + 42
    observed keys + 12 etao parts (the etao dict itself is no column) + drain_note, last."""
    sim = publish.columns(publish.DEFAULT_HORIZONS)
    assert len(set(writer.COLUMNS)) == len(writer.COLUMNS) == 104 + len(sim) + 2
    assert writer.COLUMNS[:49] == writer.LEGACY_COLUMNS + ("trading_price",)
    assert writer.COLUMNS[49:49 + len(sim)] == tuple(sim) and all(column.startswith("sim.") for column in sim)
    assert writer.COLUMNS[49 + len(sim):51 + len(sim)] == ("block", "sim.run_id")
    assert all(column.startswith("observed.") for column in writer.COLUMNS[51 + len(sim):-1])
    assert writer.COLUMNS[-1] == "drain_note"


def test_the_golden_block_rows(node, client):
    snap = reads.snapshot(reads.fetch(client, node.head, (), SELFCHECK_NETUID))
    found = writer.rows(snap)
    assert writer.not_started(snap) == [57, 109, 131]
    assert len(found) == 128  # the site's 128 rows at 9631888
    for _, legacy, observed, *_ in found:
        assert None not in [value for key, value in legacy.items() if key != "yield_4wpct"]
        assert legacy["trading_price"] >= legacy["price"] > 0
        assert observed["eq_price"] <= legacy["price"] or legacy["tao_dereg_excess"] > 0
    table = list(csv.DictReader(writer.render_csv(found).splitlines()))
    # SubnetEpochConsensus is Null on 24, 37, 42, 57, 58, 116 and 120 (57 has not started): the drain note there
    notes = {netuid: site["drain_note"] for netuid, *_, site, _ in found}
    assert sorted(netuid for netuid, note in notes.items() if note) == [24, 37, 42, 58, 116, 120]
    assert set(notes.values()) == {None, "null consensus: if no UID holds stake, this drain goes to miners, not "
                                         "validators"}
    assert {row["sn"]: row["drain_note"] for row in table} == {
        str(netuid): note or "" for netuid, note in notes.items()}
    assert min(int(row["observed.registered_at"]) for row in table) == 1_411_451
    assert min(int(row["registered_at"]) for row in table) == writer.SITE_REGISTERED_AT_FLOOR
    assert sum(row["observed.registered_at"] != row["registered_at"] for row in table) == 50


def test_the_golden_block_emission_terms(node, client):
    """At 9631888 all 128 rows are in the emit set. The awards floor each subnet's share of the 0.5 TAO
    credit; 20 subnets have no demand under the positive bar, so no gate factor (SN72: MinerBurned 1)."""
    snap = reads.snapshot(reads.fetch(client, node.head, (), SELFCHECK_NETUID))
    bar, terms = writer.emission_terms(snap)
    assert bar == snap.globals["EmissionGateBar"]  # 9,631,889 is no refresh block: no `next`
    assert sorted(terms) == sorted(netuid for netuid, *_ in writer.rows(snap))
    credit, shares = snap.block_emission, [t["emission_share"] for t in terms.values()]
    assert credit - len(terms) < sum(t["tao_emission_rao"] for t in terms.values()) <= credit
    assert Q64 - len(terms) < sum(shares) <= Q64
    assert len([t for t in terms.values() if t["gate"] is None]) == 20
    # SN72, the owner-set 0/0/20/46.999/33.001 vector at 1 alpha a block
    assert terms[72]["tao_emission_rao"] == terms[72]["emission_share"] == 0 and terms[72]["gate"] is None
    assert terms[72]["etao"] == {"burn": 0, "recycle": 0, "owner": 199_999_999, "validator": 469_989_999,
                                 "miner": 330_009_999, "gamma": 0}


def test_etao_split_equals_accrue_split_without_roots_carve(node, client):
    """On every golden row: the slots are chain.etao.accrue_split's legs; with root's carve at zero (no
    root stake) its local validator leg is the whole validator slot."""
    snap = reads.snapshot(reads.fetch(client, node.head, (), SELFCHECK_NETUID))
    state = dict.fromkeys(("SubnetAlphaOut", "TotalAlphaIssuance", "AlphaRecycled", "AlphaBurned",
                           "PendingServerEmission", "PendingValidatorEmission", "PendingRootAlphaDivs",
                           "PendingGammaEmission", "PendingOwnerCut", "SubnetOwnerCutAccrued"), 0)
    for netuid, terms in writer.emission_terms(snap)[1].items():
        values = snap.subnets[netuid]
        alpha_out_q32 = schedule(alpha_issuance(values["SubnetAlphaIn"], values["SubnetAlphaOut"],
                                                values["Swap.BalancerAlphaReservoir"])) * Q32
        split = accrue_split(snap.block, alpha_out_q32=alpha_out_q32, weights=values["SubnetEmissionWeights"],
                             gamma_targets=values["SubnetGammaEmission"], root_allowed=True, root_tao=0,
                             tao_weight_parts=0, alpha_in=0, alpha_reservoir=0, state=state)["split_alpha_rao"]
        legs = ("burn", "recycle", "owner", "validator_local", "miner", "gamma_pending")
        assert terms["etao"] == {part: int(split[leg]) for part, leg in zip(writer.ETAO_PARTS, legs)}


def test_a_null_consensus_row_carries_the_drain_note_and_a_missing_value_reads_as_yuma(tmp_path):
    yuma = {key: value for key, value in VALUES.items() if key != "SubnetEpochConsensus"}
    subnets = {4: VALUES, 5: {**VALUES, "SubnetEpochConsensus": "Null"}, 6: yuma}
    writer.write(str(tmp_path), snapshot(subnets), RUN, 1_796_183_300.25)
    doc = json.loads((tmp_path / "dtaostats.json").read_text())
    note = "null consensus: if no UID holds stake, this drain goes to miners, not validators"
    assert [doc[f"sn{netuid}"]["drain_note"] for netuid in (4, 5, 6)] == [None, note, None]
    with open(tmp_path / "dtaostats.csv", newline="") as f:
        assert {row["sn"]: row["drain_note"] for row in csv.DictReader(f)} == {"4": "", "5": note, "6": ""}


@pytest.mark.parametrize("held", ["site", "unburned"])
def test_meta_names_the_alpha_held_the_choice_picks(tmp_path, held):
    writer.write(str(tmp_path), snapshot({4: VALUES}), {**RUN, "choices": {"ALPHA_HELD": held}}, 1_796_183_300.25)
    doc = json.loads((tmp_path / "dtaostats.json").read_text())
    assert doc["meta"]["alpha_held_source"] == writer.ALPHA_HELD_SOURCE[held]
    assert doc["sn4"]["alpha_held"] == 500.0  # 495 staked + 5, and 600 - 100


def test_write_fills_in_every_choice_on_a_copy_of_the_callers_run(tmp_path, monkeypatch):
    """render_json gets the run with all eight choices (choices.Choices.as_meta: the defaults filled in); the
    caller's run and its choices dict are unchanged. A run without choices is handed on as it is."""
    seen, render = [], writer.render_json

    def spy(snap, found, run, now, bar):
        seen.append(run)
        return render(snap, found, run, now, bar)

    monkeypatch.setattr(writer, "render_json", spy)
    given = {"ALPHA_OUT": "site", "MINER_SELL": "none"}
    run = {**RUN, "choices": given}
    writer.write(str(tmp_path), snapshot({4: VALUES}), run, 1_796_183_300.25)
    assert run == {**RUN, "choices": {"ALPHA_OUT": "site", "MINER_SELL": "none"}} and run["choices"] is given
    assert seen[0] == {**RUN, "choices": {
        "ALPHA_OUT": "site", "ALPHA_HELD": "site", "ALPHA_BURNED": "site", "ROOT_PROP": "site", "BURN_PCT": "site",
        "YIELD_BASE": "site", "ROOT_SELL": "all", "MINER_SELL": "none"}}
    writer.write(str(tmp_path), snapshot({4: VALUES}), RUN, 1_796_183_300.25)
    assert seen[1] is RUN


def test_a_failed_write_keeps_the_last_good_file(tmp_path, monkeypatch):
    path = tmp_path / "dtaostats.json"
    writer.replace_file(str(path), "good")

    def broken_fsync(fd):
        raise OSError("disk full")

    monkeypatch.setattr(os, "fsync", broken_fsync)
    with pytest.raises(OSError, match="disk full"):
        writer.replace_file(str(path), "half")
    assert path.read_text() == "good"
    assert os.listdir(tmp_path) == ["dtaostats.json"]
    assert path.stat().st_mode & 0o777 == 0o644
