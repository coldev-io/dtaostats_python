"""fields.snapshot_fields against the chain's own report (DynamicInfo) at the same hash, and the rules of
fields.site_metrics and of the modelling choices' legacy inputs (fields.legacy_inputs)."""

import ast
import dataclasses
import pathlib

import pytest

from dtaostats import choices, fields, reads, writer
from dtaostats.chain.fixed import U64_MAX, udiv
from dtaostats.decode import decode
from .fakes import SELFCHECK_NETUID, _recorded

# v497 DynamicInfo (pallets/subtensor/src/rpc_info/dynamic_info.rs:11-33): the Compact fields, in order
COMPACTS = (("tempo", 16), ("last_step", 64), ("blocks_since_last_step", 64), ("emission", 64), ("alpha_in", 64),
            ("alpha_out", 64), ("tao_in", 64), ("alpha_out_emission", 64), ("alpha_in_emission", 64),
            ("tao_in_emission", 64), ("pending_alpha_emission", 64), ("pending_root_emission", 64),
            ("subnet_volume", 128), ("network_registered_at", 64))
# DynamicInfo field -> the fields.snapshot_fields field it reports (dynamic_info.rs:55-72)
SAME = {"tempo": "tempo", "last_step": "last_step", "alpha_in": "alpha_in", "alpha_out": "alpha_out",
        "tao_in": "tao_in", "alpha_out_emission": "last_participant_alpha", "alpha_in_emission": "last_pool_alpha",
        "tao_in_emission": "last_pool_tao", "network_registered_at": "registered_at", "moving_price": "moving_price"}


def dynamic_info(r):
    info = {"netuid": r.compact(16)}
    r.take(64)  # owner hotkey and coldkey (2 x AccountId32): skipped, never kept
    r.vec(lambda: r.compact(8))  # subnet_name
    r.vec(lambda: r.compact(8))  # token_symbol
    info.update((name, r.compact(bits)) for name, bits in COMPACTS)
    r.option(lambda: [r.byte_vec() for _ in range(8)])  # SubnetIdentityV3: 8 byte vectors
    info["moving_price"] = r.i128()  # I96F32 bits
    return info


def pending_alpha(server, validator):
    """DynamicInfo's pending_alpha_emission: the server + validator pendings, saturating at u64::MAX as the
    runtime adds them (rpc_info/dynamic_info.rs:65-67)."""
    return min(U64_MAX, server + validator)


def recorded_dynamic_info():
    """{netuid: DynamicInfo numbers} from the golden fixture's get_all_dynamic_info answer (every byte decoded)."""
    hex_value = next(result for request, result in _recorded("9631888")
                     if request["params"][0] == "SubnetInfoRuntimeApi_get_all_dynamic_info")
    infos = decode(hex_value, lambda r: r.vec(lambda: r.option(lambda: dynamic_info(r))))
    return {info["netuid"]: info for info in infos if info is not None}


def test_snapshot_fields_equal_the_chains_dynamic_info_at_the_same_hash(node, client):
    """Golden block 2: get_all_dynamic_info reports 132 subnets (root, the 3 not started, the 128 rows). On all
    128 rows every DynamicInfo number equals function 1: the 10 direct fields, pending_alpha_emission = the
    server + validator pendings, saturating (:65-67), blocks_since_last_step = H - last_step (:42), and the hard zeros
    emission and pending_root_emission (:58, :68). RootProp and SubnetProtocolAlpha are not in DynamicInfo:
    test_site.py checks them against the site capture of the same block."""
    snap = reads.snapshot(reads.fetch(client, node.head, (), SELFCHECK_NETUID))
    direct = fields.snapshot_fields(snap)
    infos = recorded_dynamic_info()
    assert len(direct) == 128 and len(infos) == 132
    assert sorted(set(infos) - set(direct)) == [0, 57, 109, 131]
    equal = 0
    for netuid, row in direct.items():
        info = infos[netuid]
        equal += ({key: info[key] for key in SAME} == {key: row[name] for key, name in SAME.items()}
                  and info["pending_alpha_emission"] == pending_alpha(row["pending_server"], row["pending_validator"])
                  and info["blocks_since_last_step"] == max(0, snap.block - row["last_step"])
                  and info["emission"] == info["pending_root_emission"] == 0)
    assert equal == 128
    # the pendings DynamicInfo does not report: root alpha dividends, owner cut, gamma
    assert [sum(row[key] > 0 for row in direct.values())
            for key in ("pending_root_alpha", "pending_owner", "pending_gamma")] == [128, 126, 7]


