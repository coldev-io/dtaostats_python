"""No code falls back to a node, and no test can reach one.

The code has no default node: the one deploy default is the NODE_URL line of docker-compose.yml, the subtensor node
on the same machine. The public entrypoint is named in one place, the pacing floor's rule in dtaostats/rpc.py, and
never as a URL. Every Client the tests build has a fake transport or the loopback server, and the session guard in
conftest.py stops any other connection on its first attempt. The suite also runs in a container with
--network none.
"""

import ast
import os
import socket
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from dtaostats.rpc import Client, http_post
from .conftest import LOOPBACK, NetworkBlocked
from .test_rpc import Loopback

REPO = Path(__file__).resolve().parents[1]
TESTS = REPO / "tests"
# joined from parts: this file is no second place that names them
HOST = ".".join(("entrypoint-finney", "opentensor", "ai"))
DOMAIN = HOST.split(".", 1)[1]
ADDRESS = f"https://{HOST}:443"
LOCAL_NODE = "http://127.0.0.1:9944"  # the subtensor node's RPC port on the same machine
GUARD_TEST = "test_a_client_with_the_real_post_stops_at_the_guard_on_its_first_post"


COMPOSE_LINE = '      NODE_URL: "${NODE_URL-' + LOCAL_NODE + '}"'
PUBLIC_LINE = f'PUBLIC_ENTRYPOINT = "{HOST}"'
# Never committed, so never scanned: skipped by these names only. Any other directory, a new committed
# dot-directory (.github/, ...) included, is scanned.
SKIP = frozenset({".git", ".deps", ".pytest_cache", ".tmp", "__pycache__"})


def files(top):
    """Every file under top, the SKIP directories left out."""
    for root, dirs, names in os.walk(top):
        dirs[:] = sorted(d for d in dirs if d not in SKIP)
        yield from (Path(root) / name for name in sorted(names))


def places(top, host=HOST):
    """The files under top that name this host."""
    return [path.relative_to(top).as_posix() for path in files(top) if host.encode() in path.read_bytes()]


def test_the_public_entrypoint_is_named_once_in_the_pacing_floor_and_the_default_node_is_local():
    """The entrypoint is the one name in the public domain that any file holds: the domain rule covers the rest."""
    for name in (HOST, "." + DOMAIN):
        assert places(REPO, name) == ["dtaostats/rpc.py"], name
    rpc_lines = (REPO / "dtaostats" / "rpc.py").read_text().splitlines()
    assert [line for line in rpc_lines if DOMAIN in line] == [PUBLIC_LINE]
    compose = (REPO / "docker-compose.yml").read_text().splitlines()
    assert [line for line in compose if "NODE_URL-" in line] == [COMPOSE_LINE]


def test_the_scan_reads_new_dot_directories_and_skips_only_the_uncommitted_ones(tmp_path):
    """A committed .github/ (or any other dot-directory) naming a public host is a second place and is found."""
    (tmp_path / "docker-compose.yml").write_text(f"url: {ADDRESS}\n")
    for folder in (".github/workflows", *SKIP):
        (tmp_path / folder).mkdir(parents=True)
        (tmp_path / folder / "x.yml").write_text(f"url: {ADDRESS}\n")
    assert sorted(places(tmp_path)) == [".github/workflows/x.yml", "docker-compose.yml"]


def test_the_package_names_no_server():
    sources = list(files(REPO / "dtaostats"))
    assert len([path for path in sources if path.suffix == ".py"]) >= 10
    for path in sources:
        text = path.read_text()
        assert "http://" not in text and "https://" not in text, path


def _calls(path):
    """(top-level definition name, Call node) for every call in one test module."""
    for top in ast.parse(path.read_text(), str(path)).body:
        for node in ast.walk(top):
            if isinstance(node, ast.Call):
                yield getattr(top, "name", "<module>"), node


def _named(call, name):
    func = call.func
    return (isinstance(func, ast.Name) and func.id == name) or (isinstance(func, ast.Attribute) and func.attr == name)


def test_every_client_in_the_tests_has_a_fake_post_or_the_loopback_server():
    """An AST walk of tests/*.py. Each Client(...) passes post= (a fake transport), or is test_rpc.py's
    Client(server.url) on its Loopback (127.0.0.1), or is the guard test of this file. Each test that calls
    main.main first replaces main.Client with monkeypatch.setattr(main, "Client", ...)."""
    kinds = []
    for path in sorted(TESTS.glob("*.py")):
        calls = list(_calls(path))
        for owner, call in calls:
            if not _named(call, "Client"):
                continue
            if any(keyword.arg == "post" for keyword in call.keywords):
                kinds.append("fake post")
            elif path.name == "test_rpc.py" and ast.unparse(call.args[0]) == "server.url":
                kinds.append("loopback")
            else:
                assert (path.name, owner) == ("test_network.py", GUARD_TEST), f"{path.name}: {ast.unparse(call)}"
                kinds.append("guard test")
        for owner in {owner for owner, call in calls if ast.unparse(call.func) == "main.main"}:
            assert any(ast.unparse(call).startswith("monkeypatch.setattr(main, 'Client', ")
                       for name, call in calls if name == owner), f"{path.name}: {owner}"
    assert sorted(kinds) == ["fake post"] * 29 + ["guard test", "loopback"]
    server = Loopback(200)
    try:
        assert urlsplit(server.url).hostname == "127.0.0.1"
    finally:
        server.close()


def test_the_guard_refuses_every_host_but_loopback():
    assert LOOPBACK == frozenset({"127.0.0.1", "::1", "localhost"})  # exactly these: no extra host gets through
    assert not issubclass(NetworkBlocked, OSError)
    with pytest.raises(NetworkBlocked):
        socket.create_connection(("192.0.2.1", 443))
    with pytest.raises(NetworkBlocked):
        socket.getaddrinfo("node.invalid", 443)
    with socket.socket() as sock:
        with pytest.raises(NetworkBlocked):
            sock.connect(("192.0.2.1", 443))
        with pytest.raises(NetworkBlocked):
            sock.connect_ex(("192.0.2.1", 443))


def test_a_client_with_the_real_post_stops_at_the_guard_on_its_first_post(clock):
    client = Client("https://node.invalid", clock=clock, sleep=clock.sleep)
    with pytest.raises(NetworkBlocked):
        client.call("chain_getFinalizedHead")
    assert (client.posts, clock.sleeps) == (1, [])  # no retry, no sleep


def test_the_loopback_server_still_answers_under_the_guard():
    server = Loopback(200, b"[]")
    try:
        assert http_post(server.url, b"[]") == (200, b"[]")
    finally:
        server.close()
    assert len(server.seen) == 1


def test_no_test_runs_with_node_url_set():
    assert "NODE_URL" not in os.environ
