import pytest

from dtaostats.rpc import Client
from .fakes import FakeClock, FakeNode


@pytest.fixture
def node():
    return FakeNode()


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def client(node, clock):
    return Client("http://node.invalid", post=node, clock=clock, sleep=clock.sleep)
