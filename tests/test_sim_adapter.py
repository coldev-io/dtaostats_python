"""The forecast's input (forecast.adapter) on golden block 2: every key the forecast reads equals the recorded,
decoded block and the recorded UnconvertedGammaEmission read; the forecast on it equals the forecast on that block,
byte for byte; the horizon hook changes no byte of the result; root is counted once, in the forecast's input and in
the files' totals; one forecast block gives the chain's own next block. Then the forecast's own checks of its optional
inputs, which the port keeps as delivered."""

import dataclasses
import json
import types
from unittest.mock import patch

import pytest

from dtaostats import reads, writer
from dtaostats.chain import forecast as model
from dtaostats.chain.capture import _archive_arrears
from dtaostats.chain.forecast import SCENARIOS, forecast
from dtaostats.forecast import adapter, publish
from dtaostats.rpc import Client
from tools.time_forecast import golden2
from .fakes import BLOCK, FIXTURES, GOLDEN, GOLDEN_SPACING, SELFCHECK_NETUID, FakeClock, FakeNode
from .test_closure import load_pair

DECODED = FIXTURES / "p2-golden2-pair-9631888-decoded.json"
UGE = FIXTURES / "p2-golden2-uge-9631888-summary.json"  # the recorded prefix walk: no key at golden block 2
NEXT_PENDING = GOLDEN / "9631889-pending-validator.json"  # PendingValidatorEmission at the next block, as stored
TINY = (2, 4)  # horizons small enough for the suite: 4 blocks
# the name the adapter gives a subnet beyond the recorded block's: an item the run reads that the recording lacks
ADDED = {"SubtensorModule.SubnetEpochConsensus"}
# SubnetEpochConsensus stored Null at golden block 2, as an independent decoder read it
# (tests/fixtures/golden-9631888/subnet-epoch-consensus.README.md); every other subnet is Yuma
NULL_CONSENSUS = {24, 37, 42, 57, 58, 116, 120}
# the recorded UnconvertedGammaEmission read's keys that say where it came from; the rest is what the forecast checks
PROVENANCE = {"cite", "item", "note", "prefix_equals_pair3"}


@pytest.fixture(scope="module")
def golden():
    """(the run's snapshot of golden block 2, read from the recorded node; the recorded, decoded parent block)."""
    node, clock = FakeNode(), FakeClock()
    client = Client("http://node.invalid", spacing=GOLDEN_SPACING, post=node, clock=clock, sleep=clock.sleep)
    snap = reads.snapshot(reads.fetch(client, node.head, (), SELFCHECK_NETUID))
    return snap, json.loads(DECODED.read_text())["blocks"][str(BLOCK)]


def with_consensus(decoded):
    """The recorded block with each subnet's SubnetEpochConsensus as the independent decoder read it."""
    return {**decoded, "subnets": {
        netuid: {**row, "SubtensorModule.SubnetEpochConsensus": "Null" if int(netuid) in NULL_CONSENSUS else "Yuma"}
        for netuid, row in decoded["subnets"].items()}}


def recorded_input(decoded):
    """The recorded block as the forecast's input: each subnet's SubnetEpochConsensus as the independent decoder read
    it, and the recorded UnconvertedGammaEmission read."""
    return {**with_consensus(decoded), "uge": json.loads(UGE.read_text())}


def test_every_key_the_forecast_reads_equals_the_recorded_block(golden):
    """The forecast reads number, hash, globals, subnets and uge (chain/forecast.py, sim.py, capture.py)."""
    snap, decoded = golden
    parent = adapter.parent(snap)
    assert set(parent) == {"number", "hash", "globals", "subnets", "uge"}
    assert (parent["number"], parent["hash"], parent["globals"]) == (decoded["number"], decoded["hash"],
                                                                     decoded["globals"])
    assert list(parent["subnets"]) == list(decoded["subnets"])  # the same order: the forecast reads them in turn
    for netuid, row in decoded["subnets"].items():
        ours = parent["subnets"][netuid]
        assert {name: ours[name] for name in row} == row, netuid
        assert set(ours) - set(row) == ADDED, netuid
    uge = json.loads(UGE.read_text())
    assert set(uge) - set(parent["uge"]) == PROVENANCE
    assert parent["uge"] == {key: uge[key] for key in parent["uge"]}
    assert parent["uge"]["entries"] == [] and _archive_arrears(parent, parent["uge"]) == {}


def a_snapshot(subnets, gamma, block=7, block_hash="0x07"):
    """The parts of a snapshot adapter.uge reads."""
    return types.SimpleNamespace(block=block, block_hash=block_hash, subnets=dict.fromkeys(subnets),
                                 unconverted_gamma=gamma)


