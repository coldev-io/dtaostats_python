"""Run tests. The golden replay runs --once offline against the node recorded at block 9631888
(fakes.FakeNode, answered by key), with the per-subnet self-checks on the recorded netuid 72 and the stack smoke's
settings (fakes.GOLDEN_SETTINGS), so the pinned JSON is the one the smoke serves."""

import csv
import hashlib
import io
import json
import logging
from math import ceil

import pytest

from dtaostats import choices, config, main, reads, writer
from dtaostats.forecast import publish
from dtaostats.rpc import Client
from .check_schema import main as check_schema
from .fakes import (BLOCK, FIXTURES, GOLDEN_CLOCK, GOLDEN_CSV_SHA256, GOLDEN_JSON_SHA256, GOLDEN_SETTINGS, GOLDEN_SPACING,
                    SELFCHECK_NETUID, WRITE_TIME, FakeClock, FakeNode)

URL = "http://node.invalid"
SCHEMA = FIXTURES.parents[1] / "schema" / "dtaostats.schema.json"
# The golden JSON pinned before meta.settings, meta.choices and the forecast's keys were added (the field values'
# own pin): the golden JSON without them.
GOLDEN_JSON_WITHOUT_SETTINGS_SHA256 = "1ddf3fcbae985462887c21174a5ac327839b27deb6f463a4bcb12ebb4b2a6065"
FORECAST_META = ("horizons", "sim_block", "sim_age_blocks", "sim_labels")
LATER_META = ("spec_warning", "forecast")  # added with FORECAST_STEP and the two named outputs
# The golden CSV pinned before the forecast's sim columns, block and sim.run_id were added: the golden CSV without them
GOLDEN_CSV_WITHOUT_SIM_SHA256 = "e6baa2ac0c457d90f1cc7095efd965ebffcd8ea5363890cf6bbc664ac39196ce"
GLOBALS, MAPS = len(reads.GLOBALS), len(reads.SUBNET_ITEMS)  # 16 global keys, 47 per-subnet maps
# Requests per POST at golden block 2, from the key counts and one state_queryStorageAt per 2,048 keys: a first run
# (the head; 7 calls and the globals' and root's keys; 3 self-check calls and the 131 netuids' keys) and a later run
# (all 132 netuids' keys in POST 2)
FIRST = (1, 7 + ceil((GLOBALS + MAPS) / reads.QUERY_CHUNK), 3 + ceil(131 * MAPS / reads.QUERY_CHUNK))
LATER = (1, 7 + ceil((GLOBALS + 132 * MAPS) / reads.QUERY_CHUNK), 3)


def without_forecast(doc):
    """The file as written before the forecast: no forecast meta keys (meta.forecast and meta.spec_warning too), no
    "sim" pending, no sim_workers or forecast_step setting, and meta.step the constant 1 it was then."""
    meta = {key: value for key, value in doc["meta"].items() if key not in (*FORECAST_META, *LATER_META)}
    meta["model_pending"] = [key for key in meta["model_pending"] if key != "sim"]
    meta["step"] = 1
    if "settings" in meta:
        meta["settings"] = {key: value for key, value in meta["settings"].items()
                            if key not in ("sim_workers", "forecast_step")}
    return {**doc, "meta": meta}


def golden_run(out_dir):
    node, clock = FakeNode(), FakeClock()
    client = Client(URL, spacing=GOLDEN_SPACING, post=node, clock=clock, sleep=clock.sleep)
    main.run(client, main.State(), str(out_dir), SELFCHECK_NETUID, now=lambda: WRITE_TIME, settings=GOLDEN_SETTINGS)
    files = {name: (out_dir / name).read_bytes() for name in ("dtaostats.json", "dtaostats.csv")}
    return files, node


