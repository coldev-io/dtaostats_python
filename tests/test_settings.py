"""HORIZON_DAYS and ROOT_SELLING: parsing, column names, and what each setting changes."""

import asyncio
import csv
import io
import json
from pathlib import Path

import pytest

import dtaostats.__main__ as main
from dtaostats.metrics import compute, drop_column
from dtaostats.model import decode
from dtaostats.output import CSV_COLUMNS, csv_columns, to_csv, to_json

from conftest import fake_drops

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def snap():
    return decode(json.loads((FIX / "snapshot_9632198.json").read_text()))


@pytest.fixture(scope="module")
def default(snap):
    return compute(snap, drops=fake_drops(snap, (1, 7, 28)))


def table(rows, days=(1, 7, 28)):
    return {r["sn"]: r for r in csv.DictReader(io.StringIO(to_csv(rows, days)))}


# --- parsing -------------------------------------------------------------------------------

def test_horizon_days_parse():
    assert main.parse_horizon_days("1,7,28") == (1, 7, 28)
    assert main.parse_horizon_days(" 3, 14 ") == (3, 14)
    assert main.parse_horizon_days("90") == (90,)


@pytest.mark.parametrize("text", ["", "1,,7", "1.5", "a", "0,7", "-1", "366", "7,1", "1,7,7"])
def test_horizon_days_rejected(text):
    with pytest.raises(ValueError, match="HORIZON_DAYS"):
        main.parse_horizon_days(text)


def test_root_selling_parse():
    assert main.parse_root_selling("chain") == "chain"
    assert main.parse_root_selling("none") == "none"
    for bad in ("", "Chain", "always"):
        with pytest.raises(ValueError, match="ROOT_SELLING"):
            main.parse_root_selling(bad)


def test_compute_rejects_an_unknown_root_selling(snap):
    with pytest.raises(ValueError, match="root_selling"):
        compute(snap, root_selling="sometimes")


# --- horizons ------------------------------------------------------------------------------

def test_column_names():
    assert csv_columns() == CSV_COLUMNS
    assert [drop_column(d) for d in (1, 7, 28)] == [
        "price_drop_one_day%", "price_drop_one_week%", "price_drop_four_weeks%"]
    assert drop_column(14) == "price_drop_14d%"
    cols = csv_columns((1, 14, 90))
    at = CSV_COLUMNS.index("price_drop_one_day%")
    assert cols[at:at + 3] == ["price_drop_one_day%", "price_drop_14d%", "price_drop_90d%"]
    assert cols[at + 3] == "net_yield_per_4week%" and len(cols) == 48
    assert len(csv_columns((7,))) == 46


def test_non_default_horizons(snap, default):
    days = (1, 14, 90)
    rows, totals = compute(snap, horizon_days=days, drops=fake_drops(snap, (1, 14, 28, 90)))
    ours, base = table(rows, days), table(default[0])
    assert list(ours) == list(base)
    for sn, row in ours.items():
        # Same 1-day drop; the 4-week yields still use 28 days, so they do not move.
        for c in ("price_drop_one_day%", "net_yield_per_4week%", "est_yield_per_4week%"):
            assert row[c] == base[sn][c], (sn, c)
        assert len(row["price_drop_90d%"].split(".")[1]) == 4
    # The columns are in the order of the days.
    d = [float(ours["86"][drop_column(x)]) for x in days]
    assert 0 < d[0] < d[1] < float(base["86"]["price_drop_four_weeks%"]) < d[2]
    assert totals.root_selling == default[1].root_selling


def test_horizons_without_28_days_keep_the_4_week_yields(snap, default):
    rows, _ = compute(snap, horizon_days=(7,), drops=fake_drops(snap, (7, 28)))
    ours, base = table(rows, (7,)), table(default[0])
    for sn, row in ours.items():
        assert "price_drop_four_weeks%" not in row
        for c in ("price_drop_one_week%", "net_yield_per_4week%", "est_yield_per_4week%"):
            assert row[c] == base[sn][c], (sn, c)


# --- root selling --------------------------------------------------------------------------

