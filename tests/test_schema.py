"""The file schema (schema/dtaostats.schema.json), the contract every dtaostats.json meets, checked by the
standard-library checker tests/check_schema.py (an unchanged copy)."""

import hashlib
import json
from pathlib import Path

import pytest

from dtaostats import choices, writer
from .check_schema import main as check_schema
from .fakes import FIXTURES
from . import test_main
from .test_main import golden_run
from .test_writer import COUNTERS, RAO, VALUES, snapshot

SCHEMA = Path(__file__).resolve().parents[1] / "schema" / "dtaostats.schema.json"
CHECKER = Path(__file__).with_name("check_schema.py")
BITS, SIGNED = "#/$defs/bits", "#/$defs/signedBits"
NULLABLE = ("eq_price", "low_ratio_pct", "liq_ratio_pct", "alpha_burned_pct", "yield_per_day", "yield_per_week",
            "yield_per_4week", "yield_per_year")
RAO_PATTERN = "^(0|[1-9][0-9]*)$"


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_the_schema_and_the_checker_are_the_pinned_files():
    assert sha256(SCHEMA).startswith("2199dfdb0d38")
    assert sha256(CHECKER).startswith("b63364e07b6b")


def test_the_golden_2_file_passes_in_p2_mode(tmp_path, capsys):
    """--p2: meta is required; every key of all 128 rows is checked."""
    golden_run(tmp_path)
    assert check_schema(["check_schema.py", "--p2", str(SCHEMA), str(tmp_path / "dtaostats.json")]) == 0
    lines = capsys.readouterr().out.splitlines()
    # 9367 keys before meta.spec_warning, meta.forecast (null here) and meta.settings.forecast_step
    added = len(test_main.LATER_META) + len(["forecast_step"])
    assert lines[-3:] == ["mode   --p2 (meta required)", f"block=9631888 subnets=128 keys={9367 + added} mismatches=0",
                          "PASS"]


def test_meta_choices_holds_the_eight_settings_each_one_of_its_allowed_values():
    """meta.choices is closed: the eight settings of dtaostats/choices.py, all required, each an enum of its allowed
    values in their order there."""
    node = json.loads(SCHEMA.read_text())["$defs"]["meta"]["properties"]["choices"]
    assert {name: sub["enum"] for name, sub in node["properties"].items()} == {
        name: list(allowed) for name, (allowed, _) in choices.OPTIONS.items()}
    assert node["required"] == list(choices.OPTIONS)
    assert node["additionalProperties"] is False


@pytest.mark.parametrize("misspelt, value, mismatches", [
    (True, "site", ["meta.choices: required key ALPHA_HELD missing",
                    "meta.choices.ALPHA_HLED: key not declared in the schema"]),
    (False, "chain", ["meta.choices.ALPHA_HELD: value 'chain' not in enum ['site', 'unburned']"]),
], ids=["misspelt-key", "bad-value"])
def test_a_misspelt_choice_or_a_value_not_allowed_fails_in_p2_mode(tmp_path, capsys, misspelt, value, mismatches):
    """The golden-2 file with ALPHA_HELD written ALPHA_HLED, or set to a value it does not allow, fails --p2."""
    golden_run(tmp_path)
    doc = json.loads((tmp_path / "dtaostats.json").read_text())
    chosen = doc["meta"]["choices"]
    if misspelt:
        del chosen["ALPHA_HELD"]
    chosen["ALPHA_HLED" if misspelt else "ALPHA_HELD"] = value
    assert check(tmp_path, capsys, doc) == (1, [f"MISMATCH {line}" for line in mismatches])


