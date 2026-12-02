"""MATRIX-r2b section D parity and the "why our numbers differ" table (A44), on the dtaostats.io capture of
golden block 2 (block 9,631,888, 2026-12-02T04:49:10Z; tests/fixtures/dtaostats-io-044910Z/).

Parity = recompute a field with fields.site_metrics from the capture row's own inputs and compare within
rel 1e-9 (D05: the sign mask and abs 2.5e-4 of section D). The chain checks compare our golden-2 values with
the same capture. Every count is asserted exactly, so a change on either side shows here.
"""

import csv
import json
import re

import pytest

from dtaostats import fields, reads, writer
from dtaostats.rpc import Client
from .fakes import FIXTURES, SELFCHECK_NETUID, FakeClock, FakeNode

CAPTURE = FIXTURES / "dtaostats-io-044910Z"
with open(CAPTURE / "dtaostats.csv", newline="") as f:
    CSV = {int(row["sn"]): row for row in csv.DictReader(f)}
_JSON = json.loads((CAPTURE / "dtaostats.json").read_text())
SITE = {netuid: _JSON[f"sn{netuid}"] for netuid in CSV}
PAGE = {int(m[1]): m[2] for m in re.finditer(r'<i id="sn(\d+)" class="[^"]*">(.*?)</i>',
                                               (CAPTURE / "index.html").read_text(encoding="utf-8"), re.S)}
SKULL = "\U0001f480"
UNITS = {"": 1.0, "m": 1e-3, "μ": 1e-6}
MPRICE = re.compile(r'/chart" class="[^"]*" title="[^"]*">[0-9.]+ \S*?τ/α</a>\s+([0-9.]+) (\S*?)τ/α( now)?')


def close(a, b, tol=1e-9):
    return abs(a - b) <= tol * max(abs(a), abs(b))


def count(pairs, tol=1e-9):
    return sum(close(a, b, tol) for a, b in pairs)


@pytest.fixture(scope="module")
def golden():
    """(snapshot, {netuid: (legacy, observed, site)}) of our run at golden block 2."""
    node, clock = FakeNode(), FakeClock()
    client = Client("http://node.invalid", post=node, clock=clock, sleep=clock.sleep)
    snap = reads.snapshot(reads.fetch(client, node.head, (), SELFCHECK_NETUID))
    return snap, {netuid: (legacy, observed, site) for netuid, legacy, observed, site, _ in writer.rows(snap)}


@pytest.fixture(scope="module")
def site(golden):
    """{netuid: site_metrics on the capture row's own inputs}; today's fixed 0.41 miner share (D15)."""
    refund_block = golden[0].globals["TaoInRefundDeploymentBlock"]
    return {netuid: fields.site_metrics(
        tao_in=float(row["tao_in"]), alpha_in=float(row["alpha_in"]), alpha_out=float(row["alpha_out"]),
        alpha_held=float(row["alpha_held"]), alpha_burned=float(row["alpha_burned"]),
        alpha_protocol=float(row["alpha_protocol"]), weight=(float(row["w2"]), 1.0),
        registered_at=int(row["registered_at"]), refund_block=refund_block,
        miner_burned=float(row["miner_burn"]) / 100, miner_slot=0.41,
    ) for netuid, row in CSV.items()}


def test_the_capture_is_golden_block_2(golden):
    snap, ours = golden
    assert _JSON["block"] == snap.block == 9_631_888
    assert set(CSV) == set(SITE) == set(PAGE) == set(ours) and len(CSV) == 128
    assert [k for k in _JSON if k.startswith("sn")] == [f"sn{n}" for n, *_ in writer.rows(snap)]  # same order


