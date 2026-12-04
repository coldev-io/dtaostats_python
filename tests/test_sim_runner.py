"""The forecast runs in child processes beside the block loop (forecast.runner): each run's two scenarios at most
SIM_WORKERS at a time, each horizon reported as reached, one INFO line at the start and one at the finish, a failed or
dead child ends the run, a stop ends every child, FORECAST_STEP reaches the forecast only when it is not 1, a cold
start writes no file before its first run has finished, and a restart reads the last finished run back. The stand-in
forecasts are tests/fake_forecast.py; one real run is the chain forecast on golden block 2 over 2 and 4 blocks. Every
wait here is bounded (WAIT_SECONDS), so a fault fails a test, never hangs it."""

import csv
import functools
import io
import json
import logging
import threading
import time

import pytest

from dtaostats import choices, config, fields, main, reads
from dtaostats.chain import forecast as chain
from dtaostats.chain.forecast import forecast
from dtaostats.forecast import adapter, publish, runner
from dtaostats.rpc import Client
from . import fake_forecast
from .check_schema import main as check_schema
from .fakes import BLOCK, FIXTURES, GOLDEN_SPACING, SELFCHECK_NETUID, WRITE_TIME, FakeClock, FakeNode
from .test_loop import MovingNode, Waits, block_files, tree
from .test_sim_publish import expected_group

WAIT_SECONDS = 60.0
SCENARIOS = publish.SCENARIOS  # the default path's two: root (miners_hold), root_miner (miners_sell)
DEFAULT_HORIZONS = publish.DEFAULT_HORIZONS
SCHEMA = FIXTURES.parents[1] / "schema" / "dtaostats.schema.json"


def row(added=True, first=1, subtoken=True):
    return {"SubtensorModule.NetworksAdded": added, "SubtensorModule.FirstEmissionBlockNumber": first,
            "SubtensorModule.SubtokenEnabled": subtoken}


PARENT = {"number": 100, "hash": "0x" + "00" * 32, "globals": {},
          "subnets": {"0": row(), "1": row(), "2": row(), "3": row(first=None, subtoken=False)}}
REGISTERED = {1: 5, 2: 6, 3: 7}


def until(done, step=lambda: None, seconds=WAIT_SECONDS):
    """Call step() until done() is true; fail after `seconds`."""
    deadline = time.monotonic() + seconds
    while True:
        step()
        if done():
            return
        if time.monotonic() > deadline:
            pytest.fail(f"not done within {seconds} s")
        time.sleep(0.02)


def finish(run_er):
    """Poll the runner until its run finishes; that run."""
    found = []
    until(lambda: found, lambda: found.extend(r for r in [run_er.poll()] if r is not None))
    return found[0]


def messages(caplog, level=logging.INFO):
    return [r.getMessage() for r in caplog.records if r.levelno == level and r.getMessage().startswith("forecast")]


def test_a_run_reports_every_horizon_and_finishes(caplog):
    caplog.set_level(logging.INFO)
    run_er = runner.Runner((1, 2, 3), 3, fake_forecast.fast)
    run_er.start(PARENT, REGISTERED)
    assert len(run_er.procs) == len(SCENARIOS) and not run_er.ready
    run = finish(run_er)
    assert run.finished and run.block == 100 and run.reached() == [1, 2, 3]
    assert run.cells == {s: {h: {n: fake_forecast.cells(s, h, n) for n in (1, 2)} for h in (1, 2, 3)}
                         for s in SCENARIOS}
    assert run.root_sell == {h: fake_forecast.root_sell("root", h) for h in (1, 2, 3)}
    assert run.yield_4w == {1: 2.01, 2: 2.02}
    assert run.labels["uncaptured"] == ["RecycleOrBurn"] and run.labels["assumptions"] == ["a stand-in forecast"]
    assert run_er.ready and run_er.procs == {} and run_er.run is None
    info = messages(caplog)
    assert info[0] == "forecast start block=100 scenarios=root,root_miner workers=3 horizons=1,2,3 step=1"
    assert info[1].startswith("forecast done block=100 scenarios=root,root_miner s=") and len(info) == 2
    assert "none" not in run.cells  # the chain's third scenario is not on the default path


