"""What a block file shows of the forecast (forecast.publish): one finished run, whole, under the two named outputs
(miners_hold, miners_sell), never a run in progress, nothing once stale or made with other settings, null cells with
their reason on a row the run does not have; the CSV's sim columns, block and sim.run_id, the same data as the JSON;
meta.forecast and its run id; today's keys and columns from the same run (forecast.legacy); the files and their
schema; the saved run read back after a restart."""

import csv
import hashlib
import json
import logging
import re

import pytest

from dtaostats import reads, writer
from dtaostats.forecast import adapter, legacy, publish, state
from dtaostats.rpc import Client
from . import fake_forecast
from .check_schema import main as check_schema
from .fakes import FIXTURES, GOLDEN_SPACING, SELFCHECK_NETUID, WRITE_TIME, FakeClock, FakeNode

HORIZONS = (7200, 50400, 201600)
SCHEMA = FIXTURES.parents[1] / "schema" / "dtaostats.schema.json"
NAMES = ("miners_hold", "miners_sell")  # the spec's two outputs, in order
ENGINE = {"miners_hold": "root", "miners_sell": "root_miner"}  # the chain scenario each one is
LAST = {"miners_hold": "net_yield_pct", "miners_sell": "est_yield_pct"}  # each one's cell at the longest horizon


@pytest.fixture(scope="module")
def snap():
    node, clock = FakeNode(), FakeClock()
    client = Client("http://node.invalid", spacing=GOLDEN_SPACING, post=node, clock=clock, sleep=clock.sleep)
    return reads.snapshot(reads.fetch(client, node.head, (), SELFCHECK_NETUID))


def make_run(block, registered, scenarios=publish.SCENARIOS, finished=True, horizons=HORIZONS, step_k=1):
    """A run from the stand-in forecast's numbers: each scenario in `scenarios` at each horizon."""
    run = publish.Run(block=block, horizons=horizons, registered=dict(registered), step_k=step_k)
    for scenario in scenarios:
        for horizon in horizons:
            publish.record_horizon(run, scenario, horizon,
                                   {n: fake_forecast.cells(scenario, horizon, n) for n in registered},
                                   fake_forecast.root_sell(scenario, horizon))
    run.yield_4w = {n: 2.0 + n / 100 for n in registered}
    run.labels = {"first_flush": "model: no recycle", "uncaptured": ["RecycleOrBurn"], "gamma": ["captured: empty map"],
                  "undefined": {}, "assumptions": ["a stand-in forecast"]}
    run.seconds, run.finished = 12.5, finished
    return run


REG = {1: 5, 2: 6}


def expected_group(netuid, horizons=HORIZONS):
    """The row's sim group as the spec names it, from the stand-in forecast's own cells."""
    def cells(name, h):
        found = fake_forecast.cells(ENGINE[name], h, netuid)
        last = {LAST[name]: found.get(LAST[name])} if h == max(horizons) else {}
        return {"price_drop_pct": found["price_drop_pct"], "alpha_yield_pct": found["alpha_yield_pct"], **last}

    return {name: {str(h): cells(name, h) for h in horizons} for name in NAMES}


def test_no_run_shows_nothing():
    view = publish.view(None, 100, HORIZONS, 1800)
    assert (view.run, view.age, view.complete, view.sim(1, 5), view.root_sell()) == (None, None, False, None, None)
    assert (view.forecast(), view.run_id, view.undefined(1, 5), view.step_k) == (None, None, None, 1800)
    assert view.meta() == {"sim_s": 0.0, "horizons": list(HORIZONS), "sim_block": None, "sim_age_blocks": None,
                           "sim_labels": None}


def test_a_run_in_progress_is_never_shown():
    """No progressive horizons: a run every scenario has reached at every horizon but not finished shows nothing."""
    current = make_run(100, REG, finished=False)
    assert current.reached() == list(HORIZONS)
    assert publish.view(current, 150, HORIZONS).run is None


def test_a_finished_run_is_shown_whole_under_the_two_named_outputs():
    run = make_run(100, REG)
    view = publish.view(run, 600, HORIZONS)
    assert (view.run, view.age, view.complete) == (run, 500, True)
    assert view.sim(1, 5) == expected_group(1)
    assert list(view.sim(1, 5)) == list(NAMES) and view.undefined(1, 5) == []
    assert view.root_sell() == fake_forecast.root_sell("root", 7200)


