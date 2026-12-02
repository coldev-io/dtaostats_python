# subnet-epoch-consensus.req.json / .resp.json

Not a node response. These two files are rebuilt offline from a decoded seed of golden block 2 (block 9,631,888,
the hash in head.json): a JSON file of storage values that an independent decoder wrote from its own node read at
that block hash (sha12 5cd598535b9f). The seed records SubtensorModule.SubnetEpochConsensus for netuids 0..131:
stored Null on 24, 37, 42, 57, 58, 116 and 120, stored Yuma on 82, absent on the other 124.

The request is the state_queryStorageAt a run sends for those 132 keys at that hash. Each key is
twox128("SubtensorModule") + twox128("SubnetEpochConsensus") + the netuid as a little-endian u16 (Identity hasher),
prefix 0x658faa385070e074c85bf6b568cf055512a2afa59d7389e40b256460d9b1fdcd (v497 lib.rs:3090; the enum at
lib.rs:654-661, a ValueQuery whose default is Yuma). The answer gives each stored value as its SCALE bytes, the
enum's u8 index ("0x00" Yuma, "0x01" Null), and JSON null for an absent key, as a node answers. The build checked
that the seed's block hash is head.json's and that its 124 absent keys carry the storage default, Yuma.

| file | size | sha12 |
|---|---|---|
| subnet-epoch-consensus.req.json | 9,915 | 6fb28ee17679 |
| subnet-epoch-consensus.resp.json | 10,704 | 29e7f4edf84f |

tests/test_reads.py checks the 8 stored and 124 absent keys and their decoding. pair3-9632519/ has no recording of
SubnetEpochConsensus or TotalAlphaStaked: the fake node answers those keys there as absent (Yuma and 0), and
tests/test_reads.py names them.
