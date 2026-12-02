import unittest

from dtaostats import scale as S


class HashTest(unittest.TestCase):
    def test_xxh64_reference_vectors(self):
        self.assertEqual(S.xxh64(b"", 0), 0xEF46DB3751D8E999)
        self.assertEqual(S.xxh64(b"a", 0), 0xD24EC4F1A98C6E5B)
        self.assertEqual(S.xxh64(b"abc", 0), 0x44BC2CF5AD770999)
        # > 32 bytes exercises the 4-lane loop
        self.assertEqual(S.xxh64(b"Nobody inspects the spammish repetition", 0), 0xFBCEA83C8A378BF1)

    def test_twox128_well_known_prefixes(self):
        self.assertEqual(S.twox128(b"System").hex(), "26aa394eea5630e07c48ae0c9558cef7")
        self.assertEqual(S.twox128(b"Account").hex(), "b99d880ec681799c0cf30e8886371da9")
        self.assertEqual(S.storage_prefix("Timestamp", "Now").hex(),
                         "f0c365c3cf59d671eb72da0e7a4113c49f1f0515f462cdcf84e0f1d6045dfcbb")

    def test_concat_hashers_keep_the_key(self):
        raw = (72).to_bytes(2, "little")
        self.assertEqual(S.hash_key("Identity", raw), raw)
        self.assertEqual(S.hash_key("Twox64Concat", raw)[8:], raw)
        self.assertEqual(S.hash_key("Blake2_128Concat", raw)[16:], raw)
        self.assertEqual(len(S.hash_key("Blake2_128Concat", raw)), 18)


class DecodeTest(unittest.TestCase):
    def test_compact(self):
        for raw, val in [(b"\x00", 0), (b"\xfc", 63), (b"\x01\x01", 64), (b"\x02\x00\x01\x00", 2**14),
                         (b"\x03\x00\x00\x00\x40", 2**30)]:
            self.assertEqual(S.Reader(raw).compact(), val)

    def test_integers_and_fixed_point(self):
        self.assertEqual(S.decode(S.u64, (5 * 10**9).to_bytes(8, "little")), 5 * 10**9)
        self.assertEqual(S.decode(S.u64f64, (3 << 64).to_bytes(16, "little")), 3.0)
        self.assertEqual(S.decode(S.u96f32, (1 << 31).to_bytes(16, "little")), 0.5)
        self.assertEqual(S.decode(S.i96f32, (-(1 << 32) & (2**128 - 1)).to_bytes(16, "little")), -1.0)

    def test_vec_of_tuples(self):
        raw = b"\x08" + (1).to_bytes(2, "little") + (7).to_bytes(8, "little") \
            + (2).to_bytes(2, "little") + (9).to_bytes(8, "little")
        self.assertEqual(S.decode(S.vec(S.tup(S.u16, S.u64)), raw), [(1, 7), (2, 9)])

    def test_ss58(self):
        # Alice's well-known dev key
        alice = bytes.fromhex("d43593c715fdd31c61141abd04a99fd6822c8558854ccde39a5684e7a56da27d")
        self.assertEqual(S.ss58(alice), "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY")


if __name__ == "__main__":
    unittest.main()