def test_the_pending_alpha_oracle_saturates_as_dynamic_info_does():
    """Server u64::MAX + validator 1 is reported as u64::MAX, not 2^64."""
    assert pending_alpha(U64_MAX, 1) == pending_alpha(U64_MAX - 1, 1) == U64_MAX
    assert pending_alpha(U64_MAX - 2, 1) == U64_MAX - 1 and pending_alpha(2, 3) == 5


def test_snapshot_fields_leaves_root_out_by_its_netuid(node, client):
    """Golden-2 root has FirstEmissionBlockNumber None but SubtokenEnabled true, so not_started keeps it. Fed all
    132 decoded entries with root inside, fields.snapshot_fields still gives the 128 rows."""
    snap = reads.snapshot(reads.fetch(client, node.head, (), SELFCHECK_NETUID))
    every = dataclasses.replace(snap, subnets={0: snap.root, **snap.subnets})
    assert len(every.subnets) == 132 and fields.not_started(every) == [57, 109, 131]
    direct = fields.snapshot_fields(every)
    assert len(direct) == 128
    assert sorted(set(every.subnets) - set(direct)) == [0, 57, 109, 131]


def test_subnet_fields_takes_the_miner_slot_of_the_emission_weights():
    """emission_weights.rs:256,284-290: absent = the default vector, short = zero-padded; slot 5 is the miner's."""
    values = dict.fromkeys(fields.DIRECT.values(), 1)
    assert fields.subnet_fields({**values, "SubnetEmissionWeights": None})["miner_slot"] == \
        fields.canonical_weights()[4]
    assert fields.subnet_fields({**values, "SubnetEmissionWeights": (1, 2, 3, 4, 5)})["miner_slot"] == 5
    assert fields.subnet_fields({**values, "SubnetEmissionWeights": (1, 2, 3)})["miner_slot"] == 0


SITE_ROW = dict(tao_in=3.0, alpha_in=10.0, alpha_out=6.0, alpha_held=5.0, alpha_burned=1.0, alpha_protocol=0.0,
                weight=(1, 2), registered_at=1, refund_block=2, miner_burned=0.5, miner_slot=0.41)


def test_burnpct_is_the_chosen_miner_share_times_minerburned():
    """burnpct = a miner share x MinerBurned. BURN_PCT=site (the default): the site's flat 0.41, today's 0.41 x
    miner_burn / 100. BURN_PCT=slot: the subnet's own miner slot as the U96F32 fraction the chain applies
    (run_coinbase.rs:380): 0.41000229 for the v497 default slot, its own share for another (SN72's owner-set
    33.001% slot)."""
    assert fields.site_metrics(**SITE_ROW)["burnpct"] == 0.41 * 0.5
    assert fields.site_metrics(**{**SITE_ROW, "miner_slot": 0.33001})["burnpct"] == 0.33001 * 0.5
    default = udiv(fields.canonical_weights()[4], U64_MAX, 32) / 2**32
    assert round(default, 8) == 0.41000229
    values = {"SubnetTAO": 3, "SubnetAlphaIn": 10, "SubnetAlphaOut": 6, "AlphaAssets.AlphaBurned": 1,
              "SubnetProtocolAlpha": 0, "Swap.SwapBalancer": 5 * 10**17, "NetworkRegisteredAt": 1,
              "MinerBurned": 1 << 31, "SubnetEmissionWeights": None}
    row = fields.subnet_fields({**dict.fromkeys(fields.DIRECT.values(), 0), **values})
    assert fields.own_miner_share(row) == default
    for burn_pct, share in (("site", 0.41), ("slot", default)):
        inputs = fields.legacy_inputs(1, row, choices.Choices(burn_pct=burn_pct), 0.0)
        assert inputs["miner_share"] == share
        assert writer.subnet_metrics(row, 2, inputs)["burnpct"] == share * 0.5


