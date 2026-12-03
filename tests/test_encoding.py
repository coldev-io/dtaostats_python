"""Hashing, SCALE decoding and storage keys: the parts that talk to the node byte by byte."""

import unittest

from dtaostats import scale, storage
from dtaostats.hashing import twox64_concat, twox128, xxh64


class Hashing(unittest.TestCase):
    def test_xxh64_reference_vectors(self):
        self.assertEqual(xxh64(b""), 0xEF46DB3751D8E999)
        self.assertEqual(xxh64(b"abc"), 0x44BC2CF5AD770999)
        self.assertEqual(xxh64(b"xxhash"), 0x32DD38952C4BC720)
        self.assertEqual(xxh64(b"xxhash", seed=20141025), 0xB559B98D844E0635)

    def test_twox128_of_well_known_names(self):
        self.assertEqual(twox128(b"System").hex(), "26aa394eea5630e07c48ae0c9558cef7")
        self.assertEqual(twox128(b"Number").hex(), "02a5c1b19ab7a04f536c519aca4983ac")
        self.assertEqual(twox128(b"Balances").hex(), "c2261276cc9d1f8598ea4b6a74b15c2f")
        self.assertEqual(twox128(b"TotalIssuance").hex(), "57c875e4cff74148e4628f264b974c80")

    def test_twox64_concat_keeps_the_key_readable(self):
        key = (64).to_bytes(2, "little")
        self.assertEqual(twox64_concat(key), xxh64(key).to_bytes(8, "little") + key)


class Scale(unittest.TestCase):
    def test_compact_integers_of_every_width(self):
        self.assertEqual(scale.compact(bytes([0x00])), (0, 1))
        self.assertEqual(scale.compact(bytes([0xFC])), (63, 1))
        self.assertEqual(scale.compact(bytes([0x01, 0x01])), (64, 2))
        self.assertEqual(scale.compact(bytes([0xFD, 0xFF])), (16383, 2))
        self.assertEqual(scale.compact(bytes([0x02, 0x00, 0x01, 0x00])), (16384, 4))
        self.assertEqual(scale.compact(bytes([0x03, 0x00, 0x00, 0x00, 0x40])), (1 << 30, 5))

    def test_compact_reads_from_an_offset(self):
        self.assertEqual(scale.compact(bytes([0xAA, 0x08, 0xBB]), 1), (2, 2))

    def test_fixed_point_keeps_the_bit_pattern(self):
        self.assertEqual(scale.u96f32((3 << 31).to_bytes(16, "little")), 3 << 31)  # 1.5
        self.assertEqual(scale.i96f32((-(1 << 32)).to_bytes(16, "little", signed=True)), -(1 << 32))
        self.assertEqual(scale.u64f64.frac_bits, 64)

    def test_vectors(self):
        two = bytes([0x08]) + (7).to_bytes(8, "little") + (9).to_bytes(8, "little")
        self.assertEqual(scale.vec_u64(two), [7, 9])
        pair = bytes([0x04]) + (5).to_bytes(2, "little") + (11).to_bytes(8, "little")
        self.assertEqual(scale.vec_netuid_u64(pair), [(5, 11)])
        self.assertEqual(scale.vec_u64(bytes([0x00])), [])

    def test_a_struct_of_u64_fields(self):
        # TaoUsdPriceState { accepted, feed, fed_at } as read at block 9640943: 167.88 dollars per TAO.
        state = bytes.fromhex("49d16e162700000049d16e1627000000e51b930000000000")
        self.assertEqual(scale.u64s(state), [167880085833, 167880085833, 9640933])

    def test_runtime_version_is_the_leading_compact(self):
        # LastRuntimeUpgradeInfo { spec_version: Compact<u32>, spec_name: String }
        info = bytes([0xC9, 0x07]) + bytes([0x38]) + b"node-subtensor"
        self.assertEqual(scale.leading_compact(info), 498)


class StorageKeys(unittest.TestCase):
    def test_plain_value_key(self):
        number = next(item for item in storage.GLOBALS if item.name == "Number")
        self.assertEqual(
            storage.value_key(number), "0x26aa394eea5630e07c48ae0c9558cef702a5c1b19ab7a04f536c519aca4983ac"
        )

    def test_subtensor_maps_append_the_netuid_as_is(self):
        tao = next(item for item in storage.PER_SUBNET if item.name == "SubnetTAO")
        self.assertEqual(storage.map_key(tao, 72), storage.value_key(tao) + "4800")
        self.assertEqual(storage.map_key(tao, 300), storage.value_key(tao) + "2c01")

    def test_swap_maps_hash_the_netuid(self):
        fee = next(item for item in storage.PER_SUBNET if item.name == "FeeRate")
        self.assertEqual(storage.map_key(fee, 72), storage.value_key(fee) + twox64_concat(b"\x48\x00").hex())

    def test_double_map_key(self):
        key = storage.double_map_key(storage.UNCONVERTED_GAMMA, 3, 258)
        self.assertEqual(key, storage.value_key(storage.UNCONVERTED_GAMMA) + "0300" + "0201")

    def test_missing_value_decodes_to_the_chain_default(self):
        tempo = next(item for item in storage.PER_SUBNET if item.name == "Tempo")
        self.assertEqual(storage.decode(tempo, None), 360)
        self.assertEqual(storage.decode(tempo, "0x6400"), 100)
        feed = next(item for item in storage.GLOBALS if item.name == "TaoUsdPrice")
        self.assertIsNone(storage.decode(feed, None))  # never fed

    def test_default_emission_weights_add_up_to_one(self):
        self.assertEqual(sum(storage.DEFAULT_EMISSION_WEIGHTS), storage.U64_MAX)
        self.assertEqual(storage.DEFAULT_EMISSION_WEIGHTS[:2], [0, 0])  # no burn, no recycle

    def test_no_item_is_listed_twice(self):
        names = [(item.pallet, item.name) for item in storage.GLOBALS + storage.PER_SUBNET]
        self.assertEqual(len(names), len(set(names)))


if __name__ == "__main__":
    unittest.main()