@pytest.mark.parametrize("step_k, seen", [(1, "kwargs []"), (1800, "kwargs [('step_k', 1800)]")])
def test_forecast_step_reaches_the_forecast_only_when_it_is_not_1(step_k, seen):
    assert runner.step_arguments(step_k) == ({} if step_k == 1 else {"step_k": step_k})
    run_er = runner.Runner((1, 2), 2, fake_forecast.stepped, step_k=step_k)
    run_er.start(PARENT, REGISTERED)
    run = finish(run_er)
    assert run.labels["assumptions"] == [seen] and run.step_k == step_k


class Seen(Exception):
    """run_scenario was called: the stand-in ends the forecast there."""


def test_chain_run_hands_step_k_to_run_scenario_only_when_it_is_not_1(monkeypatch):
    calls = []

    def recorder(parent, scenario, horizons, **kwargs):
        calls.append(kwargs)
        raise Seen

    monkeypatch.setattr(chain, "run_scenario", recorder)
    for step_k in (1, 1800):
        with pytest.raises(Seen):
            runner.chain_run({}, "root", (1,), step_k=step_k)
    assert "step_k" not in calls[0] and calls[1]["step_k"] == 1800
    assert chain.run_scenario is recorder  # put back after the stepped call


def test_an_engine_whose_run_scenario_has_no_step_k_fails_a_stepped_run_naming_it(monkeypatch):
    def today(parent, scenario, horizons, *, pot_free=None, epoch_outcomes=None, gamma_arrears=None,
              label_undefined=False, opening_escrow=None, checkpoint=None):  # run_scenario's keywords at 34caebd
        raise Seen

    monkeypatch.setattr(chain, "run_scenario", today)
    with pytest.raises(Seen):
        runner.chain_run({}, "root", (1,), step_k=1)
    with pytest.raises(TypeError, match="step_k"):
        runner.chain_run({}, "root", (1,), step_k=1800)


@pytest.mark.parametrize("workers", [1, 2, 3])
def test_sim_workers_bounds_the_children(workers):
    run_er = runner.Runner((1, 2), workers, fake_forecast.fast)
    run_er.start(PARENT, REGISTERED)
    most = []
    until(lambda: run_er.run is None,
          lambda: (most.append(len(run_er.procs)), run_er.poll(), most.append(len(run_er.procs))))
    assert max(most) == min(workers, len(SCENARIOS))


