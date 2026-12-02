"""Our rows against the dtaostats.io capture of golden block 2 (block 9,631,888, 2026-12-02T04:49:10Z;
tests/fixtures/dtaostats-io-044910Z/): the site's formulas, the modelling choices (dtaostats/choices.py) and the
"why our numbers differ" table of README.md.

Parity = recompute a field with fields.site_metrics from the capture row's own inputs and compare within rel 1e-9
(tao_dereg_excess: the same sign and within abs 2.5e-4, the site's own rounding). The chain checks compare our
golden-2 values with the same capture. Every count is asserted exactly, so a change on either side shows here.
"""

import csv
import io
import json
import re

import pytest

from dtaostats import choices, fields, reads, writer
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
LEGACY = [key for key in writer.LEGACY_KEYS if key != "yield_4wpct"]  # yield_4wpct waits for the simulation
YIELD_COLUMNS = [f"{key}%" for key, *_ in fields.YIELDS]
PRINTED = ("low_price/price%", "liq_price/price%", "alpha_burned%", *YIELD_COLUMNS)  # 4-decimal CSV cells
# The site's alpha_out patch, in alpha: 17,473 on netuids 1 to 64, 4,950 on 65, 2,003 on 66
PATCH = {**dict.fromkeys(range(1, 65), 17_473), 65: 4_950, 66: 2_003}
STALE_MINER_BURN = [12, 43, 44, 93, 120]


def close(a, b, tol=1e-9):
    return abs(a - b) <= tol * max(abs(a), abs(b))


def count(pairs, tol=1e-9):
    return sum(close(a, b, tol) for a, b in pairs)


def run_rows(snap, **env):
    """({netuid: (legacy, observed, site)}, {netuid: CSV row}) of our run on snap with the choices in env."""
    found = writer.rows(snap, None, choices.parse(env))
    table = {int(row["sn"]): row for row in csv.DictReader(io.StringIO(writer.render_csv(found)))}
    return {netuid: (legacy, observed, site) for netuid, legacy, observed, site, _ in found}, table


@pytest.fixture(scope="module")
def golden():
    """(snapshot, {netuid: (legacy, observed, site)}) of our run at golden block 2, with the default choices."""
    node, clock = FakeNode(), FakeClock()
    client = Client("http://node.invalid", post=node, clock=clock, sleep=clock.sleep)
    snap = reads.snapshot(reads.fetch(client, node.head, (), SELFCHECK_NETUID))
    return snap, {netuid: (legacy, observed, site) for netuid, legacy, observed, site, _ in writer.rows(snap)}


@pytest.fixture(scope="module")
def by_default(golden):
    """run_rows with every choice at its default."""
    return run_rows(golden[0])


@pytest.fixture(scope="module")
def as_site(golden):
    """run_rows with ALPHA_OUT=site (the site's patch), every other choice at its default."""
    return run_rows(golden[0], ALPHA_OUT="site")


@pytest.fixture(scope="module")
def site(golden):
    """{netuid: site_metrics on the capture row's own inputs}; today's fixed 0.41 miner share."""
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


