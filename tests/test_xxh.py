from dtaostats.xxh import xxh64, twox128

def test_xxh64_known_vectors():
    # Canonical XXH64 test vectors (empty and "a") with seed 0.
    assert xxh64(b"", 0) == 0xEF46DB3751D8E999
    assert xxh64(b"a", 0) == 0xD24EC4F1A98C6E5B

def test_twox128_prefix_stable():
    # SubtensorModule pallet storage prefix must be stable (first 16 bytes of any key).
    assert twox128(b"SubtensorModule").hex() == "658faa385070e074c85bf6b568cf0555"