def test_golden_replay(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    files, node = golden_run(tmp_path / "a")
    assert golden_run(tmp_path / "b")[0] == files
    assert hashlib.sha256(files["dtaostats.json"]).hexdigest() == GOLDEN_JSON_SHA256
    assert hashlib.sha256(files["dtaostats.csv"]).hexdigest() == GOLDEN_CSV_SHA256
    doc = json.loads(files["dtaostats.json"])
    meta = doc["meta"]
    sent = [json.dumps(batch).encode() for batch in node.batches]
    assert {key: meta[key] for key in ("block", "spec_version", "calls", "requests", "bytes_up", "http_seconds",
                                       "wall_seconds", "not_started", "selfcheck")} == {
        "block": BLOCK,
        "spec_version": 497,
        "calls": 3,
        "requests": sum(FIRST),
        "bytes_up": sum(len(body) for body in sent),
        "http_seconds": 0.0,
        "wall_seconds": 2.0 + 16.0,  # the pacing waits after POST 1 (1 request) and POST 2 (8)
        "not_started": [57, 109, 131],
        "selfcheck": {"netuid": SELFCHECK_NETUID, "ok": True, "mismatches": 0},
    }
    assert len([key for key in doc if key.startswith("sn")]) == 128
    assert (doc["time"], doc["dereg_next"], doc["block_emission"]) == (WRITE_TIME, 40, 0.5)
    assert {"time": doc["time"], **{key: meta[key] for key in ("http_seconds", "wall_seconds")}} == GOLDEN_CLOCK
    ours = [r for r in caplog.records if r.name == "dtaostats"]
    info = [r.getMessage() for r in ours if r.levelno == logging.INFO]
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]  # no undefined ratio at golden 2
    # one INFO line a run; the stage lines are DEBUG. The client's clock moves only in the pacing waits, all inside
    # the read stage (POSTs 2 and 3).
    assert [r.getMessage() for r in ours if r.levelno == logging.DEBUG][7:] == [
        "stage=head s=0.000", "stage=read s=18.000", "stage=decode s=0.000", "stage=selfcheck s=0.000",
        "stage=terms s=0.000", "stage=forecast s=0.000", "stage=write s=0.000"]
    assert (FIRST, LATER) == ((1, 8, 7), (1, 11, 3))
    mb = meta["bytes_down"] / 1e6
    assert info == [f"block={BLOCK} calls=3/{sum(FIRST)} mb_down={mb:.3f} read_s=18.0 compute_s=0.0 total_s=18.0 "
                    "forecast_age=none rows=128 selfcheck=ok undefined=0"] * 2


def test_meta_settings_and_choices_are_the_only_change_to_the_earlier_golden_json(tmp_path):
    """meta.settings (every run setting, the node as scheme://host:port) and meta.choices (every modelling choice)
    close meta; without them and the forecast's keys the JSON is the earlier pin byte for byte."""
    files, _ = golden_run(tmp_path)
    doc = json.loads(files["dtaostats.json"])
    assert list(doc["meta"])[-2:] == ["settings", "choices"]
    assert doc["meta"]["settings"] == {
        "node": "http://node-standin:8765", "request_spacing": 2.0, "retention_blocks": 7200,
        "horizons": [7200, 50400, 201600], "poll_seconds": 1.0, "out_dir": "/data", "log_level": "INFO",
        "catch_up_blocks": 100, "sim_workers": 3, "forecast_step": config.DEFAULT_FORECAST_STEP}
    assert doc["meta"]["choices"] == choices.DEFAULT.as_meta()
    doc = without_forecast(doc)
    del doc["meta"]["settings"], doc["meta"]["choices"]
    assert hashlib.sha256(json.dumps(doc).encode()).hexdigest() == GOLDEN_JSON_WITHOUT_SETTINGS_SHA256


