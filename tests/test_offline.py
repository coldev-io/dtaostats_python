"""Offline tests: chain snapshots saved at block 9,632,198 (and 9,632,199), and the files
dtaostats.io published at that same block."""

import csv
import io
import json
from pathlib import Path

import pytest

from dtaostats import emission as em
from dtaostats.metrics import compute, dereg_candidate
from dtaostats.model import RAO, decode
from dtaostats.output import CSV_COLUMNS, FOUR_DP, to_csv, to_json, write_files
from dtaostats.simulate import _run

FIX = Path(__file__).parent / "fixtures"
BLOCK = 9_632_198


def load(block):
    return decode(json.loads((FIX / f"snapshot_{block}.json").read_text()))


@pytest.fixture(scope="module")
def snap():
    return load(BLOCK)


@pytest.fixture(scope="module")
def result(snap):
    return compute(snap)


@pytest.fixture(scope="module")
def ours(result):
    return {r["sn"]: r for r in csv.DictReader(io.StringIO(to_csv(result[0])))}


@pytest.fixture(scope="module")
def ref():
    return {r["sn"]: r for r in csv.DictReader((FIX / f"ref_{BLOCK}.csv").open())}


# --- formats -------------------------------------------------------------------------------

def test_csv_header_is_unchanged():
    header = (FIX / f"ref_{BLOCK}.csv").open().readline().strip().split(",")
    assert CSV_COLUMNS == header and len(header) == 48


def test_same_subnets_in_same_order(ours, ref):
    assert list(ours) == list(ref)  # 128 subnets, ascending price


def test_four_decimal_columns(ours):
    for row in ours.values():
        for c in FOUR_DP:
            assert len(row[c].split(".")[1]) == 4


def test_json_keeps_every_old_key(snap, result):
    rows, totals = result
    doc = json.loads(to_json(snap.block, snap.time, rows, totals))
    old = json.loads((FIX / f"ref_{BLOCK}.json").read_text())
    assert list(doc)[:2] == ["time", "block"] and doc["block"] == BLOCK
    assert [k for k in doc if k.startswith("sn")] == [k for k in old if k.startswith("sn")]
    for k, v in old.items():
        if k.startswith("sn"):
            assert list(doc[k])[: len(v)] == list(v)
    assert set(doc["totals"]) == {"emission", "root_selling", "burned_as_alpha"}


def test_write_files_replaces_both_and_leaves_no_temp_files(tmp_path):
    write_files(tmp_path, {"dtaostats.csv": "a\n", "dtaostats.json": "{}"})
    write_files(tmp_path, {"dtaostats.csv": "b\n", "dtaostats.json": "[]"})
    assert (tmp_path / "dtaostats.csv").read_text() == "b\n"
    assert (tmp_path / "dtaostats.json").read_text() == "[]"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["dtaostats.csv", "dtaostats.json"]


# --- columns that match the old script exactly ---------------------------------------------

EXACT = [
    "registered_at", "price", "low_price", "low_price/price%", "eq_price", "tao_in", "alpha_in",
    "alpha_held", "alpha_protocol", "alpha_in/alpha_held", "tao_locked",
    "liq_price", "liq_price/price%", "TH", "TH0f", "w2", "stakef", "phi", "adebt",
]
# The old script's dereg excess differs from T((A-H)/(A+H))^2 from the 6th digit (at most
# 8.5e-6 relative, 2.5e-4 τ); its exact form was not recovered.
CLOSE = {"tao_dereg_excess": 1e-5}


@pytest.mark.parametrize("column", EXACT + list(CLOSE))
def test_column_matches_old_script(column, ours, ref):
    rel = CLOSE.get(column, 1e-13)
    for sn, r in ref.items():
        assert float(ours[sn][column]) == pytest.approx(float(r[column]), rel=rel, abs=1e-12), sn


def test_trading_price_matches(snap, result):
    old = json.loads((FIX / f"ref_{BLOCK}.json").read_text())
    for r in result[0]:
        assert r.s.pool_price == pytest.approx(old[f"sn{r.s.netuid}"]["trading_price"], rel=1e-9)


def test_yield_matches_where_validator_slot_is_default(ours, ref, snap):
    for sn, r in ref.items():
        s = snap.subnets[int(sn)]
        # Skip re-registered netuids, whose old root_prop is off because of the stale α add-on.
        if abs(s.weights[3] - 0.41) < 1e-9 and abs(float(r["root_prop"]) - s.root_prop) < 1e-3:
            assert float(ours[sn]["yield_per_day%"]) == pytest.approx(float(r["yield_per_day%"]), abs=2e-4)


# --- deliberate fixes ----------------------------------------------------------------------