def test_d01_d02_d03_pool_formulas(site):
    assert count((site[n]["tao_locked"], SITE[n]["tao_locked"]) for n in CSV) == 128  # D01
    assert count((site[n]["tao_locked"], float(CSV[n]["tao_locked"])) for n in CSV) == 128
    assert count((site[n]["low_price"], SITE[n]["low_price"]) for n in CSV) == 128  # D02
    assert count((site[n]["eq_price"], float(CSV[n]["eq_price"])) for n in CSV) == 128  # D03
    assert count((site[n]["price"], SITE[n]["price"]) for n in CSV) == 128
    assert count((site[n]["alpha_ratio"], SITE[n]["alpha_ratio"]) for n in CSV) == 128


def test_d04_liq_price_has_two_regimes_split_at_the_refund_block(golden, site):
    """104 rows registered by 8,238,082 use T / Hd, 24 registered from 8,409,860 use T / (A + Hd); the chain's
    TaoInRefundDeploymentBlock 8,334,450 lies between, and the 24 are exactly the page's skull rows (D13)."""
    refund_block = golden[0].globals["TaoInRefundDeploymentBlock"]
    b = {n for n in CSV if site[n]["dissolve_regime_b"]}
    assert (len(b), refund_block) == (24, 8_334_450)
    assert max(int(CSV[n]["registered_at"]) for n in CSV if n not in b) == 8_238_082
    assert min(int(CSV[n]["registered_at"]) for n in b) == 8_409_860
    assert count((site[n]["liq_price"], SITE[n]["liq_price"]) for n in CSV if n not in b) == 104
    assert count((site[n]["liq_price"], SITE[n]["liq_price"]) for n in b) == 24
    assert {n for n, text in PAGE.items() if SKULL in text} == b


def test_d05_dereg_excess_sign_mask_and_tolerance(site):
    pairs = [(site[n]["tao_dereg_excess"], SITE[n]["tao_dereg_excess"]) for n in CSV]
    assert sum(b > 0 for _, b in pairs) == 47
    assert sum((a > 0) == (b > 0) for a, b in pairs) == 128  # 47 positives + 81 zeros
    assert sum(abs(a - b) <= 2.5e-4 for a, b in pairs) == 128
    assert count([(a, b) for a, b in pairs if b > 0], tol=1e-5) == 47  # max rel 8.2e-6 on the positives
    assert count(pairs) == 88  # the 81 zeros + 7 positives at rel 1e-9


def d09(row):
    """D09, swap pallet/balancer.rs:215-228 (price = (w1 / w2) y / x): price x (1 - w2) / w2, on a capture row's own
    inputs. The site's row formula only: we publish the chain's spot (chain.amm.spot), which takes the mechanism."""
    w2 = float(row["w2"])
    return (1.0 - w2) * float(row["tao_in"]) / (w2 * float(row["alpha_in"]))


def test_d09_quote_weight_and_trading_price(golden):
    """The site's trading_price is D09 on its own row (128 of 128); ours, the chain's spot bits / 2^64, equals it
    within rel 1e-9 on the same 128 rows."""
    snap, ours = golden
    direct = fields.snapshot_fields(snap)
    assert count((d09(CSV[n]), SITE[n]["trading_price"]) for n in CSV) == 128
    assert count((direct[n]["quote"] / 10**18, float(CSV[n]["w2"])) for n in CSV) == 128
    assert sum(direct[n]["quote"] / 10**18 == float(CSV[n]["w2"]) for n in CSV) == 94  # bit-equal floats
    assert sum(direct[n]["quote"] == 5 * 10**17 for n in CSV) == 11
    assert count((ours[n][0]["trading_price"], SITE[n]["trading_price"]) for n in CSV) == 128


def test_d12_moving_price_and_the_dereg_row(golden):
    """The page's m.price (3 decimals, all 128 in m-tau / alpha) is SubnetMovingPrice; the one `now` row is
    get_subnet_to_prune (our dereg_next)."""
    snap, _ = golden
    direct = fields.snapshot_fields(snap)
    texts = {n: MPRICE.search(PAGE[n]).groups() for n in PAGE}
    assert sum(f"{direct[n]['moving_price'] / 2**32 / UNITS[unit]:.3f}" == text
               for n, (text, unit, _) in texts.items()) == 128
    assert [n for n, (*_, now) in texts.items() if now] == [snap.subnet_to_prune] == [40]