def test_the_two_late_maps_read_their_storage_defaults_when_absent():
    """TotalAlphaStaked (a ValueQuery u64, lib.rs:2259-2262) reads 0 and SubnetEpochConsensus (ValueQuery, default
    Yuma, lib.rs:654-661) reads Yuma when a recording does not hold them; only Null gives the drain note."""
    values = {key: 1 for key in fields.DIRECT.values() if key not in fields.LATE_DEFAULTS}
    row = fields.subnet_fields({**values, "SubnetEmissionWeights": None})
    assert (row["alpha_staked"], row["epoch_consensus"]) == (0, "Yuma")
    assert fields.drain_note(row) is None
    assert fields.drain_note({**row, "epoch_consensus": "Null"}) == (
        "null consensus: if no UID holds stake, this drain goes to miners, not validators")


def test_legacy_inputs_follow_the_choices():
    """alpha_out 600, alpha_in 1000, AlphaBurned 100, TotalAlphaStaked 495, protocol 5 (alpha), RootProp 1/2. The
    site's alpha_out patch is 17,473 alpha on netuids 1 to 64, 4,950 on 65, 2,003 on 66 and none above; the site's
    alpha_held is TotalAlphaStaked + protocol, its alpha_burned the chosen alpha_out less that, its root_prop
    R w / (R w + alpha_in + the chosen alpha_out), undefined (None) when that sum is 0."""
    rao = 10**9
    row = {"alpha_out": 600 * rao, "alpha_in": 1000 * rao, "alpha_burned": 100 * rao, "alpha_staked": 495 * rao,
           "alpha_protocol": 5 * rao, "root_prop": 1 << 31, "miner_slot": fields.canonical_weights()[4]}
    chain = fields.legacy_inputs(1, row, choices.DEFAULT, 400.0)
    assert chain == {"alpha_out": 600 * rao, "alpha_held": 500 * rao, "alpha_burned": 100 * rao,
                     "site_root_prop": 0.2, "root_prop": 0.2, "miner_share": 0.41}
    for netuid, patch in ((1, 17_473), (64, 17_473), (65, 4_950), (66, 2_003), (67, 0), (0, 0)):
        site = fields.legacy_inputs(netuid, row, choices.Choices(alpha_out="site"), 400.0)
        assert (site["alpha_out"], site["alpha_burned"]) == ((600 + patch) * rao, (100 + patch) * rao)
        assert site["site_root_prop"] == site["root_prop"] == 400 / (400 + 1000 + 600 + patch)
    counters = choices.Choices(alpha_held="unburned", alpha_burned="counter", root_prop="stored", burn_pct="slot")
    assert fields.legacy_inputs(1, row, counters, 400.0) == {
        "alpha_out": 600 * rao, "alpha_held": 500 * rao, "alpha_burned": 100 * rao, "site_root_prop": 0.2,
        "root_prop": 0.5, "miner_share": fields.own_miner_share(row)}
    empty = {**row, "alpha_out": 0, "alpha_in": 0}
    assert fields.legacy_inputs(67, empty, choices.DEFAULT, 0.0)["root_prop"] is None
    assert fields.legacy_inputs(67, empty, choices.Choices(root_prop="stored"), 0.0)["root_prop"] == 0.5


def test_open_fields_are_null_and_the_site_fitted_ones_are_kept():
    """Every OPEN field (F and the gains) is None (an empty CSV cell); TH, TH0f and the trade model are kept
    (128 of 128, test_site.py)."""
    metrics = fields.site_metrics(**SITE_ROW)
    assert {key: metrics[key] for key in fields.OPEN} == dict.fromkeys(fields.OPEN)
    assert (metrics["TH"], metrics["TH0f"]) == (3000, 1000.0)
    assert {key: metrics[key] for key in fields.TRADE} == fields.trade_model(1000.0, 10.0, 0.5)
    assert fields.site_metrics(**SITE_ROW, unit=10**9)["TH0f"] == 1000.0 * 10**9