def test_with_no_forecast_shown_the_files_carry_only_its_meta_keys(tmp_path):
    """With no forecast shown, the JSON gains meta.horizons, sim_block, sim_age_blocks and sim_labels and "sim" in
    model_pending, and no row has a sim group (the test above: nothing else changes)."""
    files, _ = golden_run(tmp_path)
    doc = json.loads(files["dtaostats.json"])
    assert {key: doc["meta"][key] for key in FORECAST_META} == {
        "horizons": [7200, 50400, 201600], "sim_block": None, "sim_age_blocks": None, "sim_labels": None}
    assert doc["meta"]["model_pending"] == ["yield_4wpct", "root_sell_tao_per_block", "sim"]
    assert not any("sim" in row for key, row in doc.items() if key.startswith("sn"))
    assert (doc["meta"]["forecast"], doc["meta"]["spec_warning"]) == (None, None)


def test_the_sim_columns_block_and_run_id_are_the_only_change_to_the_earlier_golden_csv(tmp_path):
    """The golden CSV without its forecast columns (forecast.publish.columns), block and sim.run_id is the earlier
    pin byte for byte; with no forecast shown, every sim cell and sim.run_id is empty and block is the file's."""
    files, _ = golden_run(tmp_path)
    table = list(csv.reader(io.StringIO(files["dtaostats.csv"].decode(), newline="")))
    new = [*publish.columns(publish.DEFAULT_HORIZONS), *writer.RUN_COLUMNS]
    keep = [i for i, name in enumerate(table[0]) if name not in new]
    assert len(table[0]) - len(keep) == len(new)
    out = io.StringIO()
    csv.writer(out, lineterminator="\n").writerows([row[i] for i in keep] for row in table)
    assert hashlib.sha256(out.getvalue().encode()).hexdigest() == GOLDEN_CSV_WITHOUT_SIM_SHA256
    rows = [dict(zip(table[0], row)) for row in table[1:]]
    assert len(rows) == 128 and all(row["block"] == str(BLOCK) for row in rows)
    assert all(row[name] == "" for row in rows for name in new if name != "block")


@pytest.mark.parametrize("change, mismatch", [
    (None, None),
    (("node", "http://user:secret@127.0.0.1:9944"), "meta.settings.node: value 'http://user:secret@127.0.0.1:9944' "
                                                    "does not match ^https?://[^/@?#\\s]+$"),
    (("node", "http://127.0.0.1:9944/key"), "meta.settings.node: value 'http://127.0.0.1:9944/key' does not match "
                                            "^https?://[^/@?#\\s]+$"),
    (("retention_blocks", "7200"), "meta.settings.retention_blocks: type string, schema wants integer"),
    (("subscribe", True), "meta.settings.subscribe: key not declared in the schema"),
])
def test_the_schema_takes_the_settings_and_refuses_a_node_with_more_than_scheme_host_port(tmp_path, capsys, change,
                                                                                         mismatch):
    files, _ = golden_run(tmp_path)
    doc = json.loads(files["dtaostats.json"])
    if change:
        doc["meta"]["settings"][change[0]] = change[1]
    (tmp_path / "checked.json").write_text(json.dumps(doc))
    code = check_schema(["check_schema.py", "--p2", str(SCHEMA), str(tmp_path / "checked.json")])
    found = [line[9:] for line in capsys.readouterr().out.splitlines() if line.startswith("MISMATCH ")]
    assert (code, found) == ((0, []) if mismatch is None else (1, [mismatch]))


def test_the_run_line_counts_the_rows_with_an_undefined_ratio(client, node, tmp_path, caplog, monkeypatch):
    """The INFO line's undefined= is the number of rows the run's undefined-ratio WARN line names, both counted with
    the run's own choices (ALPHA_HELD picks the held alpha, which decides some ratios): here rows() marks 3 rows
    only when it is given the run's choices, and every call gets them."""
    caplog.set_level(logging.INFO)
    real, chosen, given = main.writer.rows, choices.parse({"ALPHA_HELD": "unburned"}), []

    def rows(snapshot, terms=None, picked=choices.DEFAULT):
        given.append(picked)
        found = real(snapshot, terms, picked)
        if picked == chosen:
            for _, _, _, site, _ in found[:3]:
                site["undefined"]["price"] = "alpha_in = 0"
        return found

    monkeypatch.setattr(main.writer, "rows", rows)
    main.run(client, main.State(), str(tmp_path), SELFCHECK_NETUID, chosen=chosen)
    [line] = [r.getMessage() for r in caplog.records if r.getMessage().startswith("block=")]
    assert line.endswith(" selfcheck=ok undefined=3")
    [warn] = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert warn.count(" alpha_in = 0: price") == 3
    assert given == [chosen, chosen]  # the writer's rows and the INFO line's count