def test_a_cold_start_reports_a_horizon_once_every_scenario_reached_it(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    (tmp_path / "1").touch()
    run_er = runner.Runner((1, 2), 3, functools.partial(fake_forecast.gated, gate=str(tmp_path)))
    run_er.start(PARENT, REGISTERED)
    until(lambda: run_er.run.reached() == [1], run_er.poll)
    time.sleep(0.3)
    assert run_er.poll() is None and run_er.run.reached() == [1] and len(run_er.procs) == len(SCENARIOS)
    assert messages(caplog, logging.DEBUG)[0].startswith("forecast block=100 horizon=1 every scenario reached s=")
    (tmp_path / "2").touch()
    assert finish(run_er).reached() == [1, 2]


@pytest.mark.parametrize("stand_in, why", [
    (fake_forecast.failing, "ArithmeticError: a stand-in fault in "),
    (fake_forecast.crashing, "its process ended (exit code 3) with no result"),
])
def test_a_failed_scenario_ends_the_run_and_the_next_one_waits(caplog, stand_in, why):
    now = [0.0]
    run_er = runner.Runner((1, 2), 3, stand_in, clock=lambda: now[0])
    procs = []
    run_er.start(PARENT, REGISTERED)
    procs.extend(run_er.procs.values())
    until(lambda: run_er.run is None, run_er.poll)
    (line,) = messages(caplog, logging.ERROR)
    assert line.startswith("forecast failed block=100 after 0.0 s: ") and why in line
    assert line.endswith("; the last finished forecast stays; next run in 300 s")
    assert not any(proc.is_alive() for proc in procs)
    assert not run_er.ready
    now[0] = 299.9
    assert not run_er.ready
    now[0] = 300.0
    assert run_er.ready


def test_stop_ends_every_child(tmp_path):
    run_er = runner.Runner((1, 2), 3, functools.partial(fake_forecast.gated, gate=str(tmp_path)))
    run_er.start(PARENT, REGISTERED)
    procs = list(run_er.procs.values())
    run_er.stop()
    assert not any(proc.is_alive() for proc in procs) and run_er.run is None and run_er.ready


def settings(out_dir, horizons=(1, 2), workers=3, step=1):
    return config.Config(node_url="http://node.invalid", request_spacing=0.0, poll_seconds=1.0,
                         retention_blocks=7200, horizons=horizons, out_dir=str(out_dir), log_level="INFO",
                         catch_up_blocks=100, sim_workers=workers, forecast_step=step)


def loop_waits(out_dir, sim, horizons=(1, 2)):
    """main.loop over blocks BLOCK to BLOCK + 3 on a MovingNode; the loop's waits."""
    stop = threading.Event()
    node, clock = MovingNode([BLOCK, BLOCK + 3], stop), FakeClock()
    client = Client("http://node.invalid", post=node, clock=clock, sleep=clock.sleep)
    waits = Waits(clock, stop)
    main.loop(client, settings(out_dir, horizons), SELFCHECK_NETUID, stop, waits, now=lambda: WRITE_TIME, sim=sim)
    return waits.seen


def test_a_cold_start_writes_no_file_before_its_first_run_has_finished(tmp_path, caplog):
    """A first start with no saved run, the forecast held at its gate: while the files wait (each look of
    Forecast.complete) no dtaostats file exists; once the gate opens and the run finishes, block BLOCK is written
    with it, and every file the loop writes (BLOCK to BLOCK + 3, the latest pair and the kept block files) carries
    every forecast cell of both outputs at every horizon, from the newest finished run (the first block's from a run
    of BLOCK). The loop's own waits are those of a loop without a forecast."""
    caplog.set_level(logging.INFO)
    out, plain, gate = tmp_path / "out", tmp_path / "plain", tmp_path / "gate"
    for folder in (out, plain, gate):
        folder.mkdir()
    no_forecast = loop_waits(plain, None, DEFAULT_HORIZONS)
    caplog.clear()
    looks = []

    def sleep(seconds):
        looks.append(sorted(path.name for path in out.rglob("dtaostats*")))
        if len(looks) == 5:
            for horizon in DEFAULT_HORIZONS:
                (gate / str(horizon)).touch()
        time.sleep(seconds)

    sim = runner.Forecast(settings(out, DEFAULT_HORIZONS), functools.partial(fake_forecast.gated, gate=str(gate)),
                          sleep=sleep)
    try:
        assert loop_waits(out, sim, DEFAULT_HORIZONS) == no_forecast
    finally:
        sim.stop()
    assert len(looks) >= 5 and all(found == [] for found in looks)
    lines = [r.getMessage() for r in caplog.records]
    assert lines.count(f"no finished forecast fits block {BLOCK}: its files wait for a run to finish") == 1
    blocks = [line for line in lines if line.startswith("block=")]
    assert [int(line.split()[0][6:]) for line in blocks] == list(range(BLOCK, BLOCK + 4))
    assert " forecast_age=0 " in blocks[0]
    files = [out / "dtaostats.json", *(out / "blocks" / f"dtaostats-{n}.json" for n in range(BLOCK, BLOCK + 4))]
    assert json.loads(files[1].read_text())["meta"]["forecast"]["base_block"] == BLOCK
    for path in files:
        doc = json.loads(path.read_text())
        assert BLOCK <= doc["meta"]["forecast"]["base_block"] <= doc["block"] and doc["meta"]["model_pending"] == []
        rows = [row for key, row in doc.items() if key.startswith("sn")]
        assert len(rows) == 128
        values = [v for row in rows for by_h in row["sim"].values() for cells in by_h.values() for v in cells.values()]
        assert len(values) == 128 * len(publish.columns(DEFAULT_HORIZONS)) and None not in values
    table = list(csv.DictReader(io.StringIO((out / "dtaostats.csv").read_text())))
    assert len(table) == 128 and all(line[column] != "" for line in table for column in publish.columns(DEFAULT_HORIZONS))


@pytest.fixture(scope="module")
def golden():
    node, clock = FakeNode(), FakeClock()
    client = Client("http://node.invalid", spacing=GOLDEN_SPACING, post=node, clock=clock, sleep=clock.sleep)
    return reads.snapshot(reads.fetch(client, node.head, (), SELFCHECK_NETUID))


def test_a_finished_run_is_saved_and_a_restart_shows_it(tmp_path, golden, capsys, caplog):
    caplog.set_level(logging.INFO)
    sim = runner.Forecast(settings(tmp_path), fake_forecast.fast)
    sim.after_write(golden)
    until(lambda: sim.finished is not None, sim.poll)
    assert (tmp_path / "state" / "forecast.json").is_file()
    again = runner.Forecast(settings(tmp_path), fake_forecast.fast)
    assert again.finished == sim.finished and again.runner.run is None
    node, clock = FakeNode(), FakeClock()
    client = Client("http://node.invalid", spacing=GOLDEN_SPACING, post=node, clock=clock, sleep=clock.sleep)
    main.run(client, main.State(), str(tmp_path), SELFCHECK_NETUID, now=lambda: WRITE_TIME, settings=settings(tmp_path),
             sim=again)
    doc = json.loads((tmp_path / "dtaostats.json").read_text())
    assert (doc["meta"]["sim_block"], doc["meta"]["sim_age_blocks"], doc["meta"]["model_pending"]) == (
        BLOCK, 0, ["yield_4wpct", "root_sell_tao_per_block"])  # horizons 1 and 2: no 4-week or 1-day cell
    assert doc["sn1"]["sim"]["miners_hold"]["2"] == {**fake_forecast.cells("root", 2, 1), "net_yield_pct": None}
    blocks = [r.getMessage() for r in caplog.records if r.getMessage().startswith(f"block={BLOCK} ")]
    assert len(blocks) == 1 and " forecast_age=0 " in blocks[0]  # the saved run's age at the block written
    again.stop()
    capsys.readouterr()
    assert check_schema(["check_schema.py", "--p2", str(SCHEMA), str(tmp_path / "dtaostats.json")]) == 0


def test_the_chain_forecast_runs_whole_in_the_children_on_golden_block_2(tmp_path, golden):
    """The real forecast, 2 and 4 blocks: the cells the runner records are the forecast's own, called directly."""
    sim = runner.Forecast(settings(tmp_path, horizons=(2, 4), step=1))
    sim.after_write(golden)
    until(lambda: sim.finished is not None, sim.poll, seconds=180)
    parent = adapter.parent(golden)
    for scenario in SCENARIOS:
        direct = forecast(parent, scenario, (2, 4))
        assert sim.finished.cells[scenario] == {h: {n: r["sim"][scenario][str(h)] for n, r in direct["rows"].items()}
                                                for h in (2, 4)}
    assert sim.finished.root_sell == {2: direct_root(parent, 2), 4: direct_root(parent, 4)}
    # the run reads the gamma arrears map (empty at golden block 2), not RecycleOrBurn, PalSwapInitialized or the pots
    assert sim.finished.labels["uncaptured"] == ["RecycleOrBurn", "Swap.PalSwapInitialized", "pot System.Account"]
    assert sim.finished.labels["gamma"] == ["captured: empty map"]


def direct_root(parent, horizon):
    return forecast(parent, "root", (horizon,))["checkpoint_totals"][str(horizon)]["root_sell_tao_per_block"]


class AfterTheForecast(MovingNode):
    """The golden-2 node whose finalized head is BLOCK until the loop's forecast has saved a finished run (`saved`),
    then BLOCK + 1; the poll after that sets the loop's stop flag, and so does a forecast not saved within
    WAIT_SECONDS. Every block's answers are the recorded ones (test_loop.MovingNode)."""

    def __init__(self, saved, stop):
        super().__init__([], stop)
        self.saved, self.deadline = saved, time.monotonic() + WAIT_SECONDS

    def answer(self, method, params):
        if method != "chain_getFinalizedHead":
            return super().answer(method, params)
        if self.number is None:
            self.number = BLOCK
        elif self.number == BLOCK and self.saved.is_file():
            self.number = BLOCK + 1
        elif self.number == BLOCK + 1 or time.monotonic() > self.deadline:
            self.stop.set()
        self.looks.append(self.number)
        return {"result": self.hash_of(self.number)}


def test_main_runs_the_loop_with_a_stand_in_forecast_to_every_scenario_and_horizon(tmp_path, monkeypatch, capsys,
                                                                                   caplog):
    """main.main in loop mode with the default settings and choices, the stand-in forecast (fake_forecast.fast) in
    its child processes: block BLOCK waits for the first run (a cold start) and is written with it; once that run is
    saved, block BLOCK + 1 shows it whole. Every row has the two outputs at 7200, 50400 and 201600 blocks, today's
    forecast keys and columns are filled from the same run, nothing is pending, and the file passes the shared
    checker in --p2 mode."""
    caplog.set_level(logging.INFO)
    nodes, make = [], runner.Forecast

    def client(url, spacing, stop=None):
        nodes.append(AfterTheForecast(tmp_path / "state" / "forecast.json", stop))
        clock = FakeClock()
        return Client(url, spacing=spacing, post=nodes[-1], clock=clock, sleep=clock.sleep, stop=stop)

    monkeypatch.setattr(main, "Client", client)
    monkeypatch.setattr(main.runner, "Forecast", lambda settings: make(settings, fake_forecast.fast))
    monkeypatch.setattr(main.signal, "signal", lambda signum, handler: None)
    monkeypatch.setattr(main.time, "time", lambda: WRITE_TIME)
    for name in (*config.DEFAULTS, *choices.OPTIONS):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NODE_URL", "http://node.invalid")
    monkeypatch.setenv("OUT_DIR", str(tmp_path))
    monkeypatch.setenv("POLL_SECONDS", "0.1")
    assert main.main(["--selfcheck-netuid", str(SELFCHECK_NETUID)]) == 0
    assert nodes[0].looks[-1] == BLOCK + 1  # the run was saved in time
    doc = json.loads((tmp_path / "dtaostats.json").read_text())
    assert (doc["meta"]["block"], doc["meta"]["sim_block"], doc["meta"]["sim_age_blocks"],
            doc["meta"]["model_pending"]) == (BLOCK + 1, BLOCK, 1, [])
    rows = {int(key[2:]): row for key, row in doc.items() if key.startswith("sn")}
    assert len(rows) == 128
    assert doc["meta"]["forecast"]["step_k"] == config.DEFAULT_FORECAST_STEP
    for netuid, row in rows.items():
        assert row["sim"] == expected_group(netuid)
        assert row["yield_4wpct"] == row["sim"]["miners_sell"]["201600"]["est_yield_pct"]
    assert doc["totals"]["root_sell_tao_per_block"] == fake_forecast.root_sell("root", 7200)
    columns = ("price_drop_one_day%", "price_drop_one_week%", "price_drop_four_weeks%", "net_yield_per_4week%",
               "est_yield_per_4week%")
    table = list(csv.DictReader(io.StringIO((tmp_path / "dtaostats.csv").read_text())))
    assert len(table) == 128 and all(line[column] != "" for line in table for column in columns)
    blocks = [r.getMessage() for r in caplog.records if r.getMessage().startswith("block=")]
    assert [line.split()[0] for line in blocks] == [f"block={BLOCK}", f"block={BLOCK + 1}"]
    assert " forecast_age=0 " in blocks[0] and " forecast_age=1 " in blocks[1]
    capsys.readouterr()
    assert check_schema(["check_schema.py", "--p2", str(SCHEMA), str(tmp_path / "dtaostats.json")]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "PASS"


# The loop's settings, every one non-default, as main.main reads them from the environment
SETTINGS = {"POLL_SECONDS": "2.5", "CATCH_UP_BLOCKS": "3", "HORIZONS": "7200,14400", "SIM_WORKERS": "2",
            "RETENTION_BLOCKS": "2", "FORECAST_STEP": "900"}
HEADS = [BLOCK, BLOCK, BLOCK + 5, BLOCK + 7]  # the finalized head at each poll; then the stop flag
STAGES = ["head", "read", "decode", "selfcheck", "terms", "forecast", "write"]


@pytest.mark.parametrize("level", ["DEBUG", "WARNING"])
def test_main_runs_the_loop_with_every_loop_setting_from_the_environment(tmp_path, monkeypatch, capsys, level):
    """main.main in loop mode with POLL_SECONDS, CATCH_UP_BLOCKS, HORIZONS, SIM_WORKERS, RETENTION_BLOCKS and
    LOG_LEVEL all set and none at its default, on a MovingNode with the stand-in forecast (fake_forecast.fast): the
    wait after a poll that finds nothing new is POLL_SECONDS; a head 5 blocks on, past the catch-up bound of 3, is
    one jump with its WARN line, and one 2 blocks on is caught up; the forecast is built from the settings
    (HORIZONS, SIM_WORKERS); blocks/ keeps the newest RETENTION_BLOCKS files; the loop writes with the modelling
    choices read at start (ALPHA_OUT=site: meta.choices records it and sn7's alpha_out carries the site's patch);
    and the log on stderr is main's own, at LOG_LEVEL: at DEBUG the start line, the forecast's start line and a stage
    line per stage of each block; at WARNING the jump's WARN line alone."""
    waits, made, make = [], [], runner.Forecast

    def client(url, spacing, stop=None):
        clock = FakeClock()
        waits.append(Waits(clock, stop))
        stop.wait = waits[-1]  # the loop's waits: recorded, on the fake clock
        return Client(url, spacing=spacing, post=MovingNode(HEADS, stop), clock=clock, sleep=clock.sleep, stop=stop)

    def forecast(settings):
        made.append((settings.horizons, settings.sim_workers, settings.forecast_step))
        return make(settings, fake_forecast.fast)

    monkeypatch.setattr(main, "Client", client)
    monkeypatch.setattr(main.runner, "Forecast", forecast)
    monkeypatch.setattr(main.signal, "signal", lambda signum, handler: None)
    for name in (*config.DEFAULTS, *choices.OPTIONS):
        monkeypatch.delenv(name, raising=False)
    for name, value in {**SETTINGS, "NODE_URL": "http://node.invalid", "OUT_DIR": str(tmp_path),
                        "LOG_LEVEL": level, "ALPHA_OUT": "site"}.items():
        monkeypatch.setenv(name, value)
    root = logging.getLogger()  # no handler, so main's own logging setup takes effect: its level, its stderr
    handlers, before = root.handlers[:], root.level
    root.handlers = []
    try:
        capsys.readouterr()
        assert main.main(["--selfcheck-netuid", str(SELFCHECK_NETUID)]) == 0
    finally:
        root.handlers = handlers
        root.setLevel(before)
    lines = [line.split(" ", 1)[1] for line in capsys.readouterr().err.splitlines()]  # without the time stamp
    assert [wait.seen for wait in waits] == [[0.0, 2.5, 0.0, 0.0]]
    assert made == [((7200, 14400), 2, 900)]
    assert [path for path in tree(tmp_path) if path.startswith("blocks/")] == block_files(BLOCK + 6, BLOCK + 7)
    assert json.loads((tmp_path / "state" / "loop.json").read_text()) == {"block": BLOCK + 7}
    doc = json.loads((tmp_path / "dtaostats.json").read_text())
    assert doc["meta"]["choices"] == {**choices.DEFAULT.as_meta(), "ALPHA_OUT": "site"}
    patch = fields.SITE_ALPHA_OUT_PATCH[7]  # rao; alpha_out_rao is the chain's own
    assert round(doc["sn7"]["alpha_out"] * 10**9) == int(doc["sn7"]["observed"]["alpha_out_rao"]) + patch
    jump = (f"WARNING jumped from block {BLOCK} to the finalized head {BLOCK + 5}: 4 blocks skipped "
            f"({BLOCK + 1}..{BLOCK + 4}), more than the catch-up bound of 3")
    if level == "WARNING":
        assert lines == [jump]
        return
    assert lines[0] == ("INFO dtaostats 0.1.0 loop: NODE_URL=http://node.invalid REQUEST_SPACING=0.0 POLL_SECONDS=2.5 "
                        "RETENTION_BLOCKS=2 CATCH_UP_BLOCKS=3 HORIZONS=7200,14400 SIM_WORKERS=2 FORECAST_STEP=900 "
                        f"OUT_DIR={tmp_path} LOG_LEVEL=DEBUG spec=497")
    assert (f"INFO forecast start block={BLOCK} scenarios=root,root_miner workers=2 horizons=7200,14400 step=900"
            in lines)
    assert [line.split()[1] for line in lines if line.startswith("INFO block=")] == [
        f"block={n}" for n in (BLOCK, BLOCK + 5, BLOCK + 6, BLOCK + 7)]
    assert jump in lines
    stages = [line.split()[1] for line in lines if line.startswith("DEBUG stage=")]
    assert stages == [f"stage={name}" for name in STAGES] * 4
