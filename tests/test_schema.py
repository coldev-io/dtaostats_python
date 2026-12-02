"""SCHEMA r1c, the contract P1, P2 and P3 share (schema/dtaostats.schema.json, the same bytes in each repo),
checked by the team's stdlib checker (tests/check_schema.py, an unchanged copy)."""

import hashlib
from pathlib import Path

from .check_schema import main as check_schema
from .fakes import FIXTURES
from .test_main import golden_run

SCHEMA = Path(__file__).resolve().parents[1] / "schema" / "dtaostats.schema.json"
CHECKER = Path(__file__).with_name("check_schema.py")


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_the_schema_and_the_checker_are_the_r1c_files():
    assert sha256(SCHEMA).startswith("18f9fa36cb9f")
    assert sha256(CHECKER).startswith("80d858823058")


def test_the_golden_2_file_passes_in_p2_mode(tmp_path, capsys):
    """--p2: meta is required (Addendum C1); every key of all 128 rows is checked."""
    golden_run(tmp_path)
    assert check_schema(["check_schema.py", "--p2", str(SCHEMA), str(tmp_path / "dtaostats.json")]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[-3:] == ["mode   --p2 (meta required)", "block=9631888 subnets=128 keys=8192 mismatches=0", "PASS"]


def test_the_site_capture_of_golden_block_2_passes_in_schema_only_mode(capsys):
    """The site's own full file at 04:49:10Z (no meta, so schema-only mode): today's keys fit the schema."""
    capture = FIXTURES / "dtaostats-io-044910Z" / "dtaostats.json"
    assert check_schema(["check_schema.py", str(SCHEMA), str(capture)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[-3:] == ["mode   schema only (meta optional)", "block=9631888 subnets=128 keys=2050 mismatches=0",
                          "PASS"]