def test_with_the_sites_alpha_out_every_legacy_key_is_the_sites(golden, as_site):
    """Test A. With ALPHA_OUT=site and every other choice at its default, each legacy key equals the site's on 128
    of 128 rows at rel 1e-9, with two exceptions that are no choice: tao_dereg_excess (88 at rel 1e-9; all 128 with
    the same sign and within abs 2.5e-4) and burnpct, which is 0.41 x MinerBurned, the chain's value at the block,
    on 128 rows and the site's on 89: on the other 39 the site's miner_burn is not the chain's (see
    test_the_sites_miner_burn_is_floored_to_65535_parts_or_stale). The 4-decimal CSV cells, the four yields among
    them, are the site's text on 128 of 128, eq_price and alpha_in/alpha_held the site's numbers at rel 1e-9."""
    snap, _ = golden
    ours, table = as_site
    direct = fields.snapshot_fields(snap)
    same = {key: count((ours[n][0][key], SITE[n][key]) for n in CSV) for key in LEGACY}
    assert same == {**dict.fromkeys(LEGACY, 128), "tao_dereg_excess": 88, "burnpct": 89}
    pairs = [(ours[n][0]["tao_dereg_excess"], SITE[n]["tao_dereg_excess"]) for n in CSV]
    assert sum((a > 0) == (b > 0) and abs(a - b) <= 2.5e-4 for a, b in pairs) == 128
    assert sum(ours[n][0]["burnpct"] == 0.41 * (direct[n]["miner_burned"] / 2**32) for n in CSV) == 128
    stale = {n for n in CSV if not close(direct[n]["miner_burned"] / 2**32, SITE[n]["burnpct"] / 0.41)}
    assert len(stale) == 39 and {n for n in CSV if not close(ours[n][0]["burnpct"], SITE[n]["burnpct"])} == stale
    assert {column: sum(table[n][column] == CSV[n][column] for n in CSV) for column in PRINTED} == dict.fromkeys(
        PRINTED, 128)
    for column in ("eq_price", "alpha_in/alpha_held"):
        assert count((float(table[n][column]), float(CSV[n][column])) for n in CSV) == 128


def test_by_default_the_only_differences_from_the_site_are_the_alpha_out_patch(golden, by_default, as_site):
    """Test B. With every choice at its default (ALPHA_OUT=chain), a row differs from Test A's only on the 65 rows
    the site's alpha_out patch touches (netuids 1 to 66; 57 has not started), and there exactly as the patch
    predicts: alpha_out and alpha_burned lower by 17,473 alpha (4,950 on SN65, 2,003 on SN66), root_prop =
    R w / (R w + alpha_in + alpha_out) with the lower alpha_out, and each yield scaled by (1 - our root_prop) /
    (1 - the site's). The CSV columns that change are the ones made from those keys, on the same rows; `observed`
    keeps the chain's numbers, so only its alpha_burned_pct, the twin of alpha_burned%, changes."""
    snap, _ = golden
    ours, table = by_default
    site_rows, site_table = as_site
    patched = {n for n in CSV if n in PATCH}
    assert len(patched) == 65 and 57 not in CSV
    assert {n for n in CSV if ours[n][0] != site_rows[n][0]} == patched
    assert {key for n in CSV for key in LEGACY if ours[n][0][key] != site_rows[n][0][key]} == {
        "alpha_out", "alpha_burned", "root_prop"}
    assert {n: amount / 10**9 for n, amount in fields.SITE_ALPHA_OUT_PATCH.items()} == PATCH
    assert sum(round(SITE[n]["alpha_out"] - ours[n][0]["alpha_out"], 6) == PATCH[n] for n in patched) == 65
    assert sum(round(SITE[n]["alpha_burned"] - ours[n][0]["alpha_burned"], 6) == PATCH[n] for n in patched) == 65
    rw = snap.root["SubnetTAO"] / 10**9 * (snap.globals["TaoWeight"] / (2**64 - 1))
    assert count((ours[n][0]["root_prop"], rw / (rw + SITE[n]["alpha_in"] + SITE[n]["alpha_out"] - PATCH[n]))
                 for n in patched) == 65
    for key, *_ in fields.YIELDS:
        scale = {n: (1 - ours[n][0]["root_prop"]) / (1 - site_rows[n][0]["root_prop"]) for n in patched}
        assert count((ours[n][2]["legacy_yields"][key], site_rows[n][2]["legacy_yields"][key] * scale[n])
                     for n in patched) == 65
    changed = {column: {n for n in CSV if table[n][column] != site_table[n][column]} for column in writer.COLUMNS}
    changed = {column: rows for column, rows in changed.items() if rows}
    assert set(changed) == {"alpha_out", "alpha_burned", "alpha_burned%", "root_prop", *YIELD_COLUMNS,
                            "observed.alpha_burned_pct"}
    assert all(rows <= patched for rows in changed.values())
    assert {key for n in CSV for key in ours[n][1] if ours[n][1][key] != site_rows[n][1][key]} == {
        "alpha_burned_pct"}