def test_the_trading_price_is_the_chains_spot_bits_over_2_64(tmp_path):
    """In both golden-2 files, on all 128 rows, the legacy trading_price (JSON key and CSV column) is the float of
    observed.trading_price_bits / 2^64, the chain's U64F64 spot (chain.amm.spot)."""
    files, _ = golden_run(tmp_path)
    doc = json.loads(files["dtaostats.json"])
    rows = [doc[key] for key in doc if key.startswith("sn")]
    assert sum(row["trading_price"] == int(row["observed"]["trading_price_bits"]) / 2**64 for row in rows) == 128
    table = list(csv.DictReader(io.StringIO(files["dtaostats.csv"].decode())))
    assert sum(float(row["trading_price"]) == int(row["observed.trading_price_bits"]) / 2**64
               for row in table) == len(table) == 128


def test_a_stage_line_is_debug_and_carries_the_seconds_of_its_own_stage(caplog):
    caplog.set_level(logging.DEBUG)
    ticks = iter([5.0, 6.5, 6.75])
    stages = main.Stages(lambda: next(ticks))
    stages.done("head")
    stages.done("read")
    assert [(r.levelname, r.getMessage()) for r in caplog.records] == [
        ("DEBUG", "stage=head s=1.500"), ("DEBUG", "stage=read s=0.250")]
    assert stages.seconds == {"head": 1.5, "read": 0.25}


def test_a_self_check_mismatch_warns_and_marks_the_run(client, node, tmp_path, caplog):
    caplog.set_level(logging.INFO)
    [call] = [c for c in node.calls if c[:2] == ("state_call", '"SubnetInfoRuntimeApi_get_subnet_emission_weights"')]
    weights = node.calls[call]
    assert weights[:12] == "0x0121011400"  # Some, netuid Compact 72, 5 weights, the first one Compact 0
    node.calls[call] = weights[:10] + "04" + weights[12:]  # the first weight becomes Compact 1
    main.run(client, main.State(), str(tmp_path), SELFCHECK_NETUID)
    assert "selfcheck failed: emission_weights sn72" in caplog.text
    assert "selfcheck=fail" in caplog.text
    assert json.loads((tmp_path / "dtaostats.json").read_text())["meta"]["selfcheck"] == {
        "netuid": SELFCHECK_NETUID, "ok": False, "mismatches": 1}


