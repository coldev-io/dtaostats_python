"""What a block file shows of the forecast (forecast.publish): the cold start horizon by horizon, a whole run swapped
in only once finished, nothing once stale, no cells on a row the run does not have; today's keys and columns under
the selling choices (forecast.legacy); the files and their schema; the saved run read back after a restart."""

import csv
import io
import json
import logging

import pytest

from dtaostats import reads, writer
from dtaostats.chain.forecast import SCENARIOS
from dtaostats.forecast import adapter, legacy, publish, state
from dtaostats.rpc import Client
from . import fake_forecast
from .check_schema import main as check_schema
from .fakes import FIXTURES, GOLDEN_SPACING, SELFCHECK_NETUID, WRITE_TIME, FakeClock, FakeNode

HORIZONS = (7200, 50400, 201600)
SCHEMA = FIXTURES.parents[1] / "schema" / "dtaostats.schema.json"


@pytest.fixture(scope="module")
def snap():
    node, clock = FakeNode(), FakeClock()
    client = Client("http://node.invalid", spacing=GOLDEN_SPACING, post=node, clock=clock, sleep=clock.sleep)
    return reads.snapshot(reads.fetch(client, node.head, (), SELFCHECK_NETUID))


def make_run(block, registered, reached=HORIZONS, scenarios=SCENARIOS, finished=True, horizons=HORIZONS):
    """A run from the stand-in forecast's numbers: each scenario in `scenarios` at each horizon in `reached`."""
    run = publish.Run(block=block, horizons=horizons, registered=dict(registered))
    for scenario in scenarios:
        for horizon in reached:
            publish.record_horizon(run, scenario, horizon,
                                   {n: fake_forecast.cells(scenario, horizon, n) for n in registered},
                                   fake_forecast.root_sell(scenario, horizon))
    run.yield_4w = {n: 2.0 + n / 100 for n in registered}
    run.labels = {"first_flush": "model: no recycle", "uncaptured": ["RecycleOrBurn"], "gamma": ["captured: empty map"],
                  "undefined": {}, "assumptions": ["a stand-in forecast"]}
    run.seconds, run.finished = 12.5, finished
    return run


REG = {1: 5, 2: 6}


def test_no_run_shows_nothing():
    view = publish.view(None, None, 100, HORIZONS)
    assert (view.run, view.age, view.complete, view.sim(1, 5), view.root_sell()) == (None, None, False, None, None)
    assert view.meta() == {"sim_s": 0.0, "horizons": list(HORIZONS), "sim_block": None, "sim_age_blocks": None,
                           "sim_labels": None}


def test_a_cold_start_shows_each_horizon_once_every_scenario_has_reached_it():
    current = make_run(100, REG, reached=(7200,), finished=False)
    publish.record_horizon(current, "none", 50400, {1: {}, 2: {}}, None)  # one scenario further: not shown yet
    view = publish.view(None, current, 150, HORIZONS)
    assert (view.run, view.shown, view.age, view.complete) == (current, (7200,), 50, False)
    assert view.sim(1, 5) == {s: {"7200": fake_forecast.cells(s, 7200, 1), "50400": None, "201600": None}
                              for s in SCENARIOS}
    assert view.root_sell() == fake_forecast.root_sell("root", 7200)
    assert publish.view(None, make_run(100, REG, reached=(), finished=False), 150, HORIZONS).run is None


def test_a_finished_run_is_shown_whole_until_the_next_one_finishes():
    old, new = make_run(100, REG), make_run(500, REG, finished=False)
    view = publish.view(old, new, 600, HORIZONS)
    assert (view.run, view.shown, view.age, view.complete) == (old, HORIZONS, 500, True)
    assert view.meta()["sim_block"] == 100
    new.finished = True
    assert publish.view(new, None, 600, HORIZONS).run is new