def test_root_selling_chain_is_the_default(snap, default):
    rows, totals = compute(snap, root_selling="chain", drops=fake_drops(snap, (1, 7, 28)))
    assert to_csv(rows) == to_csv(default[0]) and totals == default[1]
    assert totals.root_sells  # Σ EMA prices > 1 at this block


@pytest.mark.parametrize(("mode", "sells"), [("chain", True), ("none", False)])
def test_root_selling_reaches_the_simulation(monkeypatch, snap, mode, sells):
    seen = []

    def price_drops(snap_, netuids, root_sells, days):
        seen.append((root_sells, days))
        return fake_drops(snap_, days, root_sells)

    monkeypatch.setattr("dtaostats.metrics.price_drops", price_drops)
    compute(snap, root_selling=mode)
    assert seen == [(sells, (1, 7, 28))]


def test_root_selling_none(snap, default):
    rows, totals = compute(snap, root_selling="none", drops=fake_drops(snap, (1, 7, 28), False))
    ours, base = table(rows), table(default[0])
    assert not totals.root_sells and totals.root_selling == 0
    assert totals.emission == default[1].emission and totals.burned_as_alpha == default[1].burned_as_alpha
    # Columns that do not depend on the simulation are unchanged.
    for c in ("price", "tao_in", "yield_per_4week%", "miner_burn", "abought"):
        assert all(ours[sn][c] == base[sn][c] for sn in ours), c


def test_missing_drops_leave_their_cells_empty(snap):
    rows, _ = compute(snap, drops={})
    row = table(rows)["86"]
    for c in ("price_drop_one_day%", "price_drop_four_weeks%", "net_yield_per_4week%", "est_yield_per_4week%"):
        assert row[c] == "", c
    assert row["price"] != ""


def test_json_records_the_settings(snap, default):
    rows, totals = default
    settings = {"horizon_days": [1, 7, 28], "root_selling": "chain"}
    doc = json.loads(to_json(snap.block, snap.time, rows, totals, settings=settings))
    assert doc["settings"] == settings
    assert "settings" not in json.loads(to_json(snap.block, snap.time, rows, totals))


@pytest.mark.parametrize(("mode", "shown"), [("chain", "true"), ("none", "false")])
def test_run_line_shows_the_effective_root_selling(monkeypatch, tmp_path, caplog, mode, shown):
    raw = json.loads((FIX / "snapshot_9632198.json").read_text())

    class Reader:
        url = "wss://node.example.com"

        async def snapshot(self, block, block_hash=None, roots=True):
            return raw

    monkeypatch.setattr(main, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(main, "ROOT_SELLING", mode)
    monkeypatch.setattr(main, "price_drops", lambda snap, netuids, sells, days: fake_drops(snap, days, sells))
    with caplog.at_level("INFO", logger="dtaostats"):
        asyncio.run(main.run_once(Reader(), None, None))
    assert f"root_sells={shown} " in caplog.text
    doc = json.loads((tmp_path / "dtaostats.json").read_text())
    assert doc["settings"] == {"horizon_days": [1, 7, 28], "root_selling": mode}
    assert doc["horizons"]["1d"] == {"days": 1, "miners_sell": False, "from_block": 9_632_198,
                                     "run_s": doc["horizons"]["1d"]["run_s"]}
    assert doc["horizons"]["28d_miners_sell"]["miners_sell"] is True


def test_a_busy_horizon_skips_the_root_queue_and_starts_nothing(monkeypatch, tmp_path):
    """While a price-drop run is going, blocks are read without the root queue, and no run
    starts from such a block."""
    raw = json.loads((FIX / "snapshot_9632198.json").read_text())
    asked = []

    class Reader:
        url = "wss://node.example.com"

        async def snapshot(self, block, block_hash=None, roots=True):
            asked.append(roots)
            return raw

    class Busy(main.Horizons):
        def idle(self):
            return False

    horizons = Busy()
    monkeypatch.setattr(main, "OUTPUT_DIR", tmp_path)
    asyncio.run(main.run_once(Reader(), None, None, horizons=horizons))
    assert asked == [False] and horizons.jobs is None and horizons.pool is None
    doc = json.loads((tmp_path / "dtaostats.json").read_text())
    assert doc["horizons"]["1d"]["from_block"] is None