def test_a_run_older_than_21600_blocks_or_after_the_block_is_not_shown():
    old = make_run(100, REG)
    assert publish.view(old, 100 + 21_600, HORIZONS).run is old
    assert publish.view(old, 100 + 21_601, HORIZONS).run is None
    assert publish.view(old, 99, HORIZONS).run is None  # a run from after the file's block


def test_a_run_with_other_horizons_or_another_step_is_not_shown():
    assert publish.view(make_run(100, REG), 100, (7200,)).run is None
    assert publish.view(make_run(100, REG, step_k=1), 100, HORIZONS, 1800).run is None
    assert publish.view(make_run(100, REG, step_k=1800), 100, HORIZONS, 1800).run is not None


def test_a_row_the_run_does_not_have_has_null_cells_and_names_why():
    view = publish.view(make_run(100, REG), 100, HORIZONS)
    empty = {name: {str(h): {cell: None for cell in publish.cell_names(name, h, HORIZONS)} for h in HORIZONS}
             for name in NAMES}
    assert view.sim(3, 5) == empty == view.sim(1, 99)  # registered after the run's base block / registered again
    assert view.undefined(1, 99) == ["not in the forecast run from block 100: registered after it, or again since"]
    assert view.legacy(1, 99, {}) == dict.fromkeys(legacy.KEYS)
    started_later = make_run(100, REG)
    started_later.registered[3] = 7  # registered at the base block, but the run has no cells for it
    assert publish.view(started_later, 100, HORIZONS).undefined(3, 7) == [
        "not in the forecast run from block 100: not started at it"]


def test_an_undefined_cell_is_null_and_the_row_names_the_forecasts_reason():
    run = make_run(100, REG)
    for scenario in publish.SCENARIOS:
        for horizon in HORIZONS:
            run.cells[scenario][horizon][2] = {**run.cells[scenario][horizon][2], "alpha_yield_pct": None}
    run.labels["undefined"] = {"2": ["S0 <= 0"]}
    view = publish.view(run, 100, HORIZONS)
    assert all(view.sim(2, 6)[name][str(h)]["alpha_yield_pct"] is None for name in NAMES for h in HORIZONS)
    assert view.undefined(2, 6) == ["S0 <= 0"] and view.undefined(1, 5) == []


def test_the_run_id_is_the_base_block_the_step_and_12_hex_digits_of_the_outputs():
    tag = hashlib.sha256("miners_hold,miners_sell".encode()).hexdigest()[:12]
    assert publish.run_id(9_631_888, 1800) == f"9631888-1800-{tag}"
    assert publish.run_id(9_631_888, 1) == f"9631888-1-{tag}"
    assert re.fullmatch(r"[0-9]+-[0-9]+-[0-9a-f]{12}", publish.run_id(5, 7))
    assert publish.view(make_run(100, REG, step_k=7), 100, HORIZONS, 7).run_id == f"100-7-{tag}"


@pytest.mark.parametrize("step_k, mode", [(1, "exact"), (1800, "fast")])
def test_meta_forecast_names_the_run(step_k, mode):
    view = publish.view(make_run(100, REG, step_k=step_k), 130, HORIZONS, step_k)
    assert view.forecast() == {"run_id": publish.run_id(100, step_k), "base_block": 100, "step_k": step_k,
                               "mode": mode, "seconds": 12.5, "scenarios": list(NAMES), "horizons": list(HORIZONS)}


@pytest.mark.parametrize("horizons", [HORIZONS, (7200,), (100, 200, 300, 400)])
def test_the_sim_columns_are_output_by_horizon_by_cell_then_the_two_last_cells(horizons):
    """Computed from the spec's rule, not typed: (miners_hold, miners_sell) x horizon ascending x (price_drop_pct,
    alpha_yield_pct), then miners_hold's net_yield_pct and miners_sell's est_yield_pct at the longest horizon."""
    wanted = [f"sim.{name}.{h}.{cell}" for name in NAMES for h in sorted(horizons)
              for cell in ("price_drop_pct", "alpha_yield_pct")]
    wanted += [f"sim.{name}.{max(horizons)}.{LAST[name]}" for name in NAMES]
    assert publish.columns(horizons) == wanted
    assert len(wanted) == len(NAMES) * len(horizons) * 2 + len(NAMES)
    if horizons == HORIZONS:
        assert len(publish.columns(horizons)) == 14  # the spec's count for 3 horizons


