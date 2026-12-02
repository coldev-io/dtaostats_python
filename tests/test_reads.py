import json

import pytest

from dtaostats import reads
from dtaostats.decode import ScaleError, decode, identity, storage_key
from dtaostats.rpc import Client, RpcError
from .fakes import BLOCK, GOLDEN, PAIR3, SELFCHECK_NETUID, FakeClock, FakeNode

U64_MAX = (1 << 64) - 1
NETUIDS = tuple(range(1, 132))  # NetworksAdded at 9631888: 0 .. 131
POST2 = ["chain_getHeader", "state_getRuntimeVersion", "state_call", "state_getKeysPaged", "state_getKeysPaged",
         "state_call", "state_call"]


def item(field):
    return next(i for i in reads.GLOBALS + reads.SUBNET_ITEMS if i.field == field)


def fetch(client, node, known=(), netuid=SELFCHECK_NETUID):
    return reads.fetch(client, node.head, known, netuid)


def test_the_read_plan_is_the_pair_plan():
    """16 globals + 45 NetUid maps (pair-plan 96eb1c753cd1; TaoUsdPriceOracle, an AccountId, left out)."""
    assert len(reads.GLOBALS) == 16
    assert len(reads.SUBNET_ITEMS) == 45
    fields = [i.field for i in reads.GLOBALS + reads.SUBNET_ITEMS]
    assert len(fields) == len(set(fields))
    assert {i.hasher for i in reads.SUBNET_ITEMS} == {identity, reads.twox64concat}


def test_identity_keys_match_the_node(node):
    [request] = [call for call in node.calls if call[:2] == ("state_getKeysPaged", f'"{reads.NETWORKS_ADDED_PREFIX}"')]
    for key in node.calls[request]:
        netuid = bytes.fromhex(key[-4:])
        assert storage_key("SubtensorModule", "NetworksAdded", identity, netuid) == key


def test_every_recorded_value_decodes(node):
    present = 0
    for i in reads.GLOBALS:
        if node.storage[i.key()] is not None:
            decode(node.storage[i.key()], i.read)
            present += 1
    for i in reads.SUBNET_ITEMS:
        for netuid in (0, *NETUIDS):
            if node.storage[i.key(netuid)] is not None:
                decode(node.storage[i.key(netuid)], i.read)
                present += 1
    assert present > len(NETUIDS) * 20


def test_a_first_run_reads_everything_at_one_hash_in_two_posts(node, client):
    answers = fetch(client, node)
    assert answers.netuids == NETUIDS
    assert answers.selfcheck_netuid == SELFCHECK_NETUID
    first, second = node.batches
    assert [r["method"] for r in first] == POST2 + ["state_queryStorageAt"]
    assert [r["params"][0] for r in first if r["method"] == "state_call"] == [
        reads.ALPHA_PRICES, reads.BLOCK_EMISSION, reads.SUBNET_TO_PRUNE]
    assert [r["params"][:2] for r in second[:3]] == [
        [reads.EMISSION_WEIGHTS, "0x4800"],
        [reads.SIM_TAO_FOR_ALPHA, "0x480000ca9a3b00000000"],
        [reads.SIM_ALPHA_FOR_TAO, "0x480000ca9a3b00000000"],
    ]
    queries = [r for r in first + second if r["method"] == "state_queryStorageAt"]
    assert all(len(r["params"][0]) <= reads.QUERY_CHUNK for r in queries)
    keys = [key for r in queries for key in r["params"][0]]
    assert len(keys) == len(set(keys)) == 16 + 45 * 132 == 5956
    assert all(r["params"][-1] == node.head for r in first + second)
    assert node.unknown_keys == set()


def test_known_netuids_go_into_post_2_and_give_the_same_snapshot(node, client):
    first = reads.snapshot(fetch(client, node))
    node.batches.clear()
    again = reads.snapshot(fetch(client, node, NETUIDS))
    assert [len(batch) for batch in node.batches] == [7 + 3, 3]  # 5956 keys = 3 chunks
    assert {r["method"] for r in node.batches[1]} == {"state_call"}
    assert again == first


def test_a_new_netuid_reads_only_its_own_keys_in_post_3(node, client):
    fetch(client, node, NETUIDS[:-1])
    [query] = node.batches[1][3:]
    assert query["params"][0] == [i.key(NETUIDS[-1]) for i in reads.SUBNET_ITEMS]


def test_a_netuid_gone_from_networks_added_is_dropped(node, client):
    snap = reads.snapshot(fetch(client, node, NETUIDS + (999,)))
    assert 999 not in snap.subnets
    assert set(snap.subnets) == set(NETUIDS)
    assert node.unknown_keys == {i.key(999) for i in reads.SUBNET_ITEMS}