def test_the_input_carries_the_unconverted_gamma_map_in_key_order_with_its_totals():
    gamma = {(3, 1): 5, (1, 2): 7, (1, 1): 2}
    uge = adapter.uge(a_snapshot((1, 2, 3), gamma))
    assert uge == {"hash": "0x07", "block": 7, "error": None, "fake": False,
                   "entries": [[1, 1, 2], [1, 2, 7], [3, 1, 5]], "count": 3, "alpha_rao_total": 14,
                   "alpha_rao_by_source": {"1": 9, "3": 5}}
    assert _archive_arrears({"hash": "0x07", "number": 7, "subnets": {"1": {}, "2": {}, "3": {}}}, uge) == gamma


def test_a_gamma_arrear_of_a_netuid_that_is_not_a_subnet_leaves_the_map_out(golden):
    """The forecast holds arrears only on its subnets: it then runs without the map and labels the arrears
    uncaptured."""
    snap = golden[0]
    assert "uge" not in adapter.parent(dataclasses.replace(snap, unconverted_gamma={(1, 2): 5, (999, 1): 1}))
    assert adapter.parent(dataclasses.replace(snap, unconverted_gamma={(1, 2): 5}))["uge"]["entries"] == [[1, 2, 5]]


def test_the_input_carries_each_subnets_epoch_consensus(golden):
    """Null on exactly the 7 subnets the independent decoder found stored Null; Yuma (stored or the default)
    elsewhere, root included."""
    subnets = adapter.parent(golden[0])["subnets"]
    consensus = {int(n): row["SubtensorModule.SubnetEpochConsensus"] for n, row in subnets.items()}
    assert {n for n, mode in consensus.items() if mode == "Null"} == NULL_CONSENSUS
    assert {mode for n, mode in consensus.items() if n not in NULL_CONSENSUS} == {"Yuma"} and len(consensus) == 132


def test_root_is_in_the_input_once_as_subnet_0(golden):
    snap, decoded = golden
    parent = adapter.parent(snap)
    root = decoded["subnets"]["0"]
    assert list(parent["subnets"]).count("0") == 1 and {name: parent["subnets"]["0"][name] for name in root} == root
    # a snapshot whose subnets hold netuid 0 too gives the same input: root comes from snapshot.root
    doubled = dataclasses.replace(snap, subnets={**snap.subnets, 0: {**snap.root, "SubnetTAO": 1}})
    assert adapter.parent(doubled) == parent


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_the_forecast_on_the_adapter_is_the_forecast_on_the_recorded_block_and_the_hook_changes_no_byte(golden,
                                                                                                       scenario):
    snap, decoded = golden
    reached = []
    ours = forecast(adapter.parent(snap), scenario, TINY, checkpoint=lambda *args: reached.append(args))
    recorded = forecast(recorded_input(decoded), scenario, TINY)
    assert json.dumps(ours) == json.dumps(recorded)
    # the hook: one call per horizon, in order, with that horizon's cells of every row and root's mean sale
    assert [horizon for horizon, *_ in reached] == list(TINY)
    for horizon, cells, root_sell in reached:
        assert cells == {n: row["sim"][scenario][str(horizon)] for n, row in recorded["rows"].items()}
        totals = recorded.get("checkpoint_totals", {}).get(str(horizon), {})
        assert root_sell == totals.get("root_sell_tao_per_block")
    assert (scenario == "root") == all(root_sell is not None for *_, root_sell in reached)


def root_selling(snap, root_amount):
    return dataclasses.replace(snap, root={**snap.root, "SubnetRootSellTao": root_amount})


def test_the_observed_root_sale_counts_root_once_whatever_the_snapshot(golden):
    """totals.root_sell_tao_observed_rao sums one netuid-keyed map: a snapshot whose subnets hold netuid 0 too (as
    the decoded block does) gives the same totals as one that does not."""
    snap = root_selling(golden[0], 7_000_000_000)
    found = writer.rows(snap)
    plain = writer.totals(snap, found)
    doubled = writer.totals(dataclasses.replace(snap, subnets={**snap.subnets, 0: snap.root}), found)
    assert doubled == plain
    subnets = sum(row["SubnetRootSellTao"] for row in snap.subnets.values())
    assert int(plain["root_sell_tao_observed_rao"]) == subnets + 7_000_000_000