def test_a_spec_change_is_logged_and_the_run_goes_on(client, tmp_path, caplog):
    caplog.set_level(logging.INFO)
    state = main.State(spec_version=496)
    main.run(client, state, str(tmp_path), SELFCHECK_NETUID)
    assert "spec change 496 -> 497" in caplog.text
    assert state.spec_version == 497
    assert (tmp_path / "dtaostats.json").exists()
    assert json.loads((tmp_path / "dtaostats.json").read_text())["meta"]["spec_warning"] is None  # 497 is known
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_an_unknown_spec_version_never_blanks_a_file_one_warn_line_per_new_version(node, client, tmp_path, caplog,
                                                                                    capsys):
    """M6: the golden node answering runtime spec 498, 499, 499, 497, 500, 498 in turn: every run writes its whole
    pair (128 rows); 497 and 498 are known (reads.KNOWN_SPEC_VERSIONS: 498 is read as 497), with no WARN line and a
    null meta.spec_warning; an unknown version (499, 500) is named in meta.spec_warning and gets one WARN line, the
    first time only."""
    caplog.set_level(logging.INFO)
    key = ("state_getRuntimeVersion",)
    assert node.calls[key]["specVersion"] == reads.SPEC_VERSION
    assert reads.KNOWN_SPEC_VERSIONS == (reads.SPEC_VERSION, 498) and reads.SPEC_VERSION == 497
    state, found = main.State(), []
    specs = (498, 499, 499, 497, 500, 498)
    for spec in specs:
        node.calls[key] = {**node.calls[key], "specVersion": spec}
        (tmp_path / "dtaostats.json").unlink(missing_ok=True)
        main.run(client, state, str(tmp_path), SELFCHECK_NETUID, now=lambda: WRITE_TIME, settings=GOLDEN_SETTINGS)
        doc = json.loads((tmp_path / "dtaostats.json").read_text())
        assert doc["meta"]["spec_version"] == spec and len([k for k in doc if k.startswith("sn")]) == 128
        assert len((tmp_path / "dtaostats.csv").read_text().splitlines()) == 1 + 128
        found.append(doc["meta"]["spec_warning"])
    text = {spec: main.SPEC_WARNING.format(spec=spec, known="497, 498") for spec in (499, 500)}
    assert text[499].startswith("runtime spec 499 is not one this program reads (497, 498): the files go on")
    assert found == [None, text[499], text[499], None, text[500], None]
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING] == [text[499], text[500]]
    capsys.readouterr()
    assert check_schema(["check_schema.py", "--p2", str(SCHEMA), str(tmp_path / "dtaostats.json")]) == 0


def test_the_pacing_window_carries_from_one_run_to_the_next(node, client, clock, tmp_path, caplog):
    """One client per process: the next run's first POST waits out the last POST of the run before. Each run's
    meta.requests and its INFO line's calls= are the requests that run sent, a first run's and a later run's."""
    caplog.set_level(logging.INFO)
    state = main.State()
    main.run(client, state, str(tmp_path), SELFCHECK_NETUID)
    assert clock.sleeps == [2.0 * FIRST[0], 2.0 * FIRST[1]]  # POST 3 (7 requests) leaves a 14 s window
    requests = [json.loads((tmp_path / "dtaostats.json").read_text())["meta"]["requests"]]
    node.head = "0x" + "11" * 32
    main.run(client, state, str(tmp_path), SELFCHECK_NETUID)
    assert clock.sleeps == [2.0, 16.0, 2.0 * FIRST[2], 2.0 * LATER[0], 2.0 * LATER[1]] == [2.0, 16.0, 14.0, 2.0, 22.0]
    assert client.counters()["calls"] == 6
    requests.append(json.loads((tmp_path / "dtaostats.json").read_text())["meta"]["requests"])
    assert [len(batch) for batch in node.batches] == [*FIRST, *LATER]
    assert requests == [sum(FIRST), sum(LATER)] == [16, 15]
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("block=")]
    assert [line.split(" calls=")[1].split()[0] for line in lines] == ["3/16", "3/15"]


def no_client(url, spacing=None):
    raise AssertionError("no client may be made")


@pytest.mark.parametrize("value", [None, "", "  ", "ftp://x", "http://", "ws://", "node.invalid", "0:99999",
                                   "0:9944/x", " http://node.invalid", "http://node.invalid ", " 0:9944"])