def test_todays_keys_come_from_the_same_run_by_miner_sell():
    group = expected_group(1)
    hold, sell = group["miners_hold"]["201600"], group["miners_sell"]["201600"]
    drops = {"price_drop_one_day%": group["miners_hold"]["7200"]["price_drop_pct"],
             "price_drop_one_week%": group["miners_hold"]["50400"]["price_drop_pct"],
             "price_drop_four_weeks%": hold["price_drop_pct"], "net_yield_per_4week%": hold["net_yield_pct"]}
    for choices in ({}, {"MINER_SELL": "all"}, {"ROOT_SELL": "all", "MINER_SELL": "all"}):
        assert legacy.cells(group, choices) == {**drops, "yield_4wpct": sell["est_yield_pct"],
                                                "est_yield_per_4week%": sell["est_yield_pct"]}
    for choices in ({"MINER_SELL": "none"}, {"ROOT_SELL": "all", "MINER_SELL": "none"}):
        assert legacy.cells(group, choices) == {**drops, "yield_4wpct": hold["net_yield_pct"],
                                                "est_yield_per_4week%": hold["net_yield_pct"]}
    assert hold["net_yield_pct"] != sell["est_yield_pct"]  # so the cases above tell them apart
    assert legacy.cells(None, {}) == dict.fromkeys(legacy.KEYS)


def test_root_selling_none_with_miners_selling_all_is_refused():
    assert legacy.refused({"ROOT_SELL": "none", "MINER_SELL": "all"}) == (
        "ROOT_SELL=none is not supported: this release runs no scenario where root keeps its alpha; use ROOT_SELL=all")
    assert legacy.refused({"ROOT_SELL": "none"}) is not None  # MINER_SELL's default is all
    for pair in ({}, {"MINER_SELL": "none"}, {"ROOT_SELL": "all", "MINER_SELL": "none"},
                 {"ROOT_SELL": "all", "MINER_SELL": "all"}):
        assert legacy.refused(pair) is None


def test_root_selling_none_with_miners_selling_none_is_refused_too():
    """No scenario of this release keeps root's alpha, so ROOT_SELL=none is refused whatever MINER_SELL is."""
    assert legacy.refused({"ROOT_SELL": "none", "MINER_SELL": "none"}) == (
        "ROOT_SELL=none is not supported: this release runs no scenario where root keeps its alpha; use ROOT_SELL=all")


def test_a_horizon_left_out_leaves_its_column_empty():
    short = expected_group(1, (7200,))
    found = legacy.cells(short, {})
    assert found["price_drop_one_day%"] == short["miners_hold"]["7200"]["price_drop_pct"]
    assert [found[k] for k in legacy.KEYS if k != "price_drop_one_day%"] == [None] * 5


def write(tmp_path, snap, view, choices=None):
    run = {"calls": 3, "requests": 14, "bytes_up": 1, "bytes_down": 2, "http_seconds": 0.0, "wall_seconds": 1.0,
           "selfcheck": {"netuid": 72, "ok": True, "mismatches": 0}, "sim": view,
           **({} if choices is None else {"choices": choices})}
    writer.write(str(tmp_path), snap, run, WRITE_TIME)
    doc = json.loads((tmp_path / "dtaostats.json").read_text())
    with open(tmp_path / "dtaostats.csv", newline="") as f:
        table = list(csv.reader(f))
    rows = {int(row[0]): dict(zip(table[0], row)) for row in table[1:]}
    return doc, rows, table[0]


def schema_check(tmp_path, capsys):
    capsys.readouterr()
    code = check_schema(["check_schema.py", "--p2", str(SCHEMA), str(tmp_path / "dtaostats.json")])
    return code, [line for line in capsys.readouterr().out.splitlines() if line.startswith("MISMATCH")]


def dig(row, path):
    for key in path:
        row = row[key]
    return row


