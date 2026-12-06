"""Storage hashing, SCALE decoding and the fixed-point / big-number arithmetic."""
import unittest

from dtaostats import chain, exact, fixed, hashing, scale


class Hashing(unittest.TestCase):
    def test_twox128_known_prefixes(self):
        self.assertEqual(hashing.twox128(b"System").hex(), "26aa394eea5630e07c48ae0c9558cef7")
        self.assertEqual(hashing.twox128(b"Account").hex(), "b99d880ec681799c0cf30e8886371da9")
        self.assertEqual(hashing.twox128(b"Timestamp").hex(), "f0c365c3cf59d671eb72da0e7a4113c4")

    def test_xxh64_reference_vectors(self):
        self.assertEqual(hashing.xxh64(b""), 0xEF46DB3751D8E999)
        self.assertEqual(hashing.xxh64(b"a"), 0xD24EC4F1A98C6E5B)
        self.assertEqual(hashing.xxh64(b"abc"), 0x44BC2CF5AD770999)
        # a long input exercises the 32-byte stripe loop
        self.assertEqual(hashing.xxh64(b"Nobody inspects the spammish repetition"), 0xFBCEA83C8A378BF1)

    def test_map_key_layouts(self):
        k = chain.map_key("SubtensorModule", "SubnetTAO", "Identity", 7)
        self.assertTrue(k.endswith("0700"))
        self.assertEqual(len(k), 2 + 64 + 4)
        k = chain.map_key("Swap", "SwapBalancer", "Twox64Concat", 7)
        self.assertEqual(len(k), 2 + 64 + 16 + 4)
        self.assertTrue(k.endswith("0700"))

    def test_netuid_storage_order(self):
        # Identity(u16) keys are little-endian: 256 = 00 01 sorts before 1 = 01 00
        self.assertEqual(chain.netuid_order([1, 2, 255, 256]), [256, 1, 2, 255])


class Scale(unittest.TestCase):
    def test_compact_and_vectors(self):
        self.assertEqual(scale.decode("Vec<u64>", "0x08" + "01" + "00" * 7 + "ff" * 8), [1, (1 << 64) - 1])
        self.assertEqual(scale.decode("Vec<(u16,u64)>", "0x04" + "3300" + "0a" + "00" * 7), [[51, 10]])
        self.assertEqual(scale.decode("I96F32", "0x" + "ff" * 16), -1)
        self.assertIsNone(scale.decode("u64", None))
        r = scale.Reader(bytes.fromhex("feff0300"))
        self.assertEqual(r.compact(), 0xFFFF >> 2 | (3 << 14))


class Fixed(unittest.TestCase):
    def test_mul_floors_div_truncates(self):
        t = fixed.I96F32
        self.assertEqual(t.mul(-1, 1), -1)  # -2^-32 * 2^-32 floors to -2^-32
        self.assertEqual(t.checked_div(-3, 2 << 32), -1)  # truncates toward zero
        self.assertIsNone(t.checked_div(1, 0))
        self.assertEqual(fixed.U64F64.safe_div(1, 0), 0)

    def test_transcendentals(self):
        t = fixed.I32F32
        self.assertAlmostEqual(fixed.ln(t.from_float(2.5), t) / 2**32, 0.9162907, places=6)
        self.assertAlmostEqual(fixed.exp(t.from_float(1.3), t) / 2**32, 3.6692967, places=6)
        self.assertAlmostEqual(fixed.safe_pow(fixed.U64F64.from_float(2.0), fixed.U64F64.from_int(3)) / 2**64,
                               8.0, places=5)
        self.assertEqual(fixed.safe_pow(0, fixed.U64F64.from_int(3)), 0)

    def test_pow_ratio_scaled_matches_safe_bigmath_tests(self):
        # pallets' safe-bigmath c37eadb src/integer.rs unit tests
        x, den = 21_000_000_000_000_000, 21_000_000_000_000_100
        for w1, w2 in ((500_000_000_000_000_000, 500_000_000_000_000_000),
                       (499_999_999_999_500_000, 500_000_000_000_500_000),
                       (500_000_000_000_250_000, 499_999_999_999_750_000)):
            self.assertEqual(fixed.pow_ratio_scaled(x, den, w1, w2, 256, 10**18), 999_999_999_999_995_238)
        self.assertEqual(fixed.pow_ratio_scaled(x, x + 1, 499_999_999_500_000_000, 500_000_000_500_000_000,
                                                256, 10**18), 999_999_999_999_999_952)

    def test_block_emission_halvings(self):
        self.assertEqual(exact.block_emission_for_issuance(0), 1_000_000_000)
        self.assertEqual(exact.block_emission_for_issuance(11_794_806_168_455_154), 500_000_000)
        self.assertEqual(exact.block_emission_for_issuance(10_499_999_000_000_000), 1_000_000_000)
        self.assertEqual(exact.block_emission_for_issuance(16_000_000_000_000_000), 250_000_000)
        self.assertEqual(exact.block_emission_for_issuance(21_000_000_000_000_000), 0)


if __name__ == "__main__":
    unittest.main()
