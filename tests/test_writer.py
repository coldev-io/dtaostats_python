"""Writer tests. tests/fixtures/dtaostats-io/ holds excerpts of today's site files (see tests/fixtures/README.md)."""

import csv
import json
import os

import pytest

from dtaostats import __version__, reads, writer
from dtaostats.reads import Snapshot
from .fakes import FIXTURES, SELFCHECK_NETUID

RAO = 10**9
SITE = FIXTURES / "dtaostats-io"
VALUES = {
    "SubnetTAO": 300 * RAO,
    "SubnetAlphaIn": 1000 * RAO,
    "SubnetAlphaOut": 600 * RAO,
    "AlphaAssets.AlphaBurned": 100 * RAO,
    "SubnetProtocolAlpha": 5 * RAO,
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
}
GLOBALS = {"TaoInRefundDeploymentBlock": 10, "EmissionGateBar": 1 << 62, "EmissionBarRank": 32,
           "Timestamp.Now": 1_796_183_253_104}
RUN = {"calls": 3, "requests": 13, "bytes_up": 100, "bytes_down": 900, "http_seconds": 0.5,
       "wall_seconds": 3.5, "selfcheck": {"netuid": 5, "ok": True, "mismatches": 0}}
META_KEYS = [
    "block", "hash", "time", "spec_version", "calls", "requests", "bytes_up", "bytes_down", "http_seconds",
    "wall_seconds", "sim_s", "step", "sell_scenario", "oracle", "version", "labels", "not_started",
    "model_pending", "rejected_lots", "alpha_held_source", "selfcheck",
]


def snapshot(subnets, **globals_):
    return Snapshot(
        block=9_631_806, block_hash="0xabc", spec_version=497, globals={**GLOBALS, **globals_},
        root={"SubnetRootSellTao": 1},
        subnets=subnets, alpha_prices={}, block_emission=500_000_000, subnet_to_prune=None, selfcheck={},
    )


def test_legacy_keys_are_todays():
    site = json.loads((SITE / "dtaostats.json").read_text())
    assert writer.LEGACY_KEYS == tuple(site["sn86"])


def test_legacy_columns_are_todays():
    with open(SITE / "dtaostats.csv", newline="") as f:
        assert writer.LEGACY_COLUMNS == tuple(next(csv.reader(f)))


