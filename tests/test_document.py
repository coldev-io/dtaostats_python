"""The document, its files and the settings."""

import csv
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dtaostats import config, output, report
from dtaostats.simulate import SCENARIOS, Scenario

from .helpers import BLOCK, snapshot

LEGACY_FIELDS = [
    "price", "trading_price", "low_price", "tao_in", "alpha_in", "alpha_out", "alpha_held", "alpha_burned",
    "alpha_ratio", "tao_locked", "tao_dereg_excess", "liq_price", "root_prop", "yield_4wpct", "burnpct",
]  # fmt: skip


class Document(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scenarios = (SCENARIOS["hold"], SCENARIOS["miners_sell"])
        cls.document = report.build(snapshot(), {"1h": 300, "6h": 1800}, cls.scenarios, check={"ok": True})

    def test_top_level_keeps_the_previous_layout(self):
        keys = list(self.document)
        self.assertEqual(keys[:3], ["time", "block", "meta"])
        self.assertEqual(keys[3:], [f"sn{netuid}" for netuid in snapshot().netuids])
        self.assertEqual(self.document["block"], BLOCK)
        self.assertEqual(self.document["time"], snapshot().values["Now"] / 1000.0)

    def test_previous_fields_come_first_and_in_their_old_order(self):
        for key, subnet in self.document.items():
            if key.startswith("sn"):
                self.assertEqual(list(subnet)[: len(LEGACY_FIELDS)], LEGACY_FIELDS, key)

    def test_meta_says_what_was_computed(self):
        meta = self.document["meta"]
        self.assertEqual(meta["schema"], report.SCHEMA)
        self.assertEqual(meta["spec_version"], 498)
        self.assertEqual(meta["horizons"], {"1h": 300, "6h": 1800})
        self.assertEqual(list(meta["scenarios"]), ["hold", "miners_sell"])
        self.assertEqual(meta["scenarios"]["miners_sell"], {"miners_sell": 1.0, "owner_sell": 0.0, "root_sell": 0.0})
        self.assertEqual(meta["check"], {"ok": True})
        self.assertEqual(meta["network"]["subnets"], 132)
        self.assertAlmostEqual(meta["network"]["block_emission"], 0.5)
        self.assertAlmostEqual(meta["network"]["tao_emission"], 0.5, places=6)
        self.assertIs(meta["network"]["gamma_minting"], True)

    def test_every_subnet_has_every_horizon_and_scenario(self):
        for key, subnet in self.document.items():
            if key.startswith("sn"):
                self.assertEqual(list(subnet["proj"]), ["1h", "6h"], key)
                for horizon in subnet["proj"].values():
                    self.assertEqual(list(horizon), ["hold", "miners_sell"], key)

    def test_four_week_yield_is_scaled_from_the_longest_horizon_when_there_is_none(self):
        subnet = self.document["sn64"]
        expected = subnet["proj"]["6h"]["miners_sell"]["net_yield_pct"] * report.LEGACY_HORIZON / 1800
        self.assertAlmostEqual(subnet["yield_4wpct"], expected)

    def test_four_week_yield_is_taken_as_is_when_the_horizon_is_there(self):
        self.assertEqual(report._legacy_yield({"1d": 7200, "4w": 201_600}, ["hold", "miners_sell"]), ("4w", "miners_sell", 1.0))
        self.assertEqual(report._legacy_yield({"4w": 201_600}, ["hold"]), ("4w", "hold", 1.0))
        self.assertIsNone(report._legacy_yield({}, ["hold"]))

    def test_no_horizon_gives_current_figures_only(self):
        document = report.build(snapshot(), {}, self.scenarios)
        self.assertEqual(document["sn64"]["proj"], {})
        self.assertIsNone(document["sn64"]["yield_4wpct"])
        self.assertIsNone(document["meta"]["network"]["locked_increase"])
        self.assertEqual(document["sn64"]["tao_in"], self.document["sn64"]["tao_in"])

    def test_a_subnet_that_has_not_started_is_listed_unchanged(self):
        idle = [s for k, s in self.document.items() if k.startswith("sn") and not s["started"]]
        self.assertEqual(len(idle), 2)
        for subnet in idle:
            self.assertFalse(subnet["emits"])
            self.assertEqual(subnet["proj"]["6h"]["hold"]["tao_in"], subnet["tao_in"])
            self.assertEqual(subnet["proj"]["6h"]["hold"]["yield_pct"], 0.0)

    def test_json_is_strict_and_has_one_line_per_key(self):
        text = output.to_json(self.document)
        self.assertEqual(len(text.splitlines()), len(self.document) + 2)
        parsed = json.loads(text, parse_constant=self.fail)  # no NaN, no Infinity
        self.assertEqual(list(parsed), list(self.document))
        self.assertEqual(parsed["sn64"]["price"], self.document["sn64"]["price"])
        self.assertTrue(text.splitlines()[1].startswith('"time": '))

    def test_numbers_json_cannot_hold_become_null(self):
        text = output.to_json({"a": float("nan"), "b": {"c": [float("inf"), 1.5]}})
        self.assertEqual(json.loads(text), {"a": None, "b": {"c": [None, 1.5]}})

    def test_csv_keeps_the_previous_column_names(self):
        text = output.to_csv(report.build(snapshot(), {"1d": 7200}, self.scenarios))
        rows = list(csv.DictReader(io.StringIO(text)))
        self.assertEqual(len(rows), 132)
        header = list(rows[0])
        self.assertEqual(header[:6], ["sn", "registered_at", "price", "low_price", "low_price/price%", "eq_price"])
        for name in ("yield_per_day%", "price_drop_one_day%", "miner_burn", "est_yield_per_4week%", "w2"):
            self.assertIn(name, header)
        self.assertNotIn("yield_per_week%", header)  # no one-week horizon was asked for
        self.assertIn("net_yield_1d_miners_sell%", header)
        row = next(row for row in rows if row["sn"] == "64")
        self.assertEqual(float(row["tao_in"]), self.document["sn64"]["tao_in"])
        for value in row.values():
            self.assertNotIn("nan", value.lower())
            self.assertNotIn("float", value)


class Files(unittest.TestCase):
    def test_latest_files_and_one_file_per_block(self):
        with tempfile.TemporaryDirectory() as folder:
            writer = output.Writer(folder, keep_blocks=2)
            for block in (5, 6, 7):
                self.assertTrue(writer.write(block, f"json {block}", f"csv {block}"))
            out = Path(folder)
            self.assertEqual((out / "dtaostats.json").read_text(), "json 7")
            self.assertEqual((out / "dtaostats.csv").read_text(), "csv 7")
            self.assertEqual(sorted(path.name for path in (out / "blocks").iterdir()), ["6.json", "7.json"])

    def test_a_late_older_block_does_not_replace_the_latest(self):
        with tempfile.TemporaryDirectory() as folder:
            writer = output.Writer(folder, keep_blocks=5)
            writer.write(8, "json 8")
            self.assertFalse(writer.write(7, "json 7"))
            out = Path(folder)
            self.assertEqual((out / "dtaostats.json").read_text(), "json 8")
            self.assertEqual((out / "blocks" / "7.json").read_text(), "json 7")
            self.assertFalse((out / "dtaostats.csv").exists())

    def test_what_was_seen_later_is_the_latest_whatever_its_number(self):
        # Block numbers go back when the node's best chain changes: the caller's order decides.
        with tempfile.TemporaryDirectory() as folder:
            writer = output.Writer(folder, keep_blocks=2)
            for order, block in enumerate((900, 901, 100, 101)):
                self.assertTrue(writer.write(block, f"json {block}", order=order))
                path = Path(folder) / "blocks" / f"{block}.json"
                os.utime(path, ns=(order * 10**9, order * 10**9))  # as if written a second apart
            self.assertFalse(writer.write(902, "json 902", order=1.5))  # computed late, seen before block 100
            self.assertEqual((Path(folder) / "dtaostats.json").read_text(), "json 101")
            kept = sorted(path.name for path in (Path(folder) / "blocks").iterdir())
            self.assertEqual(kept, ["101.json", "902.json"])  # the two written last

    def test_a_folder_that_was_emptied_is_made_again(self):
        for keep_blocks in (0, 3):
            with tempfile.TemporaryDirectory() as folder:
                out = Path(folder) / "out"
                writer = output.Writer(out, keep_blocks)
                writer.write(1, "json 1")
                shutil.rmtree(out)
                writer.write(2, "json 2")
                self.assertEqual((out / "dtaostats.json").read_text(), "json 2")
                self.assertEqual((out / "blocks" / "2.json").exists(), bool(keep_blocks))

    def test_a_write_that_fails_leaves_no_half_file(self):
        with tempfile.TemporaryDirectory() as folder:
            writer = output.Writer(folder, keep_blocks=2)
            writer.write(1, "json 1")
            with mock.patch.object(output.os, "replace", side_effect=OSError(28, "No space left on device")):
                with self.assertRaises(OSError):
                    writer.write(2, "json 2")
            self.assertEqual(sorted(path.name for path in (Path(folder) / "blocks").iterdir()), ["1.json"])
            self.assertEqual((Path(folder) / "dtaostats.json").read_text(), "json 1")

    def test_no_per_block_files_when_none_are_kept(self):
        with tempfile.TemporaryDirectory() as folder:
            output.Writer(folder, keep_blocks=0).write(8, "json 8")
            self.assertEqual([path.name for path in Path(folder).iterdir()], ["dtaostats.json"])

    def test_files_of_others_and_leftovers_are_left_alone(self):
        with tempfile.TemporaryDirectory() as folder:
            blocks = Path(folder) / "blocks"
            blocks.mkdir()
            (blocks / "notes.txt").write_text("mine")
            writer = output.Writer(folder, keep_blocks=1)
            writer.write(1, "a")
            writer.write(2, "b")
            self.assertEqual(sorted(path.name for path in blocks.iterdir()), ["2.json", "notes.txt"])
            self.assertEqual([path.name for path in Path(folder).iterdir() if path.suffix == ".tmp"], [])


class Settings(unittest.TestCase):
    def test_defaults_need_no_environment(self):
        settings = config.load(environ={})
        self.assertEqual(settings.node_url, "ws://127.0.0.1:9944")
        self.assertEqual(settings.horizons, {"1d": 7200, "1w": 50400, "4w": 201600})
        self.assertEqual([scenario.name for scenario in settings.scenarios], ["hold", "miners_sell", "all_sell"])
        self.assertEqual((settings.head, settings.workers, settings.keep_blocks, settings.csv), ("best", 2, 50, True))

    def test_environment_then_command_line(self):
        environ = {"HORIZONS": "2d=14400", "WORKERS": "3", "CSV": "0", "OUT_DIR": ""}
        settings = config.load({"WORKERS": "1", "HORIZONS": None}, environ)
        self.assertEqual(settings.horizons, {"2d": 14400})
        self.assertEqual(settings.workers, 1)
        self.assertFalse(settings.csv)
        self.assertEqual(settings.out_dir, "out")  # an empty variable counts as not set

    def test_horizons(self):
        self.assertEqual(config.parse_horizons("1d=7200, 1w=50400"), {"1d": 7200, "1w": 50400})
        self.assertEqual(config.parse_horizons("none"), {})
        for wrong in ("7200", "1d=0", "1d=x", "1d=7200,1d=7200", "a b=1"):
            with self.assertRaises(ValueError, msg=wrong):
                config.parse_horizons(wrong)

    def test_scenarios(self):
        chosen = config.parse_scenarios("hold, cautious=0.5:0:1")
        self.assertEqual(chosen, (SCENARIOS["hold"], Scenario("cautious", 0.5, 0.0, 1.0)))
        for wrong in ("nobody", "x=1:1", "x=2:0:0", "hold,hold", "x=a:b:c"):
            with self.assertRaises(ValueError, msg=wrong):
                config.parse_scenarios(wrong)

    def test_a_wrong_setting_is_named(self):
        with self.assertRaisesRegex(ValueError, "WORKERS='0'"):
            config.load(environ={"WORKERS": "0"})
        with self.assertRaisesRegex(ValueError, "HEAD='newest'"):
            config.load(environ={"HEAD": "newest"})

    def test_a_node_address_that_cannot_be_used_is_said_at_once(self):
        for address in ("ws://127.0.0.1:9944", "wss://node.example:443/rpc?key=k", "http://[::1]:9944"):
            self.assertEqual(config.load(environ={"NODE_URL": address}).node_url, address)
        with self.assertRaisesRegex(ValueError, "NODE_URL='127.0.0.1:9944': not a ws://, wss://, http:// or https://"):
            config.load(environ={"NODE_URL": "127.0.0.1:9944"})
        with self.assertRaisesRegex(ValueError, "NODE_URL='ws://127.0.0.1:99999': Port out of range"):
            config.load(environ={"NODE_URL": "ws://127.0.0.1:99999"})


if __name__ == "__main__":
    unittest.main()