def test_a_run_older_than_21600_blocks_is_not_shown():
    old = make_run(100, REG)
    assert publish.view(old, None, 100 + 21_600, HORIZONS).run is old
    assert publish.view(old, None, 100 + 21_601, HORIZONS).run is None
    assert publish.view(old, None, 99, HORIZONS).run is None  # a run from after the file's block
    partial = make_run(200, REG, reached=(7200,), finished=False)
    assert publish.view(old, partial, 100 + 21_601, HORIZONS).run is partial  # stale: as a cold start


def test_a_run_with_other_horizons_is_not_shown():
    assert publish.view(make_run(100, REG), None, 100, (7200,)).run is None


def test_a_row_the_run_does_not_have_has_null_cells():
    view = publish.view(make_run(100, REG), None, 100, HORIZONS)
    empty = {s: dict.fromkeys(map(str, HORIZONS)) for s in SCENARIOS}
    assert view.sim(3, 5) == empty  # registered after the run's base block
    assert view.sim(1, 99) == empty  # registered again since
    assert view.legacy(1, 99, {}) == dict.fromkeys(legacy.KEYS)
    assert view.sim(1, 5)["root"]["7200"] == fake_forecast.cells("root", 7200, 1)


SIM = {s: {str(h): fake_forecast.cells(s, h, 1) for h in HORIZONS} for s in SCENARIOS}
NONE_NET = legacy.site_net(2.5, SIM["none"]["201600"]["price_drop_pct"])


@pytest.mark.parametrize("choices, drops, net, estimate", [
    ({}, "root", SIM["root"]["201600"]["net_yield_pct"], SIM["root_miner"]["201600"]["est_yield_pct"]),
    ({"ROOT_SELL": "all", "MINER_SELL": "all"}, "root", SIM["root"]["201600"]["net_yield_pct"],
     SIM["root_miner"]["201600"]["est_yield_pct"]),
    ({"ROOT_SELL": "all", "MINER_SELL": "none"}, "root", SIM["root"]["201600"]["net_yield_pct"],
     SIM["root"]["201600"]["net_yield_pct"]),
    ({"ROOT_SELL": "none", "MINER_SELL": "none"}, "none", NONE_NET, NONE_NET),
])
def test_todays_keys_follow_the_scenario_of_both_selling_choices(choices, drops, net, estimate):
    found = legacy.cells(SIM, 2.5, choices)
    assert found == {
        "yield_4wpct": estimate, "est_yield_per_4week%": estimate, "net_yield_per_4week%": net,
        "price_drop_one_day%": SIM[drops]["7200"]["price_drop_pct"],
        "price_drop_one_week%": SIM[drops]["50400"]["price_drop_pct"],
        "price_drop_four_weeks%": SIM[drops]["201600"]["price_drop_pct"]}
    # the three nets differ, so each case above tells them apart
    assert len({SIM["root"]["201600"]["net_yield_pct"], SIM["root_miner"]["201600"]["est_yield_pct"], NONE_NET}) == 3


def test_root_selling_none_with_miners_selling_all_is_refused():
    assert legacy.refused({"ROOT_SELL": "none", "MINER_SELL": "all"}) == (
        "ROOT_SELL=none with MINER_SELL=all has no forecast scenario; use all/all, all/none or none/none")
    assert legacy.refused({"ROOT_SELL": "none"}) is not None  # MINER_SELL's default is all
    for pair in ({}, {"MINER_SELL": "none"}, {"ROOT_SELL": "all", "MINER_SELL": "none"},
                 {"ROOT_SELL": "none", "MINER_SELL": "none"}):
        assert legacy.refused(pair) is None