@pytest.mark.parametrize("block, netuid", [(0, 1), (9, 1), (10, 2), (1300, 131), (1310, 1), (BLOCK, 77)])
def test_the_self_check_netuid_rotates_every_ten_blocks(block, netuid):
    assert reads.selfcheck_netuid(block, NETUIDS) == netuid
    assert reads.selfcheck_netuid(block, ()) is None


def test_without_an_override_the_rotation_picks_the_netuid(node, client):
    with pytest.raises(RpcError, match="no recorded answer"):  # the fixture holds the calls for 72 only
        fetch(client, node, netuid=None)
    assert node.batches[1][0]["params"][:2] == [reads.EMISSION_WEIGHTS, "0x4d00"]  # 77 at 9631888


def test_the_snapshot_of_the_recorded_block(node, client):
    snap = reads.snapshot(fetch(client, node))
    assert (snap.block, snap.block_hash, snap.spec_version) == (BLOCK, node.head, 497)
    assert snap.root["SubnetTAO"] > 0
    assert snap.globals["Timestamp.Now"] > 1_796_000_000_000
    assert snap.globals["TotalIssuance"] > 0 and snap.globals["Balances.TotalIssuance"] > 0
    assert set(snap.subnets) == set(NETUIDS)
    assert set(snap.alpha_prices) == {0, *NETUIDS}
    assert snap.block_emission == 500_000_000
    assert snap.subnet_to_prune == 40
    check = snap.selfcheck
    assert check["netuid"] == SELFCHECK_NETUID
    assert check["emission_weights"]["netuid"] == SELFCHECK_NETUID
    assert check["emission_weights"]["weights"] == snap.subnets[SELFCHECK_NETUID]["SubnetEmissionWeights"]
    assert check["sim_tao_for_alpha"]["tao_amount"] == check["sim_alpha_for_tao"]["alpha_amount"]


def test_absent_keys_take_the_v497_defaults(node, client):
    absent = {
        "FirstEmissionBlockNumber": None,
        "NetworkRegistrationAllowed": True,
        "SubnetEmissionEnabled": True,
        "Tempo": 360,
        "SubnetEmissionWeights": item("SubnetEmissionWeights").default,
        "Swap.SwapBalancer": 500_000_000_000_000_000,
        "Swap.FeeRate": 33,
        "AlphaAssets.AlphaBurned": 0,
        "SubnetFastMovingPrice": None,
        "EMAPriceHalvingBlocks": 201_600,
    }
    for field in absent:
        node.storage[item(field).key(1)] = None
    for field in ("EmissionBarQuantile", "SubnetMovingAlpha", "MaxEpochsPerBlock", "TaoUsdPrice"):
        node.storage[item(field).key()] = None
    snap = reads.snapshot(fetch(client, node))
    assert {field: snap.subnets[1][field] for field in absent} == absent
    assert snap.globals["EmissionBarQuantile"] == 11_252_513_884_962_826_240 == int(0.61 * 2**64)
    assert (snap.globals["SubnetMovingAlpha"], snap.globals["MaxEpochsPerBlock"]) == (12_885, 2)
    assert snap.globals["TaoUsdPrice"] is None
    weights = item("SubnetEmissionWeights").default
    assert sum(weights) == U64_MAX
    assert weights[2] == 11_796 * U64_MAX // 65_535


@pytest.mark.parametrize("change", ["00", "0"])
def test_a_layout_change_fails_and_names_the_item(node, client, change):
    node.storage[item("SubnetTAO").key(1)] += change
    with pytest.raises(ScaleError, match=r"SubtensorModule\.SubnetTAO\[1\]"):
        reads.snapshot(fetch(client, node))


@pytest.mark.parametrize("name", [reads.ALPHA_PRICES, reads.BLOCK_EMISSION, reads.SUBNET_TO_PRUNE,
                                  reads.EMISSION_WEIGHTS, reads.SIM_TAO_FOR_ALPHA, reads.SIM_ALPHA_FOR_TAO])
@pytest.mark.parametrize("change", ["truncated", "padded"])
def test_a_runtime_answer_must_use_exactly_its_bytes(node, client, name, change):
    [call] = [call for call in node.calls if call[:2] == ("state_call", f'"{name}"')]
    raw = node.calls[call]
    node.calls[call] = raw[:-2] if change == "truncated" else raw + "00"
    with pytest.raises(ScaleError, match=name):
        reads.snapshot(fetch(client, node))


@pytest.mark.parametrize("fault, message", [("other block", "another block"), ("missing key", "left out")])
def test_storage_answers_must_cover_every_key_at_the_block(node, client, monkeypatch, fault, message):
    answer = node.answer

    def faulty(method, params):
        result = answer(method, params)
        if method == "state_queryStorageAt":
            if fault == "other block":
                result["result"][0]["block"] = "0x00"
            else:
                result["result"][0]["changes"].pop()
        return result

    monkeypatch.setattr(node, "answer", faulty)
    with pytest.raises(ValueError, match=message):
        fetch(client, node)