def test_d13_registered_at_and_the_markers(golden):
    snap, ours = golden
    direct = fields.snapshot_fields(snap)
    assert sum(str(max(direct[n]["registered_at"], writer.SITE_REGISTERED_AT_FLOOR)) == CSV[n]["registered_at"]
               for n in CSV) == 128
    assert sum(direct[n]["registered_at"] < writer.SITE_REGISTERED_AT_FLOOR for n in CSV) == 50
    assert min(direct[n]["registered_at"] for n in CSV) == 1_411_451
    markers = {}
    for n, text in PAGE.items():
        mark = re.sub(r"<[^>]*>", "", text.split("</a>", 1)[1].split('<a href="https://taostats', 1)[0])
        markers[n] = mark.replace("&nbsp;", "").strip()
    young = {n for n in CSV if direct[n]["registered_at"] > snap.block - 365 * 7200}
    skull = {n for n in CSV if ours[n][2]["dissolve_regime_b"]}
    assert {n for n, mark in markers.items() if mark == "+"} == young - skull
    assert (len(young - skull), len(skull), sum(mark == "" for mark in markers.values())) == (15, 24, 89)


def test_d14_protocol_alpha(golden):
    snap, ours = golden
    direct = fields.snapshot_fields(snap)
    assert count((ours[n][1]["alpha_protocol"], float(CSV[n]["alpha_protocol"])) for n in CSV) == 128
    assert sum(CSV[n]["alpha_protocol"] == "0" for n in CSV) == sum(direct[n]["alpha_protocol"] == 0 for n in CSV) == 30


def test_d15_burnpct(golden):
    """Today = 0.41 x the site's own miner_burn on 128 of 128. Ours = the own miner slot x MinerBurned. The chain
    shows 0 burned on 69 rows, and 68 of them equal the site; the one that does not is SN44 (chain 0, site
    100.0000). 59 rows burn (42 on the default 0.41000229 slot, 17 on an owner-set slot). On 37 rows the site's
    miner_burn is not the chain's MinerBurned at H."""
    snap, ours = golden
    direct = fields.snapshot_fields(snap)
    assert sum(f"{100 * SITE[n]['burnpct'] / 0.41:.4f}" == CSV[n]["miner_burn"] for n in CSV) == 128
    assert count((ours[n][0]["burnpct"], SITE[n]["burnpct"]) for n in CSV) == 68
    burned = {n for n in CSV if direct[n]["miner_burned"] > 0}
    default = {n for n in CSV if direct[n]["miner_slot"] == fields.canonical_weights()[4]}
    assert (len(burned), len(burned & default), len(burned - default)) == (59, 42, 17)
    assert sum(f"{ours[n][2]['miner_burn']:.4f}" != CSV[n]["miner_burn"] for n in CSV) == 37


def test_d16_percent_columns(site):
    for key, column in (("low_ratio_pct", "low_price/price%"), ("liq_ratio_pct", "liq_price/price%"),
                        ("alpha_burned_pct", "alpha_burned%")):
        assert sum(f"{site[n][key]:.4f}" == CSV[n][column] for n in CSV) == 128


def test_d06_d07_site_fitted_th_and_th0f(golden, site):
    _, ours = golden
    assert sum(CSV[n]["TH"] == "3000" for n in CSV) == 128
    assert count((site[n]["TH0f"], float(CSV[n]["TH0f"])) for n in CSV) == 128  # TH / tao_in
    assert count((ours[n][2]["TH0f"], float(CSV[n]["TH0f"])) for n in CSV) == 128


