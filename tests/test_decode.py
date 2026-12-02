import pytest

from dtaostats.decode import Reader, ScaleError, decode, storage_key, twox64concat, twox128, xxh64

# Keys the finney node returned from state_getKeysPaged at block 9,631,786 (an early recorded probe).
NODE_TWOX64CONCAT_KEYS = [
    ("Swap", "SwapBalancer", 101,
     "0x746cc6d1e9dbcf1d03868e492c1d836e8129c00c7f7dc3242d3df9ca2338dc9a0763c98381dc89ab6500"),
    ("Swap", "SwapBalancer", 20,
     "0x746cc6d1e9dbcf1d03868e492c1d836e8129c00c7f7dc3242d3df9ca2338dc9affd9988329b4c4fb1400"),
    ("AlphaAssets", "AlphaBurned", 108,
     "0x22675d5b0c6bb35f892f28ed2a462afda5747a0c54d7c3c36fa930aea935e15106a4a3d6d7a1f1146c00"),
    ("AlphaAssets", "AlphaBurned", 20,
     "0x22675d5b0c6bb35f892f28ed2a462afda5747a0c54d7c3c36fa930aea935e151ffd9988329b4c4fb1400"),
]


@pytest.mark.parametrize("data, digest", [
    (b"", 0xEF46DB3751D8E999),
    (b"a", 0xD24EC4F1A98C6E5B),
    (b"abc", 0x44BC2CF5AD770999),
    (b"Nobody inspects the spammish repetition", 0xFBCEA83C8A378BF1),
])
def test_xxh64_vectors(data, digest):
    assert xxh64(data) == digest


def test_twox128_gives_the_well_known_substrate_keys():
    assert twox128(b"System").hex() == "26aa394eea5630e07c48ae0c9558cef7"
    assert storage_key("System", "Account") == (
        "0x26aa394eea5630e07c48ae0c9558cef7b99d880ec681799c0cf30e8886371da9"
    )
    assert storage_key("Timestamp", "Now") == (
        "0xf0c365c3cf59d671eb72da0e7a4113c49f1f0515f462cdcf84e0f1d6045dfcbb"
    )


@pytest.mark.parametrize("pallet, item, netuid, key", NODE_TWOX64CONCAT_KEYS)
def test_twox64concat_keys_match_the_node(pallet, item, netuid, key):
    assert storage_key(pallet, item, twox64concat, netuid.to_bytes(2, "little")) == key


@pytest.mark.parametrize("hex_value, value", [
    ("0x00", 0),
    ("0xfc", 63),
    ("0x0101", 64),
    ("0x02000100", 1 << 14),
    ("0x0300000040", 1 << 30),
    ("0x130000000000000001", 1 << 56),
])
def test_compact(hex_value, value):
    assert decode(hex_value, lambda r: r.compact(64)) == value


@pytest.mark.parametrize("hex_value, read", [
    ("0x02", Reader.boolean),
    ("0x02", lambda r: r.option(r.u64)),
    ("0x0100", lambda r: r.compact(64)),  # 0 in the two-byte mode
    ("0x0300000020", lambda r: r.compact(64)),  # 2**29 in the four-byte big-int mode
    ("0x0104", lambda r: r.compact(8)),  # 256 is no u8
    ("0x08" + "00" * 16, lambda r: r.vec(r.u64, limit=1)),
    ("0x0000", Reader.u64),
    ("0x" + "00" * 9, Reader.u64),
    ("0000000000000000", Reader.u64),
    ("0x00 00 00 00 00 00 00 00", Reader.u64),  # bytes.fromhex alone would take the spaces
    ("0x000000000000000", Reader.u64),  # odd length
    ("0x00000000000000000", Reader.u64),
    ("0x0000000000000000" + chr(10), Reader.u64),  # a trailing newline
    ("0x00000000000000AB", Reader.u64),  # upper case: no node sends it
    ("0x000000000000000g", Reader.u64),
    (None, Reader.u64),
])
def test_bad_bytes_are_refused(hex_value, read):
    with pytest.raises(ScaleError):
        decode(hex_value, read)