GAMMA_WALK = ("state_getKeysPaged", f'"{reads.UNCONVERTED_GAMMA_PREFIX}"', "1000", "null")
PAIR3_GAMMA_KEY = reads.UNCONVERTED_GAMMA_PREFIX + "5d00" + "1c00"  # source 93, target 28


def pair3_client():
    node, clock = FakeNode(PAIR3), FakeClock()
    return node, Client("http://node.invalid", post=node, clock=clock, sleep=clock.sleep)


def test_the_gamma_prefix_is_the_one_the_recorded_walks_used(node):
    """storage_key gives the prefix of both recorded walks (golden block 2 and pair 3), as the recorded
    request has it; at golden block 2 the walk found no key, at pair 3 one: source 93, target 28."""
    for folder, name in ((GOLDEN, "unconverted-gamma"), (PAIR3, "unconverted-gamma-keys")):
        [request] = json.loads((folder / f"{name}.req.json").read_text())
        assert request["params"][0] == reads.UNCONVERTED_GAMMA_PREFIX
    assert node.calls[GAMMA_WALK] == []
    assert FakeNode(PAIR3).calls[GAMMA_WALK] == [PAIR3_GAMMA_KEY]


def test_no_gamma_keys_means_no_arrears_and_no_extra_keys(node, client):
    answers = fetch(client, node)
    assert answers.gamma_keys == {}
    assert reads.snapshot(answers).unconverted_gamma == {}
    assert sum(len(r["params"][0]) for batch in node.batches for r in batch if r["method"] == "state_queryStorageAt") \
        == 16 + 45 * 132


def test_the_gamma_values_join_post_3s_keys_with_no_new_request():
    """Pair 3: the walk in POST 2 finds one key; its value is read with the new netuids' keys in POST 3, in the
    same 3 chunks (5,895 + 1 keys), so a first run stays 1 + 8 + 6 requests."""
    node, client = pair3_client()
    answers = reads.fetch(client, node.head, (), SELFCHECK_NETUID)
    snap = reads.snapshot(answers)
    assert answers.gamma_keys == {(93, 28): PAIR3_GAMMA_KEY}
    assert snap.unconverted_gamma == {(93, 28): 539_999_846}
    first, second = node.batches
    assert [r["params"][0] for r in first if r["method"] == "state_getKeysPaged"] == [
        reads.NETWORKS_ADDED_PREFIX, reads.UNCONVERTED_GAMMA_PREFIX]
    queries = [r["params"][0] for r in second if r["method"] == "state_queryStorageAt"]
    assert len(queries) == 3 and queries[-1][-1] == PAIR3_GAMMA_KEY
    assert [len(batch) for batch in node.batches] == [8, 6]
    assert node.unknown_keys == set()


def test_with_known_netuids_the_gamma_values_are_post_3s_only_query():
    node, client = pair3_client()
    reads.fetch(client, node.head, NETUIDS, SELFCHECK_NETUID)
    assert [len(batch) for batch in node.batches] == [7 + 3, 3 + 1]
    assert node.batches[1][3]["params"][0] == [PAIR3_GAMMA_KEY]


@pytest.mark.parametrize("count, fails", [(999, False), (1000, True)])
def test_a_full_page_of_gamma_keys_is_an_error_not_a_silent_cut(node, client, count, fails):
    keys = [reads.UNCONVERTED_GAMMA_PREFIX + f"{n % 65536:04x}"[2:] + f"{n % 65536:04x}"[:2] + "0100"
            for n in range(count)]
    node.calls[GAMMA_WALK] = keys
    if fails:
        with pytest.raises(ValueError, match="UnconvertedGammaEmission has 1000 keys, more than one page may hold"):
            fetch(client, node)
    else:
        assert len(fetch(client, node).gamma_keys) == 999


@pytest.mark.parametrize("key", [reads.NETWORKS_ADDED_PREFIX + "0100" + "0200", reads.UNCONVERTED_GAMMA_PREFIX + "0100",
                                 reads.UNCONVERTED_GAMMA_PREFIX + "01000200ff"])
def test_a_gamma_key_of_another_item_or_length_fails(node, client, key):
    node.calls[GAMMA_WALK] = [key]
    with pytest.raises(ValueError, match="not an UnconvertedGammaEmission key"):
        fetch(client, node)


def test_a_gamma_value_must_use_exactly_its_bytes():
    node, client = pair3_client()
    node.storage[PAIR3_GAMMA_KEY] += "00"
    with pytest.raises(ScaleError, match=r"SubtensorModule\.UnconvertedGammaEmission\[93, 28\]"):
        reads.snapshot(reads.fetch(client, node.head, (), SELFCHECK_NETUID))