def test_the_csv_carries_every_sim_cell_of_the_json_block_and_run_id_in_every_row(tmp_path, snap, capsys):
    """The 14 sim columns right after trading_price, then block and sim.run_id, then the observed columns and
    drain_note; every sim cell of every row is the JSON's number in Python's shortest round-trip text, and an empty
    cell is a JSON null (sn1 is not in the run here: all its cells are null)."""
    registered = adapter.registered(snap)
    del registered[1]
    run = make_run(snap.block - 10, registered, step_k=1800)
    doc, rows, header = write(tmp_path, snap, publish.view(run, snap.block, HORIZONS, 1800))
    sim_columns = publish.columns(HORIZONS)
    at = header.index("trading_price") + 1
    assert header[:at] == [*writer.LEGACY_COLUMNS, "trading_price"] and at == 49
    assert header[at:at + len(sim_columns)] == sim_columns
    assert header[at + len(sim_columns):at + len(sim_columns) + 2] == ["block", "sim.run_id"]
    assert all(c.startswith("observed.") for c in header[at + len(sim_columns) + 2:-1]) and header[-1] == "drain_note"
    run_id = doc["meta"]["forecast"]["run_id"]
    assert run_id == publish.run_id(snap.block - 10, 1800)
    assert len(rows) == len([key for key in doc if key.startswith("sn")]) == 128
    checked = nulls = 0
    for netuid, row in rows.items():
        assert (row["block"], row["sim.run_id"]) == (str(doc["block"]), run_id)
        for column in sim_columns:
            value = dig(doc[f"sn{netuid}"], column.split("."))
            assert row[column] == ("" if value is None else repr(value)), (netuid, column)
            assert value is None or float(row[column]) == value
            checked += 1
            nulls += value is None
    assert checked == 128 * len(sim_columns) and nulls == len(sim_columns)  # sn1's, and only sn1's
    assert doc["sn1"]["sim_undefined"] == [
        f"not in the forecast run from block {snap.block - 10}: registered after it, or again since"]
    assert all(doc[f"sn{n}"]["sim_undefined"] == [] for n in rows if n != 1)
    assert schema_check(tmp_path, capsys) == (0, [])


def test_the_files_show_a_finished_run_and_pass_the_schema(tmp_path, snap, capsys):
    run = make_run(snap.block - 10, adapter.registered(snap))
    doc, rows, _ = write(tmp_path, snap, publish.view(run, snap.block, HORIZONS))
    sn1 = doc["sn1"]
    assert sn1["sim"] == expected_group(1)
    assert list(sn1)[-4:] == ["observed", "drain_note", "sim", "sim_undefined"]
    assert sn1["yield_4wpct"] == sn1["sim"]["miners_sell"]["201600"]["est_yield_pct"]
    assert doc["totals"]["root_sell_tao_per_block"] == fake_forecast.root_sell("root", 7200)
    meta = doc["meta"]
    assert {k: meta[k] for k in ("sim_s", "horizons", "sim_block", "sim_age_blocks", "model_pending", "step")} == {
        "sim_s": 12.5, "horizons": list(HORIZONS), "sim_block": snap.block - 10, "sim_age_blocks": 10,
        "model_pending": [], "step": 1}
    assert meta["forecast"]["run_id"] == publish.run_id(snap.block - 10, 1)
    assert meta["sim_labels"]["uncaptured"] == ["RecycleOrBurn"]
    # today's forecast columns: today's 4-decimal text of the JSON's numbers, from the same run
    assert rows[1]["price_drop_one_week%"] == f'{sn1["sim"]["miners_hold"]["50400"]["price_drop_pct"]:.4f}'
    assert rows[1]["est_yield_per_4week%"] == f'{sn1["yield_4wpct"]:.4f}'
    assert rows[1]["net_yield_per_4week%"] == f'{sn1["sim"]["miners_hold"]["201600"]["net_yield_pct"]:.4f}'
    for row in rows.values():
        for column in (k for k in legacy.KEYS if k != "yield_4wpct"):
            whole, _, decimals = row[column].lstrip("-").partition(".")
            assert whole.isdigit() and len(decimals) == 4 and decimals.isdigit(), (row["sn"], column, row[column])
    assert schema_check(tmp_path, capsys) == (0, [])