def test_alpha_out_has_no_stale_add_on(ours, snap):
    # The old script adds 17,473 α to netuids 1-64; the chain already corrected this.
    assert float(ours["7"]["alpha_out"]) == snap.subnets[7].alpha_out
    assert float(ours["7"]["alpha_out"]) == pytest.approx(32090.930319337)


def test_alpha_burned_is_the_chain_counter(ours, snap):
    # sn86 burned nothing; the old "burned" 388.6 α was pending emission.
    assert float(ours["86"]["alpha_burned"]) == snap.subnets[86].alpha_burned < 0.001


def test_yield_uses_the_validator_slot(ours, ref):
    # sn119 gives validators 9.4% of emission, not 41%: the old 0.29%/day is far too high.
    assert float(ours["119"]["yield_per_day%"]) < 0.01 < float(ref["119"]["yield_per_day%"])


def test_scenario_columns_without_formula_are_empty(ours):
    for row in ours.values():
        assert row["F"] == row["gain"] == row["gain100"] == row["gain140000"] == ""


def test_underwater_matches_old_script(ours, ref):
    # underwater == (abought < adebt) on all 128 rows; the closest row is 0.25% from the line.
    assert {sn: ours[sn]["underwater"] for sn in ref} == {sn: r["underwater"] for sn, r in ref.items()}
    assert {r["underwater"] for r in ref.values()} == {"True", "False"}


def test_gamma_buys_and_burns_on_targets(snap, result):
    from dtaostats.simulate import gamma_tao
    buys = gamma_tao(snap)
    assert set(buys) == {28, 51, 53, 117}  # sellers: sn3, 76, 81, 91, 93, 97, 120
    assert result[1].burned_as_alpha == pytest.approx(0.0803, abs=1e-4)
    assert result[1].burned_as_alpha - sum(buys.values()) == pytest.approx(0.0732, abs=1e-4)


def test_dereg_candidate(snap, result):
    assert dereg_candidate(snap) == 40  # "now" on the live page at this block
    assert [r.values["sn"] for r in result[0] if r.dereg] == [40]


# --- emission port -------------------------------------------------------------------------

def test_block_emission_halving():
    assert em.emission_for_issuance(5_000_000) == 1.0
    assert em.emission_for_issuance(11_785_329.0107) == 0.5
    assert em.emission_for_issuance(15_750_001) == 0.25
    assert em.emission_for_issuance(21_000_000) == 0.0


@pytest.mark.parametrize("block", [BLOCK, 360 * 26756 - 1])  # the second crosses a gate refresh
def test_one_block_replay(block):
    """From the state at B, predict what the chain emitted to each subnet in block B + 1."""
    before, after = load(block), load(block + 1)
    emissions = em.subnet_emissions(before, after.block)
    assert sum(emissions.values()) == pytest.approx(0.5, abs=1e-12)
    assert set(emissions) == {n for n, s in after.subnets.items() if em.emits(s)}
    for n, e in emissions.items():
        s0, s1 = before.subnets[n], after.subnets[n]
        t = em.subnet_terms(before, s0, e)
        # What reached the subnet, counting τ parked in or released from the Balancer reservoir.
        tao = s1.tao_in_emission + s1.excess_tao + (s1.tao_reservoir - s0.tao_reservoir)
        alpha_in = s1.alpha_in_emission + (s1.alpha_reservoir - s0.alpha_reservoir)
        assert e == pytest.approx(tao, abs=3 / RAO), n
        assert t.excess_tao == pytest.approx(s1.excess_tao, abs=2 / RAO), n
        assert t.alpha_in == pytest.approx(alpha_in, abs=50 / RAO), n
        assert t.alpha_out == s1.alpha_out_emission, n


def test_gate_bar_kept_between_refreshes(snap):
    assert em.gate_bar(snap, em.ungated_shares(snap), BLOCK + 1) == snap.gate_bar


def test_gate_bar_refresh_matches_chain():
    """At a multiple of 360 the bar is recomputed; compare with what the chain stored."""
    boundary = 360 * 26756
    before, after = load(boundary - 1), load(boundary)
    assert before.gate_bar != after.gate_bar
    ours = em.gate_bar(before, em.ungated_shares(before), boundary)
    assert ours == pytest.approx(after.gate_bar, rel=1e-12)


# --- simulation ----------------------------------------------------------------------------

def test_simulation_without_sellers_or_buys_keeps_price(snap):
    s = snap.subnets[86]
    assert _run(snap, s, 0.0, root_sells=False, step=20).root == pytest.approx((0, 0, 0), abs=1e-9)


def test_simulation_root_selling_lowers_price(snap):
    s = snap.subnets[86]
    d1, d7, d28 = _run(snap, s, 0.0, root_sells=True, step=20).root
    assert 0 < d1 < d7 < d28 < 100
