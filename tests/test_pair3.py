"""Pair 3, a real gate-refresh block: H = 9,632,519, H+1 = 9,632,520 = 26,757 x 360.

H+1's block-start hook refreshes EmissionGateBar to the rank-th demand share before it gates
(subnet_emissions.rs:399,418-425). The writer at H computes that hook's terms from H's state, so the bar it
writes as next.EmissionGateBar must be the bar the chain stored at H+1. tests/fixtures/pair3-9632519/ holds
the run's answers at H; 9632520-emission-gate-bar.json holds only the stored entry at H+1.
"""

import json

from dtaostats import main
from dtaostats.decode import Reader, decode, storage_key
from dtaostats.rpc import Client
from .fakes import PAIR3, SELFCHECK_NETUID, FakeClock, FakeNode
from .test_reads import unrecorded_at_pair3

H, H1 = 9_632_519, 9_632_520


def test_the_refreshed_bar_the_writer_shows_at_h_is_the_bar_the_chain_stored_at_h_plus_1(tmp_path):
    stored = json.loads((PAIR3 / "9632520-emission-gate-bar.json").read_text())
    assert (stored["block"], stored["key"]) == (H1, storage_key("SubtensorModule", "EmissionGateBar"))
    assert H1 % 360 == 0
    bar_at_h1 = decode(stored["value"], Reader.u128)  # U64F64 bits (FixedU128)
    assert bar_at_h1 == 87_618_106_893_674_728

    node, clock = FakeNode(PAIR3), FakeClock()
    client = Client("http://node.invalid", post=node, clock=clock, sleep=clock.sleep)
    main.run(client, main.State(), str(tmp_path), SELFCHECK_NETUID, now=lambda: 1_796_200_000.0)
    doc = json.loads((tmp_path / "dtaostats.json").read_text())
    assert node.unknown_keys == unrecorded_at_pair3()  # TotalAlphaStaked and SubnetEpochConsensus: answered absent
    assert (doc["block"], doc["meta"]["selfcheck"]["ok"]) == (H, True)
    assert doc["emission_gate_bar_bits"] == str(87_712_833_055_429_284)  # the bar the chain stored at H
    assert doc["next"] == {"EmissionGateBar": str(bar_at_h1)}


def test_the_h_plus_1_entry_names_its_source():
    stored = json.loads((PAIR3 / "9632520-emission-gate-bar.json").read_text())
    assert sorted(stored) == ["block", "key", "source", "source_sha256", "value"]
    assert stored["source"] == "9632520.resp.json"
    assert stored["source_sha256"].startswith("c5449aa44358")  # the 704,586-byte recorded answer, not in the repo
    assert len(stored["value"]) == len("0x") + 2 * 16  # one u128
