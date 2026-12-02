"""Run tests. The golden replay runs --once offline against the node recorded at block 9631888
(fakes.FakeNode, answered by key), with the per-subnet self-checks on the recorded netuid 72."""

import csv
import hashlib
import io
import json
import logging
from math import ceil

import pytest

from dtaostats import main, reads
from dtaostats.rpc import Client
from .fakes import (BLOCK, GOLDEN_CLOCK, GOLDEN_CSV_SHA256, GOLDEN_JSON_SHA256, SELFCHECK_NETUID, WRITE_TIME,
                    FakeClock, FakeNode)

URL = "http://node.invalid"
GLOBALS, MAPS = len(reads.GLOBALS), len(reads.SUBNET_ITEMS)  # 16 global keys, 47 per-subnet maps
# Requests per POST at golden block 2, from the key counts and one state_queryStorageAt per 2,048 keys: a first run
# (the head; 7 calls and the globals' and root's keys; 3 self-check calls and the 131 netuids' keys) and a later run
# (all 132 netuids' keys in POST 2)
FIRST = (1, 7 + ceil((GLOBALS + MAPS) / reads.QUERY_CHUNK), 3 + ceil(131 * MAPS / reads.QUERY_CHUNK))
LATER = (1, 7 + ceil((GLOBALS + 132 * MAPS) / reads.QUERY_CHUNK), 3)


class Stop(BaseException):
    """Ends a loop test: the loop catches Exception only."""


def golden_run(out_dir):
    node, clock = FakeNode(), FakeClock()
    client = Client(URL, post=node, clock=clock, sleep=clock.sleep)
    main.run(client, main.State(), str(out_dir), SELFCHECK_NETUID, now=lambda: WRITE_TIME)
    files = {name: (out_dir / name).read_bytes() for name in ("dtaostats.json", "dtaostats.csv")}
    return files, node


def test_golden_replay(tmp_path, caplog):
    caplog.set_level(logging.INFO)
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
    lines = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
    assert len(lines) == 2 * 7  # per run: 6 stage lines and the summary, at most 10 (r3 section 8)
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]  # no undefined ratio at golden 2
    # the client's clock moves only in the pacing waits, all inside the read stage (POSTs 2 and 3)
    assert lines[7:13] == ["stage=head s=0.000", "stage=read s=18.000", "stage=decode s=0.000",
                           "stage=selfcheck s=0.000", "stage=terms s=0.000", "stage=write s=0.000"]
    assert (FIRST, LATER) == ((1, 8, 7), (1, 11, 3))
    assert lines[13].startswith(f"block={BLOCK} spec=497 posts=3 reqs={sum(FIRST)} kb=")
    out = tmp_path / "b" / "dtaostats.json"
    assert lines[13].endswith(f" s=18.0 sim_s=0.0 step=1 subnets=128 selfcheck=ok out={out}")


def test_the_trading_price_is_the_chains_spot_bits_over_2_64(tmp_path):
    """gpt-1 fn 1/14 SHOULD 2: in both golden-2 files, on all 128 rows, the legacy trading_price (JSON key and CSV
    column) is the float of observed.trading_price_bits / 2^64, the chain's U64F64 spot (chain.amm.spot)."""
    files, _ = golden_run(tmp_path)
    doc = json.loads(files["dtaostats.json"])
    rows = [doc[key] for key in doc if key.startswith("sn")]
    assert sum(row["trading_price"] == int(row["observed"]["trading_price_bits"]) / 2**64 for row in rows) == 128
    table = list(csv.DictReader(io.StringIO(files["dtaostats.csv"].decode())))
    assert sum(float(row["trading_price"]) == int(row["observed.trading_price_bits"]) / 2**64
               for row in table) == len(table) == 128


def test_a_stage_line_carries_the_seconds_of_its_own_stage(caplog):
    caplog.set_level(logging.INFO)
    ticks = iter([5.0, 6.5, 6.75])
    stages = main.Stages(lambda: next(ticks))
    stages.done("head")
    stages.done("read")
    assert [r.getMessage() for r in caplog.records] == ["stage=head s=1.500", "stage=read s=0.250"]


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