def test_the_pool_formulas(site):
    assert count((site[n]["tao_locked"], SITE[n]["tao_locked"]) for n in CSV) == 128
    assert count((site[n]["tao_locked"], float(CSV[n]["tao_locked"])) for n in CSV) == 128
    assert count((site[n]["low_price"], SITE[n]["low_price"]) for n in CSV) == 128
    assert count((site[n]["eq_price"], float(CSV[n]["eq_price"])) for n in CSV) == 128
    assert count((site[n]["price"], SITE[n]["price"]) for n in CSV) == 128
    assert count((site[n]["alpha_ratio"], SITE[n]["alpha_ratio"]) for n in CSV) == 128


def test_liq_price_has_two_regimes_split_at_the_refund_block(golden, site):
    """104 rows registered by 8,238,082 use T / Hd, 24 registered from 8,409,860 use T / (A + Hd); the chain's
    TaoInRefundDeploymentBlock 8,334,450 lies between, and the 24 are exactly the page's skull rows."""
    refund_block = golden[0].globals["TaoInRefundDeploymentBlock"]
    b = {n for n in CSV if site[n]["dissolve_regime_b"]}
    assert (len(b), refund_block) == (24, 8_334_450)
    assert max(int(CSV[n]["registered_at"]) for n in CSV if n not in b) == 8_238_082
    assert min(int(CSV[n]["registered_at"]) for n in b) == 8_409_860
    assert count((site[n]["liq_price"], SITE[n]["liq_price"]) for n in CSV if n not in b) == 104
    assert count((site[n]["liq_price"], SITE[n]["liq_price"]) for n in b) == 24
    assert {n for n, text in PAGE.items() if SKULL in text} == b


def test_dereg_excess_sign_mask_and_tolerance(site):
    pairs = [(site[n]["tao_dereg_excess"], SITE[n]["tao_dereg_excess"]) for n in CSV]
    assert sum(b > 0 for _, b in pairs) == 47
    assert sum((a > 0) == (b > 0) for a, b in pairs) == 128  # 47 positives + 81 zeros
    assert sum(abs(a - b) <= 2.5e-4 for a, b in pairs) == 128
    assert count([(a, b) for a, b in pairs if b > 0], tol=1e-5) == 47  # max rel 8.2e-6 on the positives
    assert count(pairs) == 88  # the 81 zeros + 7 positives at rel 1e-9


def site_trading_price(row):
    """Swap pallet/balancer.rs:215-228 (price = (w1 / w2) y / x): price x (1 - w2) / w2, on a capture row's own
    inputs. The site's row formula only: we publish the chain's spot (chain.amm.spot), which takes the mechanism."""
    w2 = float(row["w2"])
    return (1.0 - w2) * float(row["tao_in"]) / (w2 * float(row["alpha_in"]))


def test_quote_weight_and_trading_price(golden):
    """The site's trading_price is site_trading_price on its own row (128 of 128); ours, the chain's spot bits /
    2^64, equals it within rel 1e-9 on the same 128 rows."""
    snap, ours = golden
    direct = fields.snapshot_fields(snap)
    assert count((site_trading_price(CSV[n]), SITE[n]["trading_price"]) for n in CSV) == 128
    assert count((direct[n]["quote"] / 10**18, float(CSV[n]["w2"])) for n in CSV) == 128
    assert sum(direct[n]["quote"] / 10**18 == float(CSV[n]["w2"]) for n in CSV) == 94  # bit-equal floats
    assert sum(direct[n]["quote"] == 5 * 10**17 for n in CSV) == 11
    assert count((ours[n][0]["trading_price"], SITE[n]["trading_price"]) for n in CSV) == 128