@pytest.mark.parametrize("th0f, stakef, underwater", [(0.04, 0, False), (0.15, 0.15 - 0.05, False),
                                                      (10.0, 10.0 - 0.05, True)])
def test_the_trade_model_at_an_even_pool(th0f, stakef, underwater):
    """At w2 = 1/2 the exponents are 2 and 1: Q = 1 / (1 - phi)^2, abought = alpha_in x X1 x (1 - 1 / X2). Below
    TH0f = 0.05 nothing is staked (stakef 0, an int as the site writes it) and phi = TH0f."""
    model = fields.trade_model(th0f, 10.0, 0.5)
    phi = th0f - stakef
    q = 1 / (1 - phi) ** 2
    x1 = 1 / (1 + stakef * q)
    x2 = 1 + x1 * (q - 1)
    assert {key: model[key] for key in fields.TRADE[:-1]} == pytest.approx(
        {"stakef": stakef, "phi": phi, "adebt": 10 * phi, "X1": x1, "X2": x2, "abought": 10 * x1 * (1 - 1 / x2)},
        rel=1e-12)
    assert model["underwater"] is underwater and type(model["stakef"]) is (int if not stakef else float)


@pytest.mark.parametrize("change, why", [({"tao_in": 0.0}, "tao_in = 0"),
                                         ({"weight": (2, 2)}, "balancer weight w2 not in (0, 1)"),
                                         ({"weight": (0, 2)}, "balancer weight w2 not in (0, 1)")])
def test_an_undefined_trade_model_is_zero_and_named(change, why):
    metrics = fields.site_metrics(**{**SITE_ROW, **change})
    assert {key: metrics["undefined"][key] for key in fields.TRADE} == dict.fromkeys(fields.TRADE, why)
    assert [metrics[key] for key in fields.TRADE] == [0.0] * 6 + [False]


def test_liq_price_switches_regime_after_the_refund_block():
    """staking/remove_stake.rs:733-744: registered at or before TaoInRefundDeploymentBlock -> T / Hd;
    after it -> T / (A + Hd), the site's skull rows."""
    before = fields.site_metrics(**{**SITE_ROW, "registered_at": 2})
    after = fields.site_metrics(**{**SITE_ROW, "registered_at": 3})
    assert (before["liq_price"], before["dissolve_regime_b"]) == (3 / 5, False)
    assert (after["liq_price"], after["dissolve_regime_b"]) == (3 / 15, True)


def test_inconsistent_holdings_are_undefined_never_a_negative_number():
    """T 120, A 60, Hd 60. P 121 (P > A + Hd) gave tao_locked -7200 and low_price 7200, P 120 (P = A + Hd) a silent
    0. Both are UNDEFINED: 0.0 (a legacy key is never null), named with their denominator, and so is the percent
    made from low_price; the ratios that do not divide by A + Hd - P stay."""
    row = {**SITE_ROW, "tao_in": 120.0, "alpha_in": 60.0, "alpha_out": 70.0, "alpha_held": 60.0, "alpha_burned": 10.0}
    why = "alpha_in + alpha_held - alpha_protocol <= 0"
    for protocol in (121.0, 120.0):
        metrics = fields.site_metrics(**{**row, "alpha_protocol": protocol})
        assert (metrics["tao_locked"], metrics["low_price"], metrics["low_ratio_pct"]) == (0.0, 0.0, 0.0)
        assert metrics["undefined"] == {"low_price": why, "tao_locked": why, "low_ratio_pct": why}
        assert (metrics["price"], metrics["eq_price"], metrics["liq_price"]) == (2.0, 2.0, 2.0)
    metrics = fields.site_metrics(**{**row, "alpha_protocol": 119.0})
    assert (metrics["tao_locked"], metrics["low_price"], metrics["undefined"]) == (7200.0, 7200.0, {})


