"""The eight modelling choices reach every real run: main() reads them from the environment once at start (a bad
value stops it with one line, exit 2, before any client is made), hands them to --once, --block N and the loop, and
each run writes its files with them and records them in meta.choices; today's forecast columns follow the selling
pair. With none set, the files are the golden ones."""

import csv
import hashlib
import io
import json

import pytest

from dtaostats import choices, config, main, reads
from dtaostats.forecast import adapter, publish
from dtaostats.rpc import Client
from .check_schema import main as check_schema
from .fakes import (BLOCK, GOLDEN_CSV_SHA256, GOLDEN_SPACING, SELFCHECK_NETUID, WRITE_TIME, FakeClock,
                    FakeNode)
from .test_sim_publish import HORIZONS, SCHEMA, make_run

URL = "http://node.invalid"


def environment(monkeypatch, out_dir, **env):
    """The node, the output folder and `env`; every modelling choice not in `env` unset."""
    for name in choices.OPTIONS:
        monkeypatch.delenv(name, raising=False)
    for name, value in {"NODE_URL": URL, "OUT_DIR": str(out_dir), "REQUEST_SPACING": str(GOLDEN_SPACING),
                        **env}.items():
        monkeypatch.setenv(name, value)


def once(monkeypatch, out_dir, *argv, **env):
    """main() --once (or argv) on the recorded golden-2 node; (the JSON it wrote, the CSV's bytes), from out_dir or, for
    --block N, from out_dir/past/N/."""
    out_dir.mkdir()
    node, clock = FakeNode(), FakeClock()

    def client(url, spacing, **_):
        return Client(url, spacing=spacing, post=node, clock=clock, sleep=clock.sleep)

    monkeypatch.setattr(main, "Client", client)
    monkeypatch.setattr(main.time, "time", lambda: WRITE_TIME)
    environment(monkeypatch, out_dir, **env)
    assert main.main([*(argv or ["--once"]), "--selfcheck-netuid", str(SELFCHECK_NETUID)]) == 0
    written = out_dir / "past" / argv[1] if argv[:1] == ("--block",) else out_dir
    return json.loads((written / "dtaostats.json").read_text()), (written / "dtaostats.csv").read_bytes()


def test_once_writes_with_the_choices_of_the_environment_and_records_them(tmp_path, monkeypatch):
    default, default_csv = once(monkeypatch, tmp_path / "default")
    assert default["meta"]["choices"] == choices.DEFAULT.as_meta()  # none set: the eight defaults
    assert hashlib.sha256(default_csv).hexdigest() == GOLDEN_CSV_SHA256
    chosen, _ = once(monkeypatch, tmp_path / "chosen", ALPHA_OUT="site", ROOT_SELL="all", MINER_SELL="none")
    assert chosen["meta"]["choices"] == {**choices.DEFAULT.as_meta(), "ALPHA_OUT": "site", "MINER_SELL": "none"}
    # ALPHA_OUT=site adds the site's fixed patch: 17,473 alpha on netuids 1-64 (README, Modelling choices)
    assert chosen["sn7"]["alpha_out"] - default["sn7"]["alpha_out"] == pytest.approx(17_473)


def test_block_n_writes_with_the_choices_too(tmp_path, monkeypatch):
    doc, _ = once(monkeypatch, tmp_path / "past", "--block", str(BLOCK), ALPHA_OUT="site")
    assert doc["meta"]["choices"]["ALPHA_OUT"] == "site"


def no_client(url, spacing=None, **_):
    raise AssertionError("no client may be made")


def test_a_bad_choice_exits_2_with_one_line_and_no_client(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(main, "Client", no_client)
    environment(monkeypatch, tmp_path, ALPHA_OUT="bogus")
    with pytest.raises(SystemExit) as stop:
        main.main(["--once"])
    assert stop.value.code == 2
    allowed = ", ".join(choices.OPTIONS["ALPHA_OUT"][0])
    assert capsys.readouterr().err == f"python -m dtaostats: ALPHA_OUT must be one of {allowed}, not 'bogus'\n"


def test_the_loop_gets_the_choices_read_at_start(tmp_path, monkeypatch):
    handed = {}

    class NoForecast:
        def __init__(self, settings):
            pass

        def stop(self):
            pass

    monkeypatch.setattr(main, "loop", lambda *args, **kwargs: handed.update(kwargs))
    monkeypatch.setattr(main.runner, "Forecast", NoForecast)
    monkeypatch.setattr(main.signal, "signal", lambda *args: None)
    monkeypatch.setattr(main, "Client", lambda url, spacing, **_: Client(url, spacing=spacing, post=no_client))
    environment(monkeypatch, tmp_path, YIELD_BASE="stake", ROOT_SELL="none", MINER_SELL="none")
    assert main.main([]) == 0
    assert handed["chosen"].as_meta() == {**choices.DEFAULT.as_meta(), "YIELD_BASE": "stake", "ROOT_SELL": "none",
                                          "MINER_SELL": "none"}


def test_with_root_selling_and_miners_holding_the_estimate_is_the_root_scenarios(tmp_path, capsys):
    """ROOT_SELL=all, MINER_SELL=none: a run of the loop writes yield_4wpct and est_yield_per_4week% from
    miners_hold's net 4-week yield (the chain's root scenario), not miners_sell's, and the file passes the shared
    checker."""
    node, clock = FakeNode(), FakeClock()
    client = Client(URL, spacing=GOLDEN_SPACING, post=node, clock=clock, sleep=clock.sleep)
    snap = reads.snapshot(reads.fetch(client, node.head, (), SELFCHECK_NETUID))
    settings = config.load({"NODE_URL": URL, "OUT_DIR": str(tmp_path)})
    run = make_run(snap.block, adapter.registered(snap), step_k=settings.forecast_step)
    shown = publish.view(run, snap.block, HORIZONS, settings.forecast_step)

    class Shown:  # the loop's forecast, showing one finished run
        def complete(self, snapshot, stop=None):
            return shown

        def after_write(self, snapshot):
            pass

    node, clock = FakeNode(), FakeClock()
    client = Client(URL, spacing=GOLDEN_SPACING, post=node, clock=clock, sleep=clock.sleep)
    chosen = choices.parse({"ROOT_SELL": "all", "MINER_SELL": "none"})
    main.run(client, main.State(), str(tmp_path), SELFCHECK_NETUID, now=lambda: WRITE_TIME, settings=settings,
             sim=Shown(), chosen=chosen)
    doc = json.loads((tmp_path / "dtaostats.json").read_text())
    sn1 = doc["sn1"]
    root = sn1["sim"]["miners_hold"]["201600"]["net_yield_pct"]
    assert sn1["yield_4wpct"] == root != sn1["sim"]["miners_sell"]["201600"]["est_yield_pct"]
    assert doc["meta"]["choices"]["MINER_SELL"] == "none"
    rows = {int(r["sn"]): r for r in csv.DictReader(io.StringIO((tmp_path / "dtaostats.csv").read_text()))}
    assert rows[1]["est_yield_per_4week%"] == rows[1]["net_yield_per_4week%"]
    assert float(rows[1]["est_yield_per_4week%"]) == pytest.approx(root, abs=5e-5)  # within 4-decimal rounding
    capsys.readouterr()
    assert check_schema(["check_schema.py", "--p2", str(SCHEMA), str(tmp_path / "dtaostats.json")]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "PASS"