def test_moving_price_and_the_dereg_row(golden):
    """The page's m.price (3 decimals, all 128 in m-tau / alpha) is SubnetMovingPrice; the one `now` row is
    get_subnet_to_prune (our dereg_next)."""
    snap, _ = golden
    direct = fields.snapshot_fields(snap)
    texts = {n: MPRICE.search(PAGE[n]).groups() for n in PAGE}
    assert sum(f"{direct[n]['moving_price'] / 2**32 / UNITS[unit]:.3f}" == text
               for n, (text, unit, _) in texts.items()) == 128
    assert [n for n, (*_, now) in texts.items() if now] == [snap.subnet_to_prune] == [40]


def test_registered_at_and_the_markers(golden):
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


def test_protocol_alpha(golden):
    snap, ours = golden
    direct = fields.snapshot_fields(snap)
    assert count((ours[n][1]["alpha_protocol"], float(CSV[n]["alpha_protocol"])) for n in CSV) == 128
    assert sum(CSV[n]["alpha_protocol"] == "0" for n in CSV) == sum(direct[n]["alpha_protocol"] == 0 for n in CSV) == 30


def test_burnpct_is_a_miner_share_times_minerburned(golden):
    """Today = 0.41 x the site's own miner_burn on 128 of 128. BURN_PCT=site (the default) = 0.41 x MinerBurned,
    the site's on the 89 rows where its miner_burn is the chain's. BURN_PCT=slot = the subnet's own miner slot x
    MinerBurned (observed.burn_share on every row): the chain shows 0 burned on 69 rows, and 68 of them equal the
    site; the one that does not is SN44 (chain 0, site 100.0000). 59 rows burn (42 on the default 0.41000229 slot,
    17 on an owner-set slot)."""
    snap, ours = golden
    slot, _ = run_rows(snap, BURN_PCT="slot")
    direct = fields.snapshot_fields(snap)
    assert sum(f"{100 * SITE[n]['burnpct'] / 0.41:.4f}" == CSV[n]["miner_burn"] for n in CSV) == 128
    assert count((ours[n][0]["burnpct"], SITE[n]["burnpct"]) for n in CSV) == 89
    assert count((slot[n][0]["burnpct"], SITE[n]["burnpct"]) for n in CSV) == 68
    assert all(slot[n][0]["burnpct"] == ours[n][1]["burn_share"] == slot[n][1]["burn_share"] for n in CSV)
    burned = {n for n in CSV if direct[n]["miner_burned"] > 0}
    default = {n for n in CSV if direct[n]["miner_slot"] == fields.canonical_weights()[4]}
    assert (len(burned), len(burned & default), len(burned - default)) == (59, 42, 17)


def test_the_sites_miner_burn_is_floored_to_65535_parts_or_stale(golden, by_default):
    """miner_burn is 100 x MinerBurned at the block, the chain's value (no choice). The site's is that value floored
    to 65535 parts, 100 x floor(MinerBurned x 65535) / 65535, on 123 of 128 rows; on the other 5 (SN12, 43, 44, 93
    and 120) it shows 0 or 100 where the chain holds another value. Our cells equal the site's on 91 rows."""
    snap, _ = golden
    _, table = by_default
    direct = fields.snapshot_fields(snap)
    floored = {n: f"{100 * ((direct[n]['miner_burned'] * 65535) >> 32) / 65535:.4f}" for n in CSV}
    assert sum(floored[n] == CSV[n]["miner_burn"] for n in CSV) == 123
    assert sorted(n for n in CSV if floored[n] != CSV[n]["miner_burn"]) == STALE_MINER_BURN
    assert [CSV[n]["miner_burn"] for n in STALE_MINER_BURN] == ["0.0000", "0.0000", "100.0000", "100.0000", "0.0000"]
    assert all(table[n]["miner_burn"] == f"{100 * direct[n]['miner_burned'] / 2**32:.4f}" for n in CSV)
    assert sum(table[n]["miner_burn"] == CSV[n]["miner_burn"] for n in CSV) == 91


