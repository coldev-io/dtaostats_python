"""The four observed yields at golden block 2 (9,631,888): yield_per_day = 100 x 7200 x a / S0, where a is the validator
alpha that the block-start hook of 9,631,889 adds to PendingValidatorEmission and S0 the staked alpha base at H.

Three proofs: a equals the chain's own increment at the child block; S0 equals an independent implementation's; and
that implementation's daily rate is our formula fed with the root share stored at H, so the one-block timing of root's
share is the only difference between its rates and ours.
"""

import csv
import io
import json

import pytest

from dtaostats import fields, reads, writer
from dtaostats.chain.etao import canonical_weights
from dtaostats.chain.fixed import U64_MAX, udiv, umul
from dtaostats.chain.phases import PRE
from dtaostats.chain.sim import advance_block
from dtaostats.decode import Reader, decode, identity, storage_key
from dtaostats.rpc import Client
from .fakes import GOLDEN, PAIR3, SELFCHECK_NETUID, FakeClock, FakeNode
from .test_main import golden_run

ORACLE = GOLDEN / "yield-oracle.json"
CHILD = GOLDEN / "9631889-pending-validator.json"


def snapshot_of(folder=GOLDEN):
    node, clock = FakeNode(folder), FakeClock()
    client = Client("http://node.invalid", post=node, clock=clock, sleep=clock.sleep)
    return reads.snapshot(reads.fetch(client, node.head, (), SELFCHECK_NETUID))


@pytest.fixture(scope="module")
def golden():
    """(snapshot, emission terms, {netuid: S0}) of the 128 written rows at golden block 2."""
    snap = snapshot_of()
    _, terms = writer.emission_terms(snap)
    netuids = [netuid for netuid, *_ in writer.rows(snap, terms)]
    base = {n: fields.yield_base(fields.subnet_fields(snap.subnets[n]), 0) for n in netuids}
    return snap, terms, base


def stored_root_share_alpha(values):
    """The validator alpha of one block from H's stored values: the stored alpha-out emission (SubnetAlphaOutEmission)
    times the validator slot less root's share, root's share from the RootProp stored at H (its canonical cap as in
    chain.etao.accrue_split)."""
    weights = values["SubnetEmissionWeights"]
    slot = udiv((tuple(weights) + (0,) * 5)[3], U64_MAX, 32)
    root = min(slot, umul(values["RootProp"], udiv(canonical_weights()[3], U64_MAX, 32), 32))
    return values["SubnetAlphaOutEmission"] * (slot - root) >> 32


def test_validator_alpha_is_the_chains_own_increment_at_the_child_block(golden):
    """tests/fixtures/golden-9631888/9631889-pending-validator.json (4,191 B, sha12 47b0e6d90085) holds the raw
    PendingValidatorEmission value of netuids 0 to 131 at block 9,631,889, the child of golden block 2. It was
    extracted offline from the recorded answer at that block, 9631889.resp.json (704,502 B, sha256 in the
    file: dce5b8684edf...), by taking the state_queryStorageAt changes for the 132 keys
    storage_key("SubtensorModule", "PendingValidatorEmission", identity, netuid), unchanged. No subnet ran an epoch
    at the child block, so the child's value is the parent's plus the hook's increment, on every row."""
    snap, terms, _ = golden
    child = json.loads(CHILD.read_text())
    assert (child["block"], child["source"], child["source_sha256"][:12]) == (9_631_889, "9631889.resp.json",
                                                                             "dce5b8684edf")
    assert len(child["values"]) == 132
    for netuid in (0, 72):
        key = storage_key("SubtensorModule", "PendingValidatorEmission", identity, netuid.to_bytes(2, "little"))
        assert key.startswith("0x658faa385070e074c85bf6b568cf0555") and len(key) == 2 + 64 + 4
    increments = {n: decode(child["values"][str(n)], Reader.u64) - snap.subnets[n]["PendingValidatorEmission"]
                  for n in terms}
    assert len(terms) == 128
    assert sum(increments[n] == terms[n]["validator_alpha_rao"] for n in terms) == 128
    assert terms[72]["validator_alpha_rao"] == increments[72] > 0


def test_validator_alpha_is_the_full_steps_increment_on_every_funding_branch(golden):
    """chain.sim.advance_block, the whole one-block step, with no funding facts (every chain buy and injection
    branched): its pre-drain PendingValidatorEmission is resolved on all 128 rows and is H's value plus ours. The
    buy and injection outcomes move alpha between the pool, its reservoir and alpha_out, never the sum root's share
    is taken on."""
    snap, terms, _ = golden
    parent = {"number": snap.block, "hash": snap.block_hash, "globals": dict(snap.globals),
              "subnets": {str(n): dict(v) for n, v in {0: snap.root, **snap.subnets}.items()}}
    pre = advance_block(parent)[PRE]["subnets"]
    resolved = {n: pre[n]["PendingValidatorEmission"] for n in terms
                if not isinstance(pre[n]["PendingValidatorEmission"], dict)}
    assert len(resolved) == 128
    assert sum(int(resolved[n]) - snap.subnets[n]["PendingValidatorEmission"] == terms[n]["validator_alpha_rao"]
               for n in terms) == 128