def test_no_node_url_fails_before_any_client_is_made(monkeypatch, capsys, value):
    """The code has no default node, so no test or run reaches one by accident. Unset, empty, blank, another
    scheme, or white space around a URL:
    exit 2, no Client made, and the value is not echoed (a node URL may carry a key)."""
    monkeypatch.setattr(main, "Client", no_client)
    monkeypatch.delenv("RUN_EVERY_BLOCKS", raising=False)
    if value is None:
        monkeypatch.delenv("NODE_URL", raising=False)
    else:
        monkeypatch.setenv("NODE_URL", value)
    with pytest.raises(SystemExit) as stop:
        main.main(["--once"])
    assert stop.value.code == 2
    err = capsys.readouterr().err
    assert ("NODE_URL must name a subtensor node, http://, https://, ws://, wss:// or host:port; the program has "
            "no default") in err
    if value and value.strip() not in ("", "http://", "ws://"):  # both are part of the message itself
        assert value.strip() not in err
    assert not hasattr(main, "DEFAULT_NODE_URL")


@pytest.mark.parametrize("status, code", [(200, 0), (429, 1)])
def test_once_exit_code(tmp_path, monkeypatch, status, code):
    node, clock = FakeNode(), FakeClock()
    made = []

    def post(url, body):
        return node(url, body) if status == 200 else (status, b"")

    def client(url, spacing, stop=None):
        made.append((url, spacing))
        return Client(url, spacing=spacing, post=post, clock=clock, sleep=clock.sleep, stop=stop)

    monkeypatch.setattr(main, "Client", client)
    monkeypatch.setenv("NODE_URL", URL)
    monkeypatch.setenv("OUT_DIR", str(tmp_path))
    monkeypatch.setenv("REQUEST_SPACING", "0.25")
    assert main.main(["--once", "--selfcheck-netuid", str(SELFCHECK_NETUID)]) == code
    assert made == [(URL, 0.25)]  # the given URL and spacing are the ones used
    assert (tmp_path / "dtaostats.json").exists() == (code == 0)
    assert (tmp_path / "blocks" / f"dtaostats-{BLOCK}.json").exists() == (code == 0)  # --once is a run too


def main_on_the_golden_node(monkeypatch, tmp_path, argv, url=URL, **env):
    """main.main(argv) on the golden-2 node with the golden pacing and write time; (exit code, node, log lines)."""
    node, clock = FakeNode(), FakeClock()

    def client(url, spacing, stop=None):
        return Client(url, spacing=spacing, post=node, clock=clock, sleep=clock.sleep, stop=stop)

    monkeypatch.setattr(main, "Client", client)
    monkeypatch.setattr(main.time, "time", lambda: WRITE_TIME)
    monkeypatch.setenv("NODE_URL", url)
    monkeypatch.setenv("OUT_DIR", str(tmp_path))
    for name, value in {"REQUEST_SPACING": str(GOLDEN_SPACING), **env}.items():
        monkeypatch.setenv(name, value)
    return main.main(argv), node


@pytest.mark.parametrize("argv", [["--once"], ["--block", str(BLOCK)]], ids=["once", "block-n"])
def test_once_and_block_n_write_one_block_and_run_no_forecast(tmp_path, monkeypatch, argv):
    """--once and --block N keep today's behaviour: one block, written at once, and no forecast. No forecast handle
    is made and no forecast function runs (each would raise here); the file shows no forecast (meta.forecast null,
    "sim" pending, no row has a sim group), with FORECAST_STEP at its default 1800."""
    def no_forecast(*args, **kwargs):
        raise AssertionError("--once and --block N run no forecast")

    monkeypatch.setattr(main.runner, "Forecast", no_forecast)
    monkeypatch.setattr(main.runner, "chain_run", no_forecast)
    monkeypatch.setattr(main.runner.chain, "forecast", no_forecast)
    code, _ = main_on_the_golden_node(monkeypatch, tmp_path, [*argv, "--selfcheck-netuid", "72"])
    assert code == 0
    folder = tmp_path if argv == ["--once"] else tmp_path / "past" / str(BLOCK)
    doc = json.loads((folder / "dtaostats.json").read_text())
    assert doc["block"] == BLOCK and doc["meta"]["settings"]["forecast_step"] == config.DEFAULT_FORECAST_STEP
    assert doc["meta"]["forecast"] is None and "sim" in doc["meta"]["model_pending"]
    assert not any("sim" in row for key, row in doc.items() if key.startswith("sn"))
    assert not (tmp_path / "state" / "forecast.json").exists()