def test_percent_columns(site):
    for key, column in (("low_ratio_pct", "low_price/price%"), ("liq_ratio_pct", "liq_price/price%"),
                        ("alpha_burned_pct", "alpha_burned%")):
        assert sum(f"{site[n][key]:.4f}" == CSV[n][column] for n in CSV) == 128


def test_site_fitted_th_and_th0f(golden, site):
    _, ours = golden
    assert sum(CSV[n]["TH"] == "3000" for n in CSV) == 128
    assert count((site[n]["TH0f"], float(CSV[n]["TH0f"])) for n in CSV) == 128  # TH / tao_in
    assert count((ours[n][2]["TH0f"], float(CSV[n]["TH0f"])) for n in CSV) == 128


# The trade-model columns against the site's on the capture row's own inputs: the largest rel error allowed, each at
# or below the worst one the offline analysis of the capture found (0, 0, 0, 0, 3.3e-15, 4.2e-16 and 2.93e-14)
TRADE_TOL = {"TH0f": 0, "stakef": 0, "phi": 0, "adebt": 0, "X1": 3.3e-15, "X2": 4.2e-16, "abought": 2.93e-14}


def test_the_trade_model_columns_fit_the_sites_on_its_own_inputs(site):
    """fields.trade_model, a TH = 3000 TAO position: TH0f = TH / tao_in, stakef = max(0, TH0f - 0.05), phi = TH0f -
    stakef, adebt = alpha_in x phi, Q = (1 - phi)^(-1 / w2), X1 = 1 / (1 + stakef x Q), X2 = 1 + X1 x (Q - 1),
    e = w2 / (1 - w2), abought = alpha_in x X1^e x (1 - X2^-e), underwater = abought < adebt. w2 is the site's
    column of that name, the pool's quote weight (test_quote_weight_and_trading_price). On each capture row's own
    inputs every column is the site's within TRADE_TOL on 128 of 128 rows, underwater on 128 (72 True). phi is 0.05
    on 122 rows; on the other 6, TH0f <= 0.05, stakef is 0 and phi is TH0f."""
    for column, tol in TRADE_TOL.items():
        assert count(((site[n][column], float(CSV[n][column])) for n in CSV), tol) == 128, column
    assert sum(str(site[n]["underwater"]) == CSV[n]["underwater"] for n in CSV) == 128
    assert sum(CSV[n]["underwater"] == "True" for n in CSV) == 72
    assert sum(abs(site[n]["phi"] - 0.05) <= 1e-12 for n in CSV) == 122
    assert sum(site[n]["stakef"] == 0 for n in CSV) == sum(CSV[n]["stakef"] == "0" for n in CSV) == 6


def test_our_trade_model_columns_against_the_sites(by_default):
    """Our golden run, from the chain's tao_in, alpha_in and quote weight (equal to the capture's but in the last
    bits): each trade-model column within rel 1e-13 of the site's on 128 of 128 rows, underwater on 128, and a zero
    stakef written 0, as the site writes it."""
    _, table = by_default
    for column in TRADE_TOL:
        assert count(((float(table[n][column]), float(CSV[n][column])) for n in CSV), 1e-13) == 128, column
    assert sum(table[n]["underwater"] == CSV[n]["underwater"] for n in CSV) == 128
    assert sum(table[n]["stakef"] == CSV[n]["stakef"] == "0" for n in CSV) == 6


def test_f_and_the_gains_stay_open(by_default):
    """F has no known formula yet. The site's gain = tao_in x (1 - F) on 128 of 128 rows (exactly), and gain3000 =
    gain, so gain and gain100 .. gain140000 wait for F: empty cells."""
    _, table = by_default
    assert count(((float(CSV[n]["gain"]), float(CSV[n]["tao_in"]) * (1 - float(CSV[n]["F"]))) for n in CSV), 0) == 128
    assert sum(CSV[n]["gain"] == CSV[n]["gain3000"] for n in CSV) == 128
    assert fields.OPEN == ("F", "gain", "gain100", "gain300", "gain1000", "gain3000", "gain10000", "gain30000",
                           "gain140000")
    assert all(table[n][column] == "" for n in CSV for column in fields.OPEN)