def test_the_site_net_form_and_missing_horizons():
    assert legacy.site_net(10.0, 5.0) == pytest.approx(4.5)
    assert legacy.site_net(None, 5.0) is None and legacy.site_net(10.0, None) is None
    short = {s: {"7200": fake_forecast.cells(s, 7200, 1)} for s in SCENARIOS}  # HORIZONS=7200 only
    found = legacy.cells(short, 2.5, {})
    assert found["price_drop_one_day%"] == short["root"]["7200"]["price_drop_pct"]
    assert [found[k] for k in legacy.KEYS if k != "price_drop_one_day%"] == [None] * 5
    assert legacy.cells(None, 2.5, {}) == dict.fromkeys(legacy.KEYS)


def write(tmp_path, snap, view, choices=None):
    run = {"calls": 3, "requests": 14, "bytes_up": 1, "bytes_down": 2, "http_seconds": 0.0, "wall_seconds": 1.0,
           "selfcheck": {"netuid": 72, "ok": True, "mismatches": 0}, "sim": view,
           **({} if choices is None else {"choices": choices})}
    writer.write(str(tmp_path), snap, run, WRITE_TIME)
    doc = json.loads((tmp_path / "dtaostats.json").read_text())
    rows = {int(r["sn"]): r for r in csv.DictReader(io.StringIO((tmp_path / "dtaostats.csv").read_text()))}
    return doc, rows


def schema_check(tmp_path, capsys):
    capsys.readouterr()
    code = check_schema(["check_schema.py", "--p2", str(SCHEMA), str(tmp_path / "dtaostats.json")])
    return code, [line for line in capsys.readouterr().out.splitlines() if line.startswith("MISMATCH")]


def test_the_files_show_a_finished_run_and_pass_the_schema(tmp_path, snap, capsys):
    run = make_run(snap.block - 10, adapter.registered(snap))
    doc, rows = write(tmp_path, snap, publish.view(run, None, snap.block, HORIZONS))
    sn1 = doc["sn1"]
    assert sn1["sim"] == {s: {str(h): fake_forecast.cells(s, h, 1) for h in HORIZONS} for s in SCENARIOS}
    assert list(sn1)[-3:] == ["observed", "drain_note", "sim"]
    assert sn1["yield_4wpct"] == sn1["sim"]["root_miner"]["201600"]["est_yield_pct"]
    assert doc["totals"]["root_sell_tao_per_block"] == fake_forecast.root_sell("root", 7200)
    meta = doc["meta"]
    assert {k: meta[k] for k in ("sim_s", "horizons", "sim_block", "sim_age_blocks", "model_pending")} == {
        "sim_s": 12.5, "horizons": list(HORIZONS), "sim_block": snap.block - 10, "sim_age_blocks": 10,
        "model_pending": []}
    assert meta["sim_labels"]["uncaptured"] == ["RecycleOrBurn"]
    # the CSV's forecast columns: today's 4-decimal text of the JSON's numbers
    assert rows[1]["price_drop_one_week%"] == f'{sn1["sim"]["root"]["50400"]["price_drop_pct"]:.4f}'
    assert rows[1]["est_yield_per_4week%"] == f'{sn1["yield_4wpct"]:.4f}'
    assert rows[1]["net_yield_per_4week%"] == f'{sn1["sim"]["root"]["201600"]["net_yield_pct"]:.4f}'
    for row in rows.values():
        for column in (k for k in legacy.KEYS if k != "yield_4wpct"):
            whole, _, decimals = row[column].lstrip("-").partition(".")
            assert whole.isdigit() and len(decimals) == 4 and decimals.isdigit(), (row["sn"], column, row[column])
    assert schema_check(tmp_path, capsys) == (0, [])


def test_the_files_in_a_cold_start_list_sim_and_the_4_week_keys_as_pending(tmp_path, snap, capsys):
    run = make_run(snap.block, adapter.registered(snap), reached=(7200,), finished=False)
    doc, rows = write(tmp_path, snap, publish.view(None, run, snap.block, HORIZONS))
    assert doc["meta"]["model_pending"] == ["yield_4wpct", "sim"]
    assert doc["sn1"]["sim"]["root"]["50400"] is None and doc["sn1"]["yield_4wpct"] is None
    assert rows[1]["price_drop_one_day%"] != "" and rows[1]["price_drop_one_week%"] == ""
    assert schema_check(tmp_path, capsys) == (0, [])