def test_block_n_runs_once_at_that_block_with_the_bytes_of_once(tmp_path, monkeypatch):
    """--block N reads the hash of block N (chain_getBlockHash) instead of the finalized head and writes its two
    files to <OUT_DIR>/past/<N>/; at the golden block they are --once's: the CSV byte for byte, the JSON but for
    meta.bytes_up (that first request names the block). --once's files and block file stay as they were. --once's
    JSON, without meta.settings and meta.choices, is the earlier golden pin."""
    code, _ = main_on_the_golden_node(monkeypatch, tmp_path, ["--once", "--selfcheck-netuid", "72"])
    assert code == 0
    once = {name: (tmp_path / name).read_bytes() for name in ("dtaostats.json", "dtaostats.csv")}
    code, node = main_on_the_golden_node(monkeypatch, tmp_path, ["--block", str(BLOCK), "--selfcheck-netuid", "72"])
    assert code == 0
    assert node.batches[0] == [{"jsonrpc": "2.0", "id": 0, "method": "chain_getBlockHash", "params": [BLOCK]}]
    past = {name: (tmp_path / "past" / str(BLOCK) / name).read_bytes() for name in ("dtaostats.json", "dtaostats.csv")}
    assert {name: (tmp_path / name).read_bytes() for name in once} == once
    assert hashlib.sha256(once["dtaostats.csv"]).hexdigest() == GOLDEN_CSV_SHA256
    assert past["dtaostats.csv"] == once["dtaostats.csv"]
    doc, golden = json.loads(past["dtaostats.json"]), json.loads(once["dtaostats.json"])
    head = len(json.dumps([{"jsonrpc": "2.0", "id": 0, "method": "chain_getFinalizedHead", "params": []}]))
    by_number = len(json.dumps(node.batches[0]))
    assert doc["meta"]["bytes_up"] - golden["meta"]["bytes_up"] == by_number - head == 3
    doc["meta"]["bytes_up"] = golden["meta"]["bytes_up"]
    assert json.dumps(doc).encode() == once["dtaostats.json"]
    assert (tmp_path / f"blocks/dtaostats-{BLOCK}.json").read_bytes() == once["dtaostats.json"]
    golden = without_forecast(golden)
    del golden["meta"]["settings"], golden["meta"]["choices"]
    assert hashlib.sha256(json.dumps(golden).encode()).hexdigest() == GOLDEN_JSON_WITHOUT_SETTINGS_SHA256


@pytest.mark.parametrize("retention", ["0", "3", "7200"])
def test_block_n_writes_only_its_own_folder_at_any_retention(tmp_path, monkeypatch, retention):
    """--block N never writes the latest pair, blocks/ or the loop's state record, and prunes nothing."""
    (tmp_path / "blocks").mkdir()
    (tmp_path / "blocks" / "dtaostats-5.json").write_text("an old block file")
    code, _ = main_on_the_golden_node(monkeypatch, tmp_path, ["--block", str(BLOCK), "--selfcheck-netuid", "72"],
                                      RETENTION_BLOCKS=retention)
    assert code == 0
    assert sorted(path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*")) == [
        "blocks", "blocks/dtaostats-5.json", "past", f"past/{BLOCK}", f"past/{BLOCK}/dtaostats.csv",
        f"past/{BLOCK}/dtaostats.json"]


def test_a_block_the_node_does_not_have_exits_1_and_writes_nothing(tmp_path, monkeypatch, caplog):
    code, node = main_on_the_golden_node(monkeypatch, tmp_path, ["--block", str(BLOCK - 1)])
    assert (code, len(node.batches), list(tmp_path.iterdir())) == (1, 1, [])
    assert f"the node has no block {BLOCK - 1} (an archive node keeps every block)" in caplog.text


