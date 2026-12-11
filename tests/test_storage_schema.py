"""Our storage item definitions vs the runtime metadata of specs 497 and 498 (hashers,
defaults). Both fixtures come from scripts/storage_schema.py; the 70 items we read are
identical in the two specs (498 only adds GammaBalances, which we do not read)."""
import json
import os
import unittest

from dtaostats import scale as S
from dtaostats import storage as st

HERE = os.path.join(os.path.dirname(__file__), "fixtures")


class StorageSchemaTest(unittest.TestCase):
    """Spec 498, the current finney runtime."""
    SPEC = 498

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(HERE, f"storage_schema_v{cls.SPEC}.json")) as f:
            fixture = json.load(f)
        assert fixture["spec_version"] == cls.SPEC
        cls.meta = fixture["storage"]
        cls.items = {f"{i.pallet}.{i.name}": i for i in [
            *st.GLOBALS.values(), *st.SUBNET_MAPS.values(), *st.DOUBLE_MAPS.values(),
            st.TOTAL_HOTKEY_ALPHA, st.DELEGATES, st.ALPHA_V2, st.TOTAL_HOTKEY_SHARES_V2,
            st.KEYS, st.OWNER, st.AUTO_STAKE_DESTINATION]}

    def test_every_item_is_in_the_metadata(self):
        # Timestamp.Now and System.LastRuntimeUpgrade are standard FRAME items outside
        # the subtensor pallets this fixture was taken from
        missing = set(self.items) - set(self.meta) - {"Timestamp.Now", "System.LastRuntimeUpgrade"}
        self.assertFalse(missing)

    def test_hashers(self):
        for name, m in self.meta.items():
            self.assertEqual(tuple(m["hashers"]), self.items[name].hashers, name)

    def test_defaults_decode_to_ours(self):
        for name, m in self.meta.items():
            item = self.items[name]
            if m["modifier"] == "Optional":
                self.assertIsNone(item.default, name)
                continue
            value = S.decode(item.decoder, bytes.fromhex(m["default"][2:]))
            if isinstance(value, float):
                # fixed-point defaults (e.g. I96F32 3e-6) are not exact in binary
                self.assertAlmostEqual(value, item.default, delta=1e-4 * abs(item.default), msg=name)
            else:
                self.assertEqual(value, item.default, name)


class StorageSchemaV497Test(StorageSchemaTest):
    """Spec 497 (finney before block 9638795): past blocks decode with the same layout."""
    SPEC = 497

    def test_same_as_498(self):
        with open(os.path.join(HERE, "storage_schema_v498.json")) as f:
            self.assertEqual(json.load(f)["storage"], self.meta)


if __name__ == "__main__":
    unittest.main()