def test_a_run_is_skipped_when_the_head_has_not_moved(node, client, tmp_path, caplog):
    caplog.set_level(logging.INFO)
    main.run(client, main.State(block_hash=node.head), str(tmp_path))
    assert client.posts == 1
    assert list(tmp_path.iterdir()) == []
    assert [(r.levelname, r.getMessage().split()[0]) for r in caplog.records] == [
        ("INFO", "stage=head"), ("WARNING", "skipped")]


def test_a_spec_change_is_logged_and_the_run_goes_on(client, tmp_path, caplog):
    state = main.State(spec_version=496)
    main.run(client, state, str(tmp_path), SELFCHECK_NETUID)
    assert "spec change 496 -> 497" in caplog.text
    assert state.spec_version == 497
    assert (tmp_path / "dtaostats.json").exists()


def test_the_pacing_window_carries_from_one_run_to_the_next(node, client, clock, tmp_path, caplog):
    """One client per process: the next run's first POST waits out the last POST of the run before. Each run's
    meta.requests and its summary line's reqs= are the requests that run sent, a first run's and a later run's."""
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
    summaries = [r.getMessage() for r in caplog.records if r.getMessage().startswith("block=")]
    assert [line.split(" reqs=")[1].split()[0] for line in summaries] == ["16", "15"]


def test_the_loop_keeps_every_post_inside_the_pacing(tmp_path):
    node, clock = FakeNode(), FakeClock()
    starts = []

    def post(url, body):
        batch = json.loads(body)
        if len(starts) == 12:
            raise Stop
        if batch[0]["method"] == "chain_getFinalizedHead":
            node.head = f"0x{len(starts):064x}"  # a new head every run, so no run is skipped
        starts.append((clock(), len(batch)))
        return node(url, body)

    with pytest.raises(Stop):
        main.loop(Client(URL, post=post, clock=clock, sleep=clock.sleep), str(tmp_path), 10, SELFCHECK_NETUID)
    assert [n for _, n in starts] == [*FIRST] + [*LATER] * 3
    for (start, requests), (next_start, _) in zip(starts, starts[1:]):
        assert next_start - start >= 2.0 * requests
    assert [start for start, n in starts if n == 1] == [0.0, 120.0, 240.0, 360.0]


def no_client(url):
    raise AssertionError("no client may be made")


@pytest.mark.parametrize("every", ["1", "2", "9", "0", "-10", "ten", "10.5", ""])
def test_run_every_blocks_below_ten_fails_before_any_read(monkeypatch, capsys, every):
    monkeypatch.setattr(main, "Client", no_client)
    monkeypatch.setenv("NODE_URL", URL)
    monkeypatch.setenv("RUN_EVERY_BLOCKS", every)
    with pytest.raises(SystemExit) as stop:
        main.main([])
    assert stop.value.code == 2
    assert "RUN_EVERY_BLOCKS must be a whole number of at least 10" in capsys.readouterr().err


@pytest.mark.parametrize("value", [None, "", "  ", "ws://x", "http://", "node.invalid:443", " http://node.invalid",
                                   "http://node.invalid "])
def test_no_node_url_fails_before_any_client_is_made(monkeypatch, capsys, value):
    """R-NET: the code has no default node. Unset, empty, blank, another scheme, or white space around a URL:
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
    assert "NODE_URL must name a subtensor node, http:// or https://; the program has no default" in err
    if value and value.strip() not in ("", "http://"):  # "http://" is part of the message itself
        assert value.strip() not in err
    assert not hasattr(main, "DEFAULT_NODE_URL")


@pytest.mark.parametrize("status, code", [(200, 0), (429, 1)])
def test_once_exit_code(tmp_path, monkeypatch, status, code):
    node, clock = FakeNode(), FakeClock()
    made = []

    def post(url, body):
        return node(url, body) if status == 200 else (status, b"")

    def client(url):
        made.append(url)
        return Client(url, post=post, clock=clock, sleep=clock.sleep)

    monkeypatch.setattr(main, "Client", client)
    monkeypatch.setenv("NODE_URL", URL)
    monkeypatch.setenv("OUT_DIR", str(tmp_path))
    monkeypatch.setenv("RUN_EVERY_BLOCKS", "10")
    assert main.main(["--once", "--selfcheck-netuid", str(SELFCHECK_NETUID)]) == code
    assert made == [URL]  # the given URL is the one used
    assert (tmp_path / "dtaostats.json").exists() == (code == 0)