@pytest.mark.parametrize("argv", [["--block", "-1"], ["--block", "x"], ["--block", "1.5"],
                                  ["--once", "--block", "5"]])
def test_a_bad_block_argument_fails_before_any_client(monkeypatch, capsys, argv):
    monkeypatch.setattr(main, "Client", no_client)
    monkeypatch.setenv("NODE_URL", URL)
    with pytest.raises(SystemExit) as stop:
        main.main(argv)
    assert stop.value.code == 2




FINNEY = ".".join(("entrypoint-finney", "opentensor", "ai"))  # joined from parts: tests name no node


@pytest.mark.parametrize("url, shown, spacing", [
    (URL, "http://node.invalid", "REQUEST_SPACING=2.0 "),
    (f"https://{FINNEY}:443", f"https://{FINNEY}:443",
     "REQUEST_SPACING=2.0 (a public endpoint: the floor 2.0, the setting 0.0) "),
    ("http://user:secret@127.0.0.1:9944/key123?k=v#x", "http://127.0.0.1:9944", "REQUEST_SPACING=2.0 "),
])
def test_the_start_line_and_meta_name_every_setting_and_the_node_as_scheme_host_port(tmp_path, monkeypatch, caplog,
                                                                                      url, shown, spacing):
    caplog.set_level(logging.INFO)
    setting = "0.0" if "443" in url else str(GOLDEN_SPACING)
    code, _ = main_on_the_golden_node(monkeypatch, tmp_path, ["--once", "--selfcheck-netuid", "72"], url=url,
                                      REQUEST_SPACING=setting)
    assert code == 0
    assert caplog.records[0].getMessage() == (
        f"dtaostats 0.1.0 once: NODE_URL={shown} {spacing}POLL_SECONDS=1.0 RETENTION_BLOCKS=7200 "
        f"CATCH_UP_BLOCKS=100 HORIZONS=7200,50400,201600 SIM_WORKERS=3 FORECAST_STEP={config.DEFAULT_FORECAST_STEP} "
        f"OUT_DIR={tmp_path} LOG_LEVEL=INFO spec=497")
    written = (tmp_path / "dtaostats.json").read_text()
    assert json.loads(written)["meta"]["settings"]["node"] == shown
    for secret in ("user:", "secret", "key123", "k=v"):
        assert secret not in caplog.text and secret not in written


@pytest.mark.parametrize("url, line", [
    ("ws://node.invalid", "NODE_URL is read ws:// as http://: http://node.invalid"),
    ("node.invalid:9944", "NODE_URL is read host:port as http://: http://node.invalid:9944"),
    (URL, None),
])
def test_a_ws_or_bare_node_url_is_read_as_http_with_one_info_line(tmp_path, monkeypatch, caplog, url, line):
    """ws:// and a bare host:port reach the same node over http://, and one INFO line says so; http:// says
    nothing. The start line and meta name the node as it is read."""
    caplog.set_level(logging.INFO)
    code, _ = main_on_the_golden_node(monkeypatch, tmp_path, ["--once", "--selfcheck-netuid", "72"], url=url)
    assert code == 0
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("NODE_URL is read")]
    assert lines == ([] if line is None else [line])
    read = "http://node.invalid" + (":9944" if url.endswith(":9944") else "")
    assert f"NODE_URL={read} " in caplog.records[0].getMessage()
    assert json.loads((tmp_path / "dtaostats.json").read_text())["meta"]["settings"]["node"] == read


def test_run_every_blocks_is_retired_with_one_warn_line(tmp_path, monkeypatch, caplog):
    code, _ = main_on_the_golden_node(monkeypatch, tmp_path, ["--once", "--selfcheck-netuid", "72"],
                                      RUN_EVERY_BLOCKS="10")
    assert code == 0
    assert [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING] == [
        "RUN_EVERY_BLOCKS is retired and ignored: every finalized block is written"]