def test_the_files_without_a_forecast_list_every_pending_key(tmp_path, snap, capsys):
    doc, rows, header = write(tmp_path, snap, publish.view(None, snap.block, HORIZONS))
    assert doc["meta"]["model_pending"] == ["yield_4wpct", "root_sell_tao_per_block", "sim"]
    assert "sim" not in doc["sn1"] and "sim_undefined" not in doc["sn1"] and doc["meta"]["forecast"] is None
    assert all(rows[1][k] == "" for k in legacy.KEYS if k != "yield_4wpct")
    assert all(row[c] == "" for row in rows.values() for c in [*publish.columns(HORIZONS), "sim.run_id"])
    assert all(row["block"] == str(snap.block) for row in rows.values())
    assert schema_check(tmp_path, capsys) == (0, [])


def test_a_new_subnet_row_has_null_cells_and_the_schema_takes_them(tmp_path, snap, capsys):
    registered = adapter.registered(snap)
    del registered[1]
    doc, _, _ = write(tmp_path, snap, publish.view(make_run(snap.block, registered), snap.block, HORIZONS))
    assert all(v is None for by_h in doc["sn1"]["sim"].values() for cells in by_h.values() for v in cells.values())
    assert doc["meta"]["model_pending"] == ["yield_4wpct"]  # the run is whole; sn1's yield has none
    assert schema_check(tmp_path, capsys) == (0, [])


def test_miners_holding_reaches_the_files(tmp_path, snap):
    run = make_run(snap.block, adapter.registered(snap))
    doc, rows, _ = write(tmp_path, snap, publish.view(run, snap.block, HORIZONS),
                         {"ROOT_SELL": "all", "MINER_SELL": "none"})
    net = doc["sn1"]["sim"]["miners_hold"]["201600"]["net_yield_pct"]
    assert doc["sn1"]["yield_4wpct"] == net != doc["sn1"]["sim"]["miners_sell"]["201600"]["est_yield_pct"]
    assert rows[1]["est_yield_per_4week%"] == rows[1]["net_yield_per_4week%"] == f"{net:.4f}"


def test_the_saved_run_reads_back_the_same_and_a_restart_shows_the_same_bytes(tmp_path, snap):
    run = make_run(snap.block - 5, adapter.registered(snap), step_k=1800)
    state.save(str(tmp_path), run)
    loaded = state.load(str(tmp_path), HORIZONS, 1800)
    assert loaded == run
    first = write(tmp_path, snap, publish.view(run, snap.block, HORIZONS, 1800))
    assert write(tmp_path, snap, publish.view(loaded, snap.block, HORIZONS, 1800)) == first
    assert sorted(p.name for p in (tmp_path / "state").iterdir()) == ["forecast.json"]  # no temp file left


def test_a_saved_run_that_does_not_fit_is_not_used(tmp_path, caplog):
    caplog.set_level(logging.INFO)
    assert state.load(str(tmp_path), HORIZONS) is None  # none saved: no line
    state.save(str(tmp_path), make_run(100, REG))
    assert state.load(str(tmp_path), (7200,)) is None
    assert state.load(str(tmp_path), HORIZONS, 1800) is None
    (tmp_path / "state" / "forecast.json").write_text("{not json")
    assert state.load(str(tmp_path), HORIZONS) is None
    lines = [(r.levelname, r.getMessage()) for r in caplog.records]
    assert lines[0] == ("INFO", "forecast state from block 100 has HORIZONS=7200,50400,201600, not 7200: not used")
    assert lines[1] == ("INFO", "forecast state from block 100 has FORECAST_STEP=1, not 1800: not used")
    assert lines[2][0] == "WARNING" and "is not readable" in lines[2][1]


def test_the_state_round_trip_keeps_null_cells_int_keys_and_the_step():
    run = make_run(100, REG, step_k=1800)
    run.cells["root"][7200][1] = {"alpha_yield_pct": None, "price_drop_pct": 1.0}
    back = publish.Run.from_json(json.loads(json.dumps(run.to_json())))
    assert back == run and set(back.cells["root"][7200]) == {1, 2} and back.step_k == 1800
    with pytest.raises(ValueError):
        publish.Run.from_json({**run.to_json(), "version": 1})  # a state from before the step: not read
