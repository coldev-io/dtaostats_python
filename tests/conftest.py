"""Shared fixtures, and the network guard: no test reaches a host other than this machine."""

import socket
import sys

import pytest

from dtaostats.rpc import Client
from .fakes import GOLDEN_SPACING, FakeClock, FakeNode

LOOPBACK = frozenset({"127.0.0.1", "::1", "localhost"})


def _audit(event, args):
    """A second layer under the guard below, for the whole test process: a Python audit hook, which sees name lookups
    and connections made below the patched functions. A lookup of, or a connection to, a host other than loopback
    raises; so does a network event raised with no arguments (the forecast tests check the hook that way, and match
    the text "network guard" in its message). Creating a socket reaches nothing and passes."""
    if not event.startswith(("socket.", "http.client.", "urllib.Request")):
        return
    if not args:
        raise RuntimeError(f"network guard: {event} refused")
    host = None
    if event == "socket.getaddrinfo":
        host = args[0]
    elif event == "socket.connect" and isinstance(args[1], tuple) and args[1]:
        host = args[1][0]
    if host is not None and (host.decode() if isinstance(host, bytes) else host) not in LOOPBACK:
        raise RuntimeError(f"network guard: {event} {host!r} refused: tests reach only loopback")


sys.addaudithook(_audit)

# The four long forecast tests (about 13 minutes together on one core): they run only with --slow.
SLOW = (
    "test_forecast.py::ForecastTests::test_day_network_conservation_and_determinism",
    "test_forecast.py::ForecastTests::test_public_contract_at_full_horizons",
    "test_entry.py::ForecastEntryTests::test_terminal_fields_at_configured_horizon",
    "test_sim_adapter.py::test_the_files_root_sale_is_the_forecasts_own_one_day_total",
)


def pytest_addoption(parser):
    parser.addoption("--slow", action="store_true", help="also run the four long forecast tests")


def pytest_collection_modifyitems(config, items):
    if config.getoption("--slow"):
        return
    skip = pytest.mark.skip(reason="a long forecast test: run it with --slow")
    for item in items:
        if item.nodeid.endswith(SLOW):
            item.add_marker(skip)


class NetworkBlocked(Exception):
    """A test tried to reach a host other than loopback. Not an OSError: Client's retry loop catches OSError and
    HTTPException only, so the first attempt fails the test, with no retry and no sleep."""


def _refuse_unless_loopback(host, what):
    name = host.decode() if isinstance(host, bytes) else host
    if name not in LOOPBACK:
        raise NetworkBlocked(f"{what} {host!r}: tests reach only 127.0.0.1, ::1 and localhost")


def _host(address):
    """The host of an AF_INET / AF_INET6 address; any other address (a Unix path) is refused as it is."""
    return address[0] if isinstance(address, tuple) and address else address


@pytest.fixture(scope="session", autouse=True)
def network_guard():
    """For the whole session: name lookups and connections to any other host raise NetworkBlocked, and NODE_URL
    is unset (a test that needs it sets its own)."""
    real_getaddrinfo, real_create_connection = socket.getaddrinfo, socket.create_connection
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex

    def getaddrinfo(host, *args, **kwargs):
        _refuse_unless_loopback(host, "getaddrinfo")
        return real_getaddrinfo(host, *args, **kwargs)

    def create_connection(address, *args, **kwargs):
        _refuse_unless_loopback(_host(address), "create_connection")
        return real_create_connection(address, *args, **kwargs)

    def connect(self, address):
        _refuse_unless_loopback(_host(address), "connect")
        return real_connect(self, address)

    def connect_ex(self, address):
        _refuse_unless_loopback(_host(address), "connect_ex")
        return real_connect_ex(self, address)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(socket, "getaddrinfo", getaddrinfo)
        patch.setattr(socket, "create_connection", create_connection)
        patch.setattr(socket.socket, "connect", connect)
        patch.setattr(socket.socket, "connect_ex", connect_ex)
        patch.delenv("NODE_URL", raising=False)
        yield


@pytest.fixture
def node():
    return FakeNode()


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def client(node, clock):
    return Client("http://node.invalid", spacing=GOLDEN_SPACING, post=node, clock=clock, sleep=clock.sleep)