def test_the_site_capture_of_golden_block_2_passes_in_schema_only_mode(capsys):
    """The site's own full file at 04:49:10Z (no meta, so schema-only mode): today's keys fit the schema."""
    capture = FIXTURES / "dtaostats-io-044910Z" / "dtaostats.json"
    assert check_schema(["check_schema.py", str(SCHEMA), str(capture)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[-3:] == ["mode   schema only (meta optional)", "block=9631888 subnets=128 keys=2050 mismatches=0",
                          "PASS"]


def test_only_the_signed_storage_item_takes_signed_bits():
    """Every bits key by the v497 type of its value. Signed: SubnetMovingPrice, I96F32
    (subtensor lib.rs:2092-2093). Unsigned: EmissionGateBar U64F64 (lib.rs:2519), the spot current_price U64F64
    (swap pallet/impls.rs:22), RootProp U96F32 (lib.rs:2108-2109), SwapBalancer = Balancer { quote: Perquintill }
    (swap pallet/mod.rs:110-111, balancer.rs:66-68), the shares U64F64 (subnet_emissions.rs:354, :63-70) and the
    Hill gate factor U64F64 (subnet_emissions.rs:490)."""
    schema = json.loads(SCHEMA.read_text())
    owners = {"": schema, **schema["$defs"]}
    found = {(owner, key): node["$ref"] for owner, holder in owners.items()
             for key, node in holder.get("properties", {}).items() if node.get("$ref") in (BITS, SIGNED)}
    assert found == {
        ("", "emission_gate_bar_bits"): BITS, ("topNext", "EmissionGateBar"): BITS,
        ("observed", "trading_price_bits"): BITS, ("observed", "root_prop_bits"): BITS,
        ("observed", "moving_price_bits"): SIGNED, ("observed", "balancer_weight_bits"): BITS,
        ("observed", "emission_share_bits"): BITS, ("observed", "gate_bits"): BITS,
        ("subnetNext", "SubnetMovingPrice"): SIGNED, ("subnetNext", "RootProp"): BITS,
    }
    assert schema["$defs"]["signedBits"]["pattern"] == "^(0|-?[1-9][0-9]*)$"
    assert schema["$defs"]["bits"]["pattern"] == "^(0|[1-9][0-9]*)$"


def synthetic(tmp_path):
    """The writer tests' snapshot, with alpha_held and alpha_burned from the chain's counters: sn4 = VALUES (a
    negative SubnetMovingPrice), sn7 P > A + Hd and sn8 P = A + Hd (undefined low_price, tao_locked and
    low_ratio_pct), sn9 AlphaAssets.AlphaBurned 150 above SubnetAlphaOut 100 (alpha_held -50: alpha_held_rao and the
    observed ratios made from it null). meta.choices holds all eight, as every run of the program writes them. Its
    JSON as a dict."""
    pool = {**VALUES, "SubnetTAO": 120 * RAO, "SubnetAlphaIn": 60 * RAO, "SubnetAlphaOut": 70 * RAO,
            "AlphaAssets.AlphaBurned": 10 * RAO}
    subnets = {4: VALUES, 7: {**pool, "SubnetProtocolAlpha": 121 * RAO}, 8: {**pool, "SubnetProtocolAlpha": 120 * RAO},
               9: {**VALUES, "SubnetAlphaOut": 100 * RAO, "AlphaAssets.AlphaBurned": 150 * RAO}}
    run = {**COUNTERS, "choices": choices.parse(COUNTERS["choices"]).as_meta()}
    writer.write(str(tmp_path), snapshot(subnets), run, 1_796_183_300.25)
    return json.loads((tmp_path / "dtaostats.json").read_text())


def check(tmp_path, capsys, doc, change=None):
    """check_schema --p2 on doc, after setting change = (dotted path, value): (exit code, its MISMATCH lines)."""
    if change:
        *parents, key = change[0].split(".")
        node = doc
        for name in parents:
            node = node[name]
        node[key] = change[1]
    path = tmp_path / "checked.json"
    path.write_text(json.dumps(doc))
    code = check_schema(["check_schema.py", "--p2", str(SCHEMA), str(path)])
    return code, [line for line in capsys.readouterr().out.splitlines() if line.startswith("MISMATCH")]


def test_undefined_ratios_a_negative_alpha_held_and_a_negative_moving_price_pass(tmp_path, capsys):
    """null in the observed ratios, the yields and alpha_held_rao, and a negative I96F32 moving price are valid."""
    doc = synthetic(tmp_path)
    assert doc["sn4"]["observed"]["moving_price_bits"] == "-1073741824"
    assert [doc[f"sn{n}"]["observed"]["low_ratio_pct"] for n in (7, 8)] == [None, None]
    assert [doc["sn9"]["observed"][key] for key in ("alpha_held_rao", "eq_price", "yield_per_day")] == [None] * 3
    assert check(tmp_path, capsys, doc) == (0, [])


def test_the_schema_lets_exactly_the_observed_keys_the_writer_can_leave_undefined_be_null():
    """eq_price, the three ratios and the four yields (numbers), and alpha_held_rao (a rao string); every other
    observed key the writer writes is never null (gate and gate_bits are left out instead)."""
    schema = json.loads(SCHEMA.read_text())
    observed = schema["$defs"]["observed"]["properties"]
    types = {key: [node["type"]] if isinstance(node.get("type"), str) else node.get("type", [])
             for key, node in observed.items()}
    nullable = {key for key, names in types.items() if "null" in names}
    assert nullable == {*NULLABLE, "alpha_held_rao"} and set(nullable) <= set(writer.OBSERVED_KEYS)
    assert observed["alpha_held_rao"]["type"] == ["string", "null"]
    assert observed["alpha_held_rao"]["pattern"] == schema["$defs"]["rao"]["pattern"] == RAO_PATTERN


@pytest.mark.parametrize("value, why", [(-50, "type integer, schema wants string|null"),
                                        ("-50000000000", f"value '-50000000000' does not match {RAO_PATTERN}"),
                                        ("050", f"value '050' does not match {RAO_PATTERN}")])
def test_alpha_held_rao_is_a_rao_string_or_null(tmp_path, capsys, value, why):
    where = "sn9.observed.alpha_held_rao"
    assert check(tmp_path, capsys, synthetic(tmp_path), (where, value)) == (1, [f"MISMATCH {where}: {why}"])


@pytest.mark.parametrize("value", ["-0", "01", "-01"])
def test_the_signed_bits_pattern_refuses_minus_zero_and_leading_zeros(tmp_path, capsys, value):
    where = "sn4.observed.moving_price_bits"
    assert check(tmp_path, capsys, synthetic(tmp_path), (where, value)) == (
        1, [f"MISMATCH {where}: value {value!r} does not match ^(0|-?[1-9][0-9]*)$"])


@pytest.mark.parametrize("where", ["emission_gate_bar_bits", "sn4.observed.trading_price_bits",
                                   "sn4.observed.root_prop_bits", "sn4.observed.balancer_weight_bits",
                                   "sn4.observed.emission_share_bits"])
def test_a_negative_value_fails_on_an_unsigned_bits_key(tmp_path, capsys, where):
    assert check(tmp_path, capsys, synthetic(tmp_path), (where, "-1")) == (
        1, [f"MISMATCH {where}: value '-1' does not match ^(0|[1-9][0-9]*)$"])


@pytest.mark.parametrize("key", NULLABLE)
def test_a_string_fails_on_the_nullable_ratios(tmp_path, capsys, key):
    where = f"sn7.observed.{key}"
    assert check(tmp_path, capsys, synthetic(tmp_path), (where, "0.5")) == (
        1, [f"MISMATCH {where}: type string, schema wants number|null"])