def test_the_files_root_sale_is_the_forecasts_own_one_day_total(golden):
    """Long (7,200 blocks of the root scenario, about 3 minutes on one core): run with --slow. The adapter's input,
    the runner's record of the result and the writer give totals.root_sell_tao_per_block = the forecast's own
    totals.root_sell_tao_per_block."""
    snap = golden[0]
    result = forecast(adapter.parent(snap), "root", (7200,))
    run = publish.Run(block=snap.block, horizons=(7200,), registered=adapter.registered(snap))
    publish.record_result(run, "root", publish.kept(result, "root", (7200,)))
    run.cells["root_miner"] = run.cells["root"]  # its cells are not read by the total
    run.finished = True  # a file shows only a finished run (publish.view)
    found = writer.rows(snap)
    total = writer.totals(snap, found, publish.view(run, snap.block, (7200,)))["root_sell_tao_per_block"]
    assert total == result["totals"]["root_sell_tao_per_block"] is not None


def test_one_forecast_block_gives_the_chains_next_block(golden):
    """The forecast's first block from golden block 2 against the chain's own block 9,631,889: every subnet's
    PendingValidatorEmission as stored (no epoch ran at that block), in each scenario. The forecast's observed rate
    (its yield_per_day, which gives the 4-week yield its net and estimated yields use) takes root's share from the
    RootProp stored at the base block, where the chain's next block takes it after that block's pool step: the observed
    per-block validator alpha is 89 to 592 rao below the chain's on each of the 128 rows."""
    snap = golden[0]
    stored = json.loads(NEXT_PENDING.read_text())["values"]
    chain = {int(n): int.from_bytes(bytes.fromhex(value[2:]), "little") for n, value in stored.items()}
    real, first = model.advance_block, []

    def recording(state, **kwargs):
        step = real(state, **kwargs)
        first.append({n: row["PendingValidatorEmission"] for n, row in step["next_state"]["subnets"].items()})
        return step

    for scenario in SCENARIOS:
        first.clear()
        with patch.object(model, "advance_block", recording):
            result = forecast(adapter.parent(snap), scenario, (1,))
        assert len(first) == 1 and first[0] == chain and len(chain) == 132, scenario
    below = []
    for n, label in result["labels"].items():
        observed = round(result["rows"][n]["observed"]["yield_per_day"] * int(label["s0_rao"]) / (100 * 7200))
        below.append(chain[n] - snap.subnets[n]["PendingValidatorEmission"] - observed)
    assert len(below) == 128 and (min(below), max(below)) == (89, 592)


# The forecast's own checks of its optional inputs (chain/capture.py, chain/forecast.py). The run gives the forecast
# neither the add-on nor the escrow (the adapter leaves them out), but the port keeps their code paths as delivered.

def an_archive(parent, entries):
    """parent's UnconvertedGammaEmission read in the adapter's form, from [source, target, alpha rao] entries."""
    return adapter.uge(a_snapshot([int(n) for n in parent["subnets"]], {(s, t): v for s, t, v in entries},
                                  parent["number"], parent["hash"]))


def test_a_duplicated_gamma_entry_is_refused():
    parent, _, addon, _ = load_pair("pair3")
    archive = an_archive(parent, addon["unconverted_gamma_emission"]["entries"])
    source, target, amount = archive["entries"][0]
    doubled = {**archive, "entries": [*archive["entries"], [source, target, amount]], "count": archive["count"] + 1,
               "alpha_rao_total": archive["alpha_rao_total"] + amount,
               "alpha_rao_by_source": {**archive["alpha_rao_by_source"],
                                       str(source): archive["alpha_rao_by_source"][str(source)] + amount}}
    with pytest.raises(ValueError, match="^invalid UGE entry$"):
        forecast({**parent, "uge": doubled}, "none", (1,))


def test_an_escrow_read_that_is_fake_or_has_no_add_on_is_refused():
    snap = golden2()
    for bad in ({**snap, "escrow": {**snap["escrow"], "fake": True}}, {**snap, "addon": None}):
        with pytest.raises(ValueError, match="^escrow requires a matching parent and add-on$"):
            forecast(bad, "none", (1,))


def test_a_gamma_archive_that_disagrees_with_the_add_on_is_refused():
    parent, _, addon, _ = load_pair("pair3")
    entries = addon["unconverted_gamma_emission"]["entries"]
    (source, target, amount), *rest = entries
    with pytest.raises(ValueError, match="^UGE archive and add-on disagree$"):
        forecast({**parent, "addon": addon, "uge": an_archive(parent, [[source, target, amount + 1], *rest])},
                 "none", (1,))
    result = forecast({**parent, "addon": addon, "uge": an_archive(parent, entries)}, "none", (1,))
    assert {label["evidence"] for label in result["labels"].values()} == {"gamma arrear captured"}
