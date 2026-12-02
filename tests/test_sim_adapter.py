"""The forecast's input (forecast.adapter) on golden block 2: every key the forecast reads equals the recorded,
decoded block; the forecast on it equals the forecast on that block, byte for byte; the horizon hook changes no byte
of the result; root is counted once, in the forecast's input and in the files' totals."""

import dataclasses
import json

import pytest

from dtaostats import reads, writer
from dtaostats.chain.forecast import SCENARIOS, forecast
from dtaostats.forecast import adapter, publish
from dtaostats.rpc import Client
from .fakes import BLOCK, FIXTURES, GOLDEN_SPACING, SELFCHECK_NETUID, FakeClock, FakeNode

DECODED = FIXTURES / "p2-golden2-pair-9631888-decoded.json"
TINY = (2, 4)  # horizons small enough for the suite: 4 blocks
ADDED = set()  # names the adapter gives a subnet beyond the recorded block's


@pytest.fixture(scope="module")
def golden():
    """(P2's snapshot of golden block 2, read from the recorded node; the recorded, decoded parent block)."""
    node, clock = FakeNode(), FakeClock()
    client = Client("http://node.invalid", spacing=GOLDEN_SPACING, post=node, clock=clock, sleep=clock.sleep)
    snap = reads.snapshot(reads.fetch(client, node.head, (), SELFCHECK_NETUID))
    return snap, json.loads(DECODED.read_text())["blocks"][str(BLOCK)]


def test_every_key_the_forecast_reads_equals_the_recorded_block(golden):
    """The forecast reads number, hash, globals and subnets (chain/forecast.py, sim.py, capture.py)."""
    snap, decoded = golden
    parent = adapter.parent(snap)
    assert set(parent) == {"number", "hash", "globals", "subnets"}
    assert (parent["number"], parent["hash"], parent["globals"]) == (decoded["number"], decoded["hash"],
                                                                     decoded["globals"])
    assert list(parent["subnets"]) == list(decoded["subnets"])  # the same order: the forecast reads them in turn
    for netuid, row in decoded["subnets"].items():
        ours = parent["subnets"][netuid]
        assert {name: ours[name] for name in row} == row, netuid
        assert set(ours) - set(row) == ADDED, netuid


def test_root_is_in_the_input_once_as_subnet_0(golden):
    snap, decoded = golden
    parent = adapter.parent(snap)
    assert list(parent["subnets"]).count("0") == 1 and parent["subnets"]["0"] == decoded["subnets"]["0"]
    # a snapshot whose subnets hold netuid 0 too gives the same input: root comes from snapshot.root
    doubled = dataclasses.replace(snap, subnets={**snap.subnets, 0: {**snap.root, "SubnetTAO": 1}})
    assert adapter.parent(doubled) == parent


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_the_forecast_on_the_adapter_is_the_forecast_on_the_recorded_block_and_the_hook_changes_no_byte(golden,
                                                                                                       scenario):
    snap, decoded = golden
    reached = []
    ours = forecast(adapter.parent(snap), scenario, TINY, checkpoint=lambda *args: reached.append(args))
    recorded = forecast(decoded, scenario, TINY)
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
    for scenario in ("none", "root_miner"):  # their cells are not read by the total
        run.cells[scenario] = run.cells["root"]
    found = writer.rows(snap)
    total = writer.totals(snap, found, publish.view(run, None, snap.block, (7200,)))["root_sell_tao_per_block"]
    assert total == result["totals"]["root_sell_tao_per_block"] is not None