def test_the_files_without_a_forecast_list_every_pending_key(tmp_path, snap, capsys):
    doc, rows = write(tmp_path, snap, publish.view(None, None, snap.block, HORIZONS))
    assert doc["meta"]["model_pending"] == ["yield_4wpct", "root_sell_tao_per_block", "sim"]
    assert "sim" not in doc["sn1"] and doc["meta"]["sim_block"] is None
    assert all(rows[1][k] == "" for k in legacy.KEYS if k != "yield_4wpct")
    assert schema_check(tmp_path, capsys) == (0, [])


def test_a_new_subnet_row_has_null_cells_and_the_schema_takes_them(tmp_path, snap, capsys):
    registered = adapter.registered(snap)
    del registered[1]
    doc, _ = write(tmp_path, snap, publish.view(make_run(snap.block, registered), None, snap.block, HORIZONS))
    assert doc["sn1"]["sim"] == {s: dict.fromkeys(map(str, HORIZONS)) for s in SCENARIOS}
    assert doc["meta"]["model_pending"] == ["yield_4wpct"]  # the run is whole; sn1's yield waits
    assert schema_check(tmp_path, capsys) == (0, [])


def test_the_selling_choices_reach_the_files(tmp_path, snap):
    run = make_run(snap.block, adapter.registered(snap))
    doc, rows = write(tmp_path, snap, publish.view(run, None, snap.block, HORIZONS),
                      {"ROOT_SELL": "none", "MINER_SELL": "none"})
    none_drop = doc["sn1"]["sim"]["none"]["201600"]["price_drop_pct"]
    assert doc["sn1"]["yield_4wpct"] == legacy.site_net(run.yield_4w[1], none_drop)
    assert rows[1]["price_drop_four_weeks%"] == f"{none_drop:.4f}"


def test_the_saved_run_reads_back_the_same_and_a_restart_shows_the_same_bytes(tmp_path, snap):
    run = make_run(snap.block - 5, adapter.registered(snap))
    state.save(str(tmp_path), run)
    loaded = state.load(str(tmp_path), HORIZONS)
    assert loaded == run
    first = write(tmp_path, snap, publish.view(run, None, snap.block, HORIZONS))
    assert write(tmp_path, snap, publish.view(loaded, None, snap.block, HORIZONS)) == first
    assert sorted(p.name for p in (tmp_path / "state").iterdir()) == ["forecast.json"]  # no temp file left


def test_a_saved_run_that_does_not_fit_is_not_used(tmp_path, caplog):
    caplog.set_level(logging.INFO)
    assert state.load(str(tmp_path), HORIZONS) is None  # none saved: no line
    state.save(str(tmp_path), make_run(100, REG))
    assert state.load(str(tmp_path), (7200,)) is None
    (tmp_path / "state" / "forecast.json").write_text("{not json")
    assert state.load(str(tmp_path), HORIZONS) is None
    lines = [(r.levelname, r.getMessage()) for r in caplog.records]
    assert lines[0] == ("INFO", "forecast state from block 100 has HORIZONS=7200,50400,201600, not 7200: not used")
    assert lines[1][0] == "WARNING" and "is not readable" in lines[1][1]


def test_the_state_round_trip_keeps_null_cells_and_int_keys():
    run = make_run(100, REG)
    run.cells["none"][7200][1] = {"alpha_yield_pct": None, "price_drop_pct": 1.0}
    back = publish.Run.from_json(json.loads(json.dumps(run.to_json())))
    assert back == run and set(back.cells["root"][7200]) == {1, 2}
    with pytest.raises(ValueError):
        publish.Run.from_json({**run.to_json(), "version": 2})
