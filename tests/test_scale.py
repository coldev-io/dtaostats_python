import unittest

from dtaostats import scale as sc


class ScaleTest(unittest.TestCase):
    def test_xxh64_and_twox128_match_substrate(self):
        self.assertEqual(sc.xxh64(b""), 0xEF46DB3751D8E999)
        self.assertEqual(sc.twox128(b"System").hex(), "26aa394eea5630e07c48ae0c9558cef7")
        self.assertEqual(sc.prefix("System", "Account").hex(), "26aa394eea5630e07c48ae0c9558cef7b99d880ec681799c0cf30e8886371da9")

    def test_netuid_keys(self):
        self.assertTrue(sc.netuid_key("SubtensorModule", "SubnetTAO", 93).endswith(bytes([93, 0])))
        blake = sc.netuid_key("SubtensorModule", "SubnetIdentitiesV3", 1, "blake2_128concat")
        self.assertEqual(len(blake), 32 + 16 + 2)

    def test_compact_and_values(self):
        self.assertEqual(sc.Reader(bytes([0x08])).compact(), 2)
        self.assertEqual(sc.Reader(bytes([0x15, 0x01])).compact(), 69)
        self.assertEqual(sc.Reader(bytes([0xFE, 0xFF, 0x03, 0x00])).compact(), 0xFFFF)
        self.assertEqual(sc.rao((1_500_000_000).to_bytes(8, "little")), 1.5)
        self.assertEqual(sc.i96f32((3 << 31).to_bytes(16, "little")), 1.5)
        self.assertEqual(sc.u64_vec(bytes([0x08]) + (1).to_bytes(8, "little") + (2).to_bytes(8, "little")), [1, 2])
        self.assertEqual(sc.utf8(bytes([0x0C]) + b"abc"), "abc")


if __name__ == "__main__":
    unittest.main()