def test_why_our_numbers_differ(golden):
    """At golden block 2 with the default choices: the counts in the README table."""
    snap, ours = golden
    legacy = {n: ours[n][0] for n in CSV}
    same = {key: count((legacy[n][key], SITE[n][key]) for n in CSV) for key in LEGACY}
    assert same == {**dict.fromkeys(LEGACY, 128), "alpha_out": 63, "alpha_burned": 63, "root_prop": 63,
                    "tao_dereg_excess": 88, "burnpct": 89}
    assert all(legacy[n]["yield_4wpct"] is None for n in CSV)
    # alpha_out: the site is higher by exactly 17,473 alpha on 63 rows, 4,950 on SN65 and 2,003 on SN66
    offsets = {n: round(SITE[n]["alpha_out"] - legacy[n]["alpha_out"], 6) for n in CSV}
    gaps = sorted(offset for offset in offsets.values() if offset)
    assert (gaps.count(17_473), len(gaps), offsets[65], offsets[66]) == (63, 65, 4_950, 2_003)
    # root_prop: the site's = R w / (R w + alpha_in + alpha_out) on its own numbers (128 of 128); the RootProp the
    # block-start hook stored (ROOT_PROP=stored) is within rel 1e-5 of it on the 63 rows with the same alpha_out
    tao_weight = snap.globals["TaoWeight"] / (2**64 - 1)
    rw = snap.root["SubnetTAO"] / 10**9 * tao_weight
    assert count((rw / (rw + SITE[n]["alpha_in"] + SITE[n]["alpha_out"]), SITE[n]["root_prop"]) for n in CSV) == 128
    stored = {n: ours[n][1]["root_prop_stored"] for n in CSV}
    assert count(((stored[n], SITE[n]["root_prop"]) for n in CSV if not offsets[n]), tol=1e-5) == 63
    # alpha_held: the site's (TotalAlphaStaked + SubnetProtocolAlpha) is above the chain's counters, SubnetAlphaOut
    # - AlphaAssets.AlphaBurned (ALPHA_HELD=unburned), on 105 rows; its alpha_burned = alpha_out - alpha_held on all
    assert sum(SITE[n]["alpha_held"] > ours[n][1]["alpha_out_unburned"] for n in CSV) == 105
    assert count((SITE[n]["alpha_burned"], SITE[n]["alpha_out"] - SITE[n]["alpha_held"]) for n in CSV) == 128


def test_the_four_yield_columns_against_the_site(golden, by_default, as_site):
    """Today's CSV columns yield_per_day% .. yield_per_year% at 4 decimals. YIELD_BASE=site (the default): 0.41 of
    each block's alpha-out emission, less the site's root share, over TotalAlphaStaked (fields.site_yields): the
    site's text on 128 of 128 rows with ALPHA_OUT=site, and on 103, 65, 63 and 63 with the default ALPHA_OUT=chain
    (the lower alpha_out raises root's share on the patched rows). The observed yields (YIELD_BASE=stake: the next
    block's validator alpha over the staked base S0) equal the site's cells on 21, 1, 0 and 0 rows."""
    _, ours = golden
    for (_, table), same in ((as_site, [128] * 4), (by_default, [103, 65, 63, 63])):
        assert [sum(table[n][column] == CSV[n][column] for n in CSV) for column in YIELD_COLUMNS] == same
    observed = [sum(f"{ours[n][1][key]:.4f}" == CSV[n][f"{key}%"] for n in CSV) for key, *_ in fields.YIELDS]
    assert observed == [21, 1, 0, 0]
    assert (CSV[72]["yield_per_day%"], f"{ours[72][1]['yield_per_day']:.4f}") == ("0.1374", "0.1611")