def test_subnet_record_uses_the_r3_formulas():
    """T 300, A 1000, Hd = 600 - 100 = 500, P 5 (in TAO / alpha): r3 section 4."""
    legacy, observed = writer.subnet_record(VALUES, refund_block=10)
    assert tuple(legacy) == writer.LEGACY_KEYS
    assert legacy == {
        "price": 0.3,
        "trading_price": 0.45,  # price x (1 - w2) / w2, w2 = 0.4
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
        "burnpct": 0.41,
    }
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
        "eq_price": 1_200_000 / 1500**2,
        "low_ratio_pct": 100 * (300_000 / 1495**2) / 0.3,
        "liq_ratio_pct": 100 * 0.6 / 0.3,
        "alpha_burned_pct": 100 / 6,
        "tao_in_rao": "300000000000",
        "alpha_in_rao": "1000000000000",
        "alpha_out_rao": "600000000000",
        "alpha_held_rao": "500000000000",
        "alpha_burned_rao": "100000000000",
        "alpha_protocol_rao": "5000000000",
        "alpha_emission_rao": "2000000000",
        "alpha_injected_rao": "3000000000",
        "chain_buy_tao_rao": "1180591620717411303424",
        "tao_reservoir_rao": "11",
        "alpha_reservoir_rao": "12",
        # U64F64: weight ratio 0.6 / 0.4 = 1.5 exactly, times the floored 0.3, floored
        "trading_price_bits": str(((3 << 63) * ((300 << 64) // 1000)) >> 64),
        "root_prop_bits": str(1 << 31),
        "moving_price_bits": str(-(1 << 30)),
        "balancer_weight_bits": "400000000000000000",
    }


def test_the_dereg_excess_is_int_zero_when_eq_price_is_not_above_price():
    held_more = {**VALUES, "SubnetAlphaOut": 1200 * RAO}  # Hd 1100 >= A 1000
    legacy, _ = writer.subnet_record(held_more, refund_block=10)
    assert legacy["tao_dereg_excess"] == 0 and type(legacy["tao_dereg_excess"]) is int
    assert 4 * 300 * 1000 / 2100**2 <= legacy["price"]


def test_liq_price_after_the_refund_deployment_block_uses_alpha_in_plus_held():
    legacy, observed = writer.subnet_record({**VALUES, "NetworkRegisteredAt": 11}, refund_block=10)
    assert legacy["liq_price"] == 300 / 1500
    assert observed["registered_at"] == 11


def test_an_empty_pool_keeps_numbers():
    legacy, _ = writer.subnet_record({**VALUES, "SubnetAlphaIn": 0}, refund_block=10)
    assert legacy["price"] == legacy["trading_price"] == legacy["tao_dereg_excess"] == 0
    assert None not in [value for key, value in legacy.items() if key != "yield_4wpct"]


def test_not_started_subnets_get_no_row():
    subnets = {
        3: {**VALUES, "FirstEmissionBlockNumber": None, "SubtokenEnabled": False},
        4: {**VALUES, "FirstEmissionBlockNumber": None, "SubtokenEnabled": True},
        5: {**VALUES, "FirstEmissionBlockNumber": 9, "SubtokenEnabled": False},
    }
    snap = snapshot(subnets)
    assert writer.not_started(snap) == [3]
    assert [row[0] for row in writer.rows(snap)] == [4, 5]


def test_rows_are_in_ascending_price():
    snap = snapshot({5: {**VALUES, "SubnetTAO": 900 * RAO}, 4: VALUES, 6: {**VALUES, "SubnetTAO": 30 * RAO}})
    assert [row[0] for row in writer.rows(snap)] == [6, 4, 5]


def test_write(tmp_path):
    subnets = {
        5: {**VALUES, "SubnetTAO": 900 * RAO, "NetworkRegisteredAt": 9_000_000},
        4: {**VALUES, "SubnetProtocolAlpha": 0, "SubnetAlphaOut": 1200 * RAO},
        2: {**VALUES, "FirstEmissionBlockNumber": None, "SubtokenEnabled": False},
    }
    path, count = writer.write(str(tmp_path), snapshot(subnets), RUN, 1_796_183_300.25)
    assert (path, count) == (str(tmp_path / "dtaostats.json"), 2)
    doc = json.loads((tmp_path / "dtaostats.json").read_text())
    assert list(doc) == ["time", "block", "sn4", "sn5", "emission_gate_bar", "emission_gate_bar_bits",
                         "emission_bar_rank", "block_emission", "block_emission_rao", "dereg_next", "totals",
                         "meta"]
    assert (doc["time"], doc["block"]) == (1_796_183_300.25, 9_631_806)
    assert list(doc["sn4"]) == [*writer.LEGACY_KEYS, "observed"]
    assert doc["sn4"]["tao_dereg_excess"] == 0 and type(doc["sn4"]["tao_dereg_excess"]) is int
    assert [doc[key] for key in list(doc)[4:10]] == [0.25, str(1 << 62), 32, 0.5, "500000000", None]
    assert doc["totals"] == {"tao_in_total": 1200.0, "root_sell_tao_observed_rao": str(1 + 3 * 7 * RAO),
                             "root_sell_tao_per_block": None}
    assert list(doc["meta"]) == META_KEYS
    assert doc["meta"] == {
        "block": 9_631_806, "hash": "0xabc", "time": "2026-12-02T03:47:33.104Z", "spec_version": 497,
        "calls": 3, "requests": 13, "bytes_up": 100, "bytes_down": 900, "http_seconds": 0.5,
        "wall_seconds": 3.5, "sim_s": 0.0, "step": 1,
        "sell_scenario": {"yield_4wpct": "root_miner", "new_default": "none"}, "oracle": "maintained",
        "version": __version__,
        "labels": {"observed": "OBSERVED-H", "next": "PROJECTED-H+1 pre-drain", "sim": "SIMULATED"},
        "not_started": [2], "model_pending": ["yield_4wpct", "root_sell_tao_per_block"], "rejected_lots": {},
        "alpha_held_source": "alpha_out - AlphaAssets.AlphaBurned",
        "selfcheck": {"netuid": 5, "ok": True, "mismatches": 0},
    }
    with open(tmp_path / "dtaostats.csv", newline="") as f:
        header, first, second = csv.reader(f)
    assert tuple(header) == writer.COLUMNS
    row = dict(zip(header, first))
    assert [row[c] for c in ("sn", "registered_at", "price", "alpha_protocol", "tao_dereg_excess", "w2",
                             "miner_burn", "alpha_in/alpha_held", "alpha_burned%", "liq_price/price%")] == [
        "4", "4920350", "0.3", "0", "0", "0.4", "100.0000", "0.9090909090909091", "8.3333", "90.9091"]
    assert row["est_yield_per_4week%"] == row["yield_per_day%"] == row["TH"] == row["gain140000"] == ""
    assert [row["trading_price"], row["emission_enabled"], row["chain_buy_tao_rao"]] == [
        "0.45", "False", "1180591620717411303424"]
    assert dict(zip(header, second))["registered_at"] == "9000000"


def test_the_golden_block_rows(node, client):
    snap = reads.snapshot(reads.fetch(client, node.head, (), SELFCHECK_NETUID))
    found = writer.rows(snap)
    assert writer.not_started(snap) == [57, 109, 131]
    assert len(found) == 128  # the site's 128 rows at 9631888
    for _, legacy, observed, _ in found:
        assert None not in [value for key, value in legacy.items() if key != "yield_4wpct"]
        assert legacy["trading_price"] >= legacy["price"] > 0
        assert observed["eq_price"] <= legacy["price"] or legacy["tao_dereg_excess"] > 0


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
