"""Our storage item definitions vs the runtime metadata of spec 497 (hashers, defaults)."""
import json
import os
import unittest

from dtaostats import scale as S
from dtaostats import storage as st

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "storage_schema_v497.json")


class StorageSchemaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(FIXTURE) as f:
            cls.meta = json.load(f)["storage"]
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


if __name__ == "__main__":
    unittest.main()
