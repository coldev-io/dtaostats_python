"""The settings: one module reads and checks them all, and a bad value stops the program with one line, exit 2, before
any client is made."""

import re

import pytest

from dtaostats import config, main

URL = "http://node.invalid"


def load(tmp_path, **env):
    return config.load({"NODE_URL": URL, "OUT_DIR": str(tmp_path), **env})


def test_the_defaults(tmp_path):
    assert load(tmp_path) == config.Config(
        node_url=URL, request_spacing=0.0, poll_seconds=1.0, retention_blocks=7200,
        horizons=(7200, 50400, 201600), out_dir=str(tmp_path), log_level="INFO", catch_up_blocks=100,
        sim_workers=3)
    assert config.DEFAULTS == {"REQUEST_SPACING": "0.0", "POLL_SECONDS": "1.0", "RETENTION_BLOCKS": "7200",
                               "CATCH_UP_BLOCKS": "100", "HORIZONS": "7200,50400,201600", "SIM_WORKERS": "3",
                               "FORECAST_STEP": str(config.DEFAULT_FORECAST_STEP), "OUT_DIR": "/data",
                               "LOG_LEVEL": "INFO"}
    assert load(tmp_path).forecast_step == config.DEFAULT_FORECAST_STEP


@pytest.mark.parametrize("value", ["1", "2", "1800", "201600"])
def test_forecast_step_takes_any_whole_number_of_blocks_from_1(tmp_path, value):
    assert load(tmp_path, FORECAST_STEP=value).forecast_step == int(value)


@pytest.mark.parametrize("value", ["1", "2", "3"])
def test_sim_workers_takes_1_to_3(tmp_path, value):
    assert load(tmp_path, SIM_WORKERS=value).sim_workers == int(value)


@pytest.mark.parametrize("miner_sell", ["all", "none"])
def test_a_selling_pair_with_no_forecast_scenario_exits_2_with_one_line_and_no_client(tmp_path, monkeypatch, capsys,
                                                                                       miner_sell):
    """ROOT_SELL=none is refused at start with either MINER_SELL: this release runs no scenario where root keeps its
    alpha."""
    monkeypatch.setattr(main, "Client", no_client)
    env = {"NODE_URL": URL, "OUT_DIR": str(tmp_path), "ROOT_SELL": "none", "MINER_SELL": miner_sell}
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit) as stop:
        main.main(["--once"])
    assert stop.value.code == 2
    assert capsys.readouterr().err == ("python -m dtaostats: ROOT_SELL=none is not supported: this release runs no "
                                       "scenario where root keeps its alpha; use ROOT_SELL=all\n")


def test_good_values(tmp_path):
    settings = load(tmp_path, REQUEST_SPACING="3", POLL_SECONDS="0.25", RETENTION_BLOCKS="0", HORIZONS="1",
                    CATCH_UP_BLOCKS="1",
                    LOG_LEVEL="debug")
    assert (settings.request_spacing, settings.poll_seconds, settings.retention_blocks, settings.horizons,
            settings.log_level, settings.catch_up_blocks) == (3.0, 0.25, 0, (1,), "DEBUG", 1)
    assert load(tmp_path, HORIZONS="10,20,30000", REQUEST_SPACING="60").horizons == (10, 20, 30000)


def test_the_catch_up_bound_is_at_most_one_day_of_blocks(tmp_path):
    """A node that is not an archive node keeps only recent states, so a larger bound would only fail at the oldest
    block on each pass; 7,200 is accepted, 7,201 refused (test_a_bad_value_exits_2_with_one_line_and_no_client)."""
    assert load(tmp_path, CATCH_UP_BLOCKS="7200").catch_up_blocks == config.MAX_CATCH_UP == 7200