def test_s0_and_the_daily_rate_against_the_independent_implementation(golden):
    """tests/fixtures/golden-9631888/yield-oracle.json: S0 and the daily rate of an independent implementation (numbers
    only; its provenance line names its README's sha12). S0 is equal on 128 of 128 rows. Its daily rate is
    100 x 7200 x a' / S0 with a' = stored_root_share_alpha (root's share from the RootProp stored at H, written by
    H's own hook) on 128 of 128 rows, bit for bit; our a takes root's share as H+1's hook recomputes it, one block of
    alpha later (the child block's own increment, above). That timing is the only difference: a' is 89 to 592 rao
    lower on every row."""
    snap, terms, base = golden
    oracle = json.loads(ORACLE.read_text())
    assert "44d0cbb89846" in oracle["provenance"] and oracle["block"] == snap.block
    rows = {int(n): row for n, row in oracle["rows"].items()}
    assert set(rows) == set(base) and len(rows) == 128
    assert sum(int(rows[n]["s0_rao"]) == base[n] for n in base) == 128
    lagged = {n: stored_root_share_alpha(snap.subnets[n]) for n in base}
    day = {n: fields.observed_yields(lagged[n], base[n])[0]["yield_per_day"] for n in base}
    assert sum(day[n] == rows[n]["yield_per_day"] for n in base) == 128
    gaps = sorted(terms[n]["validator_alpha_rao"] - lagged[n] for n in base)
    assert (gaps[0], gaps[-1]) == (89, 592)


def test_the_gamma_arrears_enter_s0_at_pair_3():
    """Pair 3 (block 9,632,519): subnet 93 owes 539,999,846 alpha rao of unconverted gamma to subnet 28, read by the
    walk and its value; S0 of SN93 takes it off: 2,724,818,126,633,535 rao, the independent implementation's figure at
    that block. SN28, the target, owes nothing."""
    snap = snapshot_of(PAIR3)
    assert snap.unconverted_gamma == {(93, 28): 539_999_846}
    found = {netuid: site for netuid, *_, site, _ in writer.rows(snap)}
    row93 = fields.subnet_fields(snap.subnets[93])
    assert fields.yield_base(row93, 539_999_846) == 2_724_818_126_633_535
    a93 = writer.emission_terms(snap)[1][93]["validator_alpha_rao"]
    assert found[93]["yield_per_day"] == 100 * 7200 * a93 / 2_724_818_126_633_535
    a28 = writer.emission_terms(snap)[1][28]["validator_alpha_rao"]
    assert found[28]["yield_per_day"] == 100 * 7200 * a28 / fields.yield_base(fields.subnet_fields(snap.subnets[28]), 0)


def test_the_written_yields_at_golden_block_2(tmp_path, golden):
    """Both golden files: observed.yield_per_day / _week / _4week / _year are 1, 7, 28 and 365.25 days of a over S0,
    each one exact ratio, and the CSV columns observed.yield_per_day .. carry them in full. Today's columns
    yield_per_day% .. yield_per_year% carry, with 4 decimals, the yields YIELD_BASE picks: by default the site's
    (fields.site_yields; tests/test_site.py), with YIELD_BASE=stake these observed ones (tests/test_choices.py)."""
    snap, terms, base = golden
    legacy = {n: site["legacy_yields"] for n, *_, site, _ in writer.rows(snap, terms)}
    files, _ = golden_run(tmp_path)
    doc = json.loads(files["dtaostats.json"])
    table = {int(row["sn"]): row for row in csv.DictReader(io.StringIO(files["dtaostats.csv"].decode()))}
    for n, s0 in base.items():
        a = terms[n]["validator_alpha_rao"]
        observed = doc[f"sn{n}"]["observed"]
        assert [observed[key] for key, *_ in fields.YIELDS] == [
            720_000 * a / s0, 720_000 * 7 * a / s0, 720_000 * 28 * a / s0, 720_000 * 1461 * a / (4 * s0)]
        assert [table[n][f"{key}%"] for key, *_ in fields.YIELDS] == [f"{legacy[n][key]:.4f}"
                                                                       for key, *_ in fields.YIELDS]
        assert [float(table[n][f"observed.{key}"]) for key, *_ in fields.YIELDS] == [observed[key] for key, *_ in
                                                                                      fields.YIELDS]
    assert doc["sn72"]["observed"]["yield_per_day"] == 720_000 * terms[72]["validator_alpha_rao"] / base[72]
    assert len(table) == 128


@pytest.mark.parametrize("base", [0, -1])
def test_a_base_at_or_below_zero_leaves_every_yield_undefined(base):
    yields, undefined = fields.observed_yields(10**9, base)
    assert yields == dict.fromkeys(key for key, *_ in fields.YIELDS)
    assert undefined == dict.fromkeys((key for key, *_ in fields.YIELDS), "yield base S0 <= 0")