def test_open_fields_relations_hold_but_their_inputs_are_unknown():
    """D06-D08, D10: the relations among site-only columns hold, but phi and abought have no known formula, so
    stakef, phi, adebt, abought and underwater stay null (D00). phi is not a constant: 0.05 on 122 rows."""
    def num(n, column):
        return float(CSV[n][column])
    assert sum(abs(num(n, "TH0f") - num(n, "stakef") - num(n, "phi")) <= 1e-9 for n in CSV) == 128
    assert count(((num(n, "adebt"), num(n, "alpha_in") * num(n, "phi")) for n in CSV), tol=1e-6) == 128
    assert sum((CSV[n]["underwater"] == "True") == (num(n, "abought") <= num(n, "adebt")) for n in CSV) == 128
    assert sum(CSV[n]["gain"] == CSV[n]["gain3000"] for n in CSV) == 128
    assert sum(abs(num(n, "phi") - 0.05) <= 1e-12 for n in CSV) == 122


def test_why_our_numbers_differ(golden):
    """A44 at golden block 2: the counts in the README table."""
    snap, ours = golden
    legacy = {n: ours[n][0] for n in CSV}
    same = {key: count((legacy[n][key], SITE[n][key]) for n in CSV)
            for key in writer.LEGACY_KEYS if key != "yield_4wpct"}
    assert same == {"price": 128, "trading_price": 128, "low_price": 0, "tao_in": 128, "alpha_in": 128,
                    "alpha_out": 63, "alpha_held": 0, "alpha_burned": 0, "alpha_ratio": 0, "tao_locked": 0,
                    "tao_dereg_excess": 81, "liq_price": 0, "root_prop": 0, "burnpct": 68}
    assert all(legacy[n]["yield_4wpct"] is None for n in CSV)
    # alpha_out: the site is higher by exactly 17,473 alpha on 63 rows, 4,950 on SN65 and 2,003 on SN66 (OPEN)
    offsets = {n: round(SITE[n]["alpha_out"] - legacy[n]["alpha_out"], 6) for n in CSV}
    gaps = sorted(offset for offset in offsets.values() if offset)
    assert (gaps.count(17_473), len(gaps), offsets[65], offsets[66]) == (63, 65, 4_950, 2_003)
    # root_prop: the site's = R w / (R w + alpha_in + alpha_out) on its own end-of-H numbers (128 of 128);
    # ours = the RootProp the block-start hook stored (rel within 1e-5 on the 63 rows with the same alpha_out)
    tao_weight = snap.globals["TaoWeight"] / (2**64 - 1)
    rw = snap.root["SubnetTAO"] / 10**9 * tao_weight
    assert count((rw / (rw + SITE[n]["alpha_in"] + SITE[n]["alpha_out"]), SITE[n]["root_prop"]) for n in CSV) == 128
    assert count(((legacy[n]["root_prop"], SITE[n]["root_prop"]) for n in CSV if not offsets[n]), tol=1e-5) == 63
    # alpha_held: the site's is higher on 105 rows; its alpha_burned = alpha_out - alpha_held on every row
    assert sum(SITE[n]["alpha_held"] > legacy[n]["alpha_held"] for n in CSV) == 105
    assert count((SITE[n]["alpha_burned"], SITE[n]["alpha_out"] - SITE[n]["alpha_held"]) for n in CSV) == 128


def test_the_four_yield_columns_against_the_site(golden):
    """The CSV columns yield_per_day% .. yield_per_year% at 4 decimals: ours are the observed yields (the next block's
    validator alpha over the staked base S0); the site's base is not known yet. Equal cells: 21, 1, 0 and 0 of 128."""
    _, ours = golden
    same = [sum(f"{ours[n][2][key]:.4f}" == CSV[n][f"{key}%"] for n in CSV) for key, *_ in fields.YIELDS]
    assert same == [21, 1, 0, 0]
    assert (CSV[72]["yield_per_day%"], f"{ours[72][2]['yield_per_day']:.4f}") == ("0.1374", "0.1611")
