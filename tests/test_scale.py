import unittest

from dtaostats import scale as s
from dtaostats import storage


class HashTest(unittest.TestCase):
    def test_xxh64_reference_values(self):
        # Reference values from the xxHash C library.
        self.assertEqual(s.xxh64(b"", 0), 0xEF46DB3751D8E999)
        self.assertEqual(s.xxh64(b"a" * 100, 0), 0x375041E8B1DECFB3)
        self.assertEqual(s.xxh64(b"abc" * 13, 1), 0x64CEFB83A0DD38B7)

    def test_twox128_known_prefixes(self):
        self.assertEqual(s.twox128(b"System").hex(), "26aa394eea5630e07c48ae0c9558cef7")
        self.assertEqual(s.twox128(b"Account").hex(), "b99d880ec681799c0cf30e8886371da9")

    def test_map_keys(self):
        item = storage.SUBNET["tao_in"]
        key = item.key(72)
        self.assertTrue(key.startswith("0x" + s.storage_prefix("SubtensorModule", "SubnetTAO").hex()))
        self.assertTrue(key.endswith("4800"))                     # Identity(u16 LE)
        twox = storage.SUBNET["quote_weight"].key(1)
        self.assertEqual(len(bytes.fromhex(twox[2:])), 32 + 8 + 2)  # Twox64Concat(u16)
        blake = storage.SUBNET["name"].key(1)
        self.assertEqual(len(bytes.fromhex(blake[2:])), 32 + 16 + 2)


class DecodeTest(unittest.TestCase):
    def test_compact(self):
        for raw, value in [("00", 0), ("fc", 63), ("0101", 64), ("feffffff", 2**30 - 1),
                           ("0300000040", 2**30)]:
            self.assertEqual(s.Reader(bytes.fromhex(raw)).compact(), value, raw)

    def test_values(self):
        self.assertEqual(s.decode(s.u64, "0x" + (10**9).to_bytes(8, "little").hex()), 10**9)
        self.assertIsNone(s.decode(s.u64, None))
        self.assertEqual(s.decode(s.u64, None, 7), 7)
        self.assertTrue(s.decode(s.boolean, "0x01"))
        self.assertAlmostEqual(s.decode(s.u64f64, "0x" + (2**63).to_bytes(16, "little").hex()), 0.5)
        bits = -(3 * 2**31)
        self.assertEqual(s.decode(s.i96f32_bits, "0x" + bits.to_bytes(16, "little", signed=True).hex()), bits)

    def test_vec_tuple_text(self):
        raw = "08" + (28).to_bytes(2, "little").hex() + (5).to_bytes(8, "little").hex() \
            + (53).to_bytes(2, "little").hex() + (6).to_bytes(8, "little").hex()
        self.assertEqual(s.decode(s.vec(s.tuple_of(s.u16, s.u64)), "0x" + raw), [(28, 5), (53, 6)])
        self.assertEqual(s.decode(s.text, "0x" + "10" + b"Apex".hex()), "Apex")

    def test_truncated_value_raises(self):
        with self.assertRaises(ValueError):
            s.decode(s.u64, "0x0102")


if __name__ == "__main__":
    unittest.main()