BAD = [
    ("REQUEST_SPACING", value, "REQUEST_SPACING must be a number of seconds from 0 up to 60") for value in
    ("", " ", "-1", "-0.5", "nan", "inf", "60.5", "two", "0x10")
] + [
    ("POLL_SECONDS", value, "POLL_SECONDS must be a number of seconds above 0 up to 60") for value in
    ("", "0", "0.0", "-1", "nan", "inf", "61", "one")
] + [
    ("RETENTION_BLOCKS", value, "RETENTION_BLOCKS must be a whole number of blocks (0 or more)") for value in
    ("", "-1", "1.5", "7e3", " 7200", "x", "+5")
] + [
    ("CATCH_UP_BLOCKS", value, "CATCH_UP_BLOCKS must be a whole number of blocks (1 to 7200)") for value in
    ("", "0", "-1", "1.5", "x", "7201", "100000")
] + [
    ("HORIZONS", value, "HORIZONS must be positive whole block counts, comma-separated and strictly increasing")
    for value in ("", "0", "0,7200", "7200,7200", "50400,7200", "7200,", ",7200", "7200;50400", "7200, 50400",
                  "-7200", "7200.5", "a")
] + [
] + [
    ("SIM_WORKERS", value, "SIM_WORKERS must be 1, 2 or 3 (the forecast's three scenarios)")
    for value in ("", "0", "4", "-1", "1.0", " 3", "x")
] + [
    ("FORECAST_STEP", value, "FORECAST_STEP must be a whole number of blocks (1 or more)")
    for value in ("", "0", "-1", "1.5", "1e3", " 1800", "+5", "x")
] + [
    ("OUT_DIR", "", "OUT_DIR must be an existing directory"),
    ("OUT_DIR", "/no/such/folder", "OUT_DIR must be an existing directory"),
    ("LOG_LEVEL", "LOUD", "LOG_LEVEL must be one of DEBUG, INFO, WARNING, ERROR, CRITICAL"),
    ("LOG_LEVEL", "", "LOG_LEVEL must be one of DEBUG, INFO, WARNING, ERROR, CRITICAL"),
]


@pytest.mark.parametrize("name, value, message", BAD, ids=[f"{name}={value!r}" for name, value, _ in BAD])
def test_a_bad_value_exits_2_with_one_line_and_no_client(tmp_path, monkeypatch, capsys, name, value, message):
    with pytest.raises(config.ConfigError, match=re.escape(message)):
        load(tmp_path, **{name: value})
    monkeypatch.setattr(main, "Client", no_client)
    monkeypatch.setenv("NODE_URL", URL)
    monkeypatch.setenv("OUT_DIR", str(tmp_path))
    monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit) as stop:
        main.main(["--once"])
    assert stop.value.code == 2
    err = capsys.readouterr().err
    assert err == f"python -m dtaostats: {message}, not {value!r}\n"  # one line, naming the setting and the value


def no_client(url, spacing=None):
    raise AssertionError("no client may be made")


@pytest.mark.parametrize("given, read, why", [
    ("http://127.0.0.1:9944", "http://127.0.0.1:9944", None),
    ("https://node.example:443/rpc", "https://node.example:443/rpc", None),
    ("ws://127.0.0.1:9944", "http://127.0.0.1:9944", "ws:// as http://"),
    ("wss://node.example:443", "https://node.example:443", "wss:// as https://"),
    ("0:9944", "http://0:9944", "host:port as http://"),
    ("127.0.0.1:9944", "http://127.0.0.1:9944", "host:port as http://"),
    ("localhost:9944", "http://localhost:9944", "host:port as http://"),
    ("[::1]:9944", "http://[::1]:9944", "host:port as http://"),
    ("0:65535", "http://0:65535", "host:port as http://"),
])
def test_node_url_reads_http_ws_and_a_bare_host_port(given, read, why):
    assert config.node_url(given) == read
    assert config.read_as(given) == why


@pytest.mark.parametrize("given", [None, "", " ", "ftp://x", "WS://x", "ws://", "wss://", "http:/x", ":9944",
                                   "0:", "0:0", "0:65536", "0:9944/x", "0:9944 ", "0 :9944", "node", "[::1]",
                                   "user@0:9944"])
def test_node_url_refuses_every_other_form(given):
    assert config.node_url(given) is None
    assert config.read_as(given) is None


def test_node_url_has_no_default_and_is_checked_first(tmp_path):
    with pytest.raises(config.ConfigError, match="NODE_URL must name a subtensor node"):
        config.load({"OUT_DIR": "", "HORIZONS": "x"})
    assert "NODE_URL" not in config.DEFAULTS


@pytest.mark.parametrize("url, shown", [
    ("http://127.0.0.1:9944", "http://127.0.0.1:9944"),
    ("http://127.0.0.1:9944/", "http://127.0.0.1:9944"),
    ("http://[::1]:9944", "http://[::1]:9944"),
    ("https://user:secret@node.example:443/", "https://node.example:443"),
    ("https://node.example/rpc/key123", "https://node.example"),
    ("https://node.example?key=123#x", "https://node.example"),
])
def test_the_logs_and_meta_show_the_node_as_scheme_host_port_only(url, shown):
    assert config.shown(url) == shown