def test_every_zero_denominator_is_undefined_and_named():
    """Each zero denominator of site_metrics gives 0.0 and its name in `undefined`; a ratio of an
    undefined value is undefined with it, under the first cause."""
    def undefined(**change):
        return fields.site_metrics(**{**SITE_ROW, **change})["undefined"]

    dump = "alpha_in + alpha_held - alpha_protocol <= 0"
    assert undefined() == {}
    assert undefined(alpha_in=0.0) == dict.fromkeys(("price", "low_ratio_pct", "liq_ratio_pct"), "alpha_in = 0")
    assert undefined(alpha_held=0.0) == dict.fromkeys(("liq_price", "alpha_ratio", "liq_ratio_pct"), "alpha_held = 0")
    assert undefined(alpha_in=0.0, alpha_held=0.0, registered_at=3) == {
        "low_price": dump, "tao_locked": dump, "price": "alpha_in = 0", "eq_price": "alpha_in + alpha_held = 0",
        "liq_price": "alpha_in + alpha_held = 0", "alpha_ratio": "alpha_held = 0", "low_ratio_pct": dump,
        "liq_ratio_pct": "alpha_in + alpha_held = 0"}
    assert undefined(alpha_out=0.0) == {"alpha_burned_pct": "alpha_out = 0"}
    assert undefined(tao_in=0.0) == {"low_ratio_pct": "price = 0", "liq_ratio_pct": "price = 0", "TH0f": "tao_in = 0",
                                     **dict.fromkeys(fields.TRADE, "tao_in = 0")}
    metrics = fields.site_metrics(**{**SITE_ROW, "alpha_in": 0.0, "alpha_held": 0.0, "registered_at": 3})
    assert all(metrics[key] == 0.0 for key in metrics["undefined"])


def test_a_negative_alpha_held_is_undefined_in_every_output_that_uses_it():
    """With ALPHA_HELD=unburned, alpha_held = SubnetAlphaOut - AlphaAssets.AlphaBurned, two counters v497 never
    compares, so it can be negative. Then alpha_held and every output that uses it are UNDEFINED, named
    "alpha_held < 0" (also where A + Hd - P <= 0), 0.0 here, in both liq_price regimes; the outputs without it
    (price, alpha_burned_pct, TH0f) stay."""
    held = dict.fromkeys(fields.USES_HELD, "alpha_held < 0")
    for registered_at in (1, 3):  # liq_price regime a (T / Hd), regime b (T / (A + Hd))
        metrics = fields.site_metrics(**{**SITE_ROW, "alpha_held": -1.0, "registered_at": registered_at})
        assert metrics["undefined"] == held
        assert [metrics[key] for key in fields.USES_HELD[1:]] == [0.0] * 8
        assert (metrics["price"], metrics["alpha_burned_pct"], metrics["TH0f"]) == (0.3, 100 / 6, 1000.0)
    assert fields.site_metrics(**{**SITE_ROW, "alpha_held": -20.0})["undefined"] == held  # dump -10 as well
    assert "alpha_held" not in fields.site_metrics(**{**SITE_ROW, "alpha_held": 0.0})["undefined"]


def test_the_independent_yield_check_stays_in_the_suite():
    """tests/test_yields.py keeps the test that reads yield-oracle.json and asserts S0, the daily rate and their count
    of 128 rows: removing or emptying it fails here."""
    source = (pathlib.Path(__file__).parent / "test_yields.py").read_text()
    tests = {node.name: ast.get_source_segment(source, node) for node in ast.parse(source).body
             if isinstance(node, ast.FunctionDef)}
    body = tests.get("test_s0_and_the_daily_rate_against_the_independent_implementation", "")
    assert 'ORACLE = GOLDEN / "yield-oracle.json"' in source
    assert "ORACLE.read_text()" in body and body.count("== 128") == 3
