"""Function 1 (fields.snapshot_fields) against the chain's own report at the same hash, and its own rules."""

from dtaostats import fields, reads
from dtaostats.decode import decode
from .fakes import SELFCHECK_NETUID, _recorded

# v497 DynamicInfo (pallets/subtensor/src/rpc_info/dynamic_info.rs:11-33): the Compact fields, in order
COMPACTS = (("tempo", 16), ("last_step", 64), ("blocks_since_last_step", 64), ("emission", 64), ("alpha_in", 64),
            ("alpha_out", 64), ("tao_in", 64), ("alpha_out_emission", 64), ("alpha_in_emission", 64),
            ("tao_in_emission", 64), ("pending_alpha_emission", 64), ("pending_root_emission", 64),
            ("subnet_volume", 128), ("network_registered_at", 64))
# DynamicInfo field -> the function-1 field it reports (dynamic_info.rs:55-72)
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


def recorded_dynamic_info():
    """{netuid: DynamicInfo numbers} from the golden fixture's get_all_dynamic_info answer (every byte decoded)."""
    hex_value = next(result for request, result in _recorded("9631888")
                     if request["params"][0] == "SubnetInfoRuntimeApi_get_all_dynamic_info")
    infos = decode(hex_value, lambda r: r.vec(lambda: r.option(lambda: dynamic_info(r))))
    return {info["netuid"]: info for info in infos if info is not None}


def test_snapshot_fields_equal_the_chains_dynamic_info_at_the_same_hash(node, client):
    """Golden block 2: get_all_dynamic_info reports 132 subnets (root, the 3 not started, the 128 rows). On all
    128 rows every DynamicInfo number equals function 1: the 10 direct fields, pending_alpha_emission = the
    server + validator pendings (:65-67), blocks_since_last_step = H - last_step (:42), and the hard zeros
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
                  and info["pending_alpha_emission"] == row["pending_server"] + row["pending_validator"]
                  and info["blocks_since_last_step"] == max(0, snap.block - row["last_step"])
                  and info["emission"] == info["pending_root_emission"] == 0)
    assert equal == 128
    # the pendings DynamicInfo does not report: root alpha dividends, owner cut, gamma
    assert [sum(row[key] > 0 for row in direct.values())
            for key in ("pending_root_alpha", "pending_owner", "pending_gamma")] == [128, 126, 7]


def test_subnet_fields_takes_the_miner_slot_of_the_emission_weights():
    """emission_weights.rs:256,284-290: absent = the default vector, short = zero-padded; slot 5 is the miner's."""
    values = dict.fromkeys(fields.DIRECT.values(), 1)
    assert fields.subnet_fields({**values, "SubnetEmissionWeights": None})["miner_slot"] == \
        fields.canonical_weights()[4]
    assert fields.subnet_fields({**values, "SubnetEmissionWeights": (1, 2, 3, 4, 5)})["miner_slot"] == 5
    assert fields.subnet_fields({**values, "SubnetEmissionWeights": (1, 2, 3)})["miner_slot"] == 0
