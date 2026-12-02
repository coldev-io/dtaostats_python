"""Online check: the one-block replay at the node's current finalised head.

Run with: DTAOSTATS_ONLINE=1 pytest tests/test_online.py   (NODE_URL picks the node)
"""

import asyncio
import os

import pytest

from dtaostats import emission as em
from dtaostats.chain import ChainReader
from dtaostats.model import RAO, decode

pytestmark = [
    pytest.mark.online,
    pytest.mark.skipif(os.environ.get("DTAOSTATS_ONLINE") != "1", reason="set DTAOSTATS_ONLINE=1"),
]
NODE_URL = os.environ.get("NODE_URL", "wss://entrypoint-finney.opentensor.ai:443")


async def two_blocks():
    async with ChainReader(NODE_URL) as reader:
        head, _ = await reader.block_hash()
        return decode(await reader.snapshot(head - 1)), decode(await reader.snapshot(head))


def test_one_block_replay_live():
    before, after = asyncio.run(two_blocks())
    emissions = em.subnet_emissions(before, after.block)
    assert sum(emissions.values()) == pytest.approx(em.emission_for_issuance(before.total_issuance))
    for n, e in emissions.items():
        s0, s1 = before.subnets[n], after.subnets[n]
        tao = s1.tao_in_emission + s1.excess_tao + (s1.tao_reservoir - s0.tao_reservoir)
        assert e == pytest.approx(tao, abs=3 / RAO), n
        assert em.subnet_terms(before, s0, e).excess_tao == pytest.approx(s1.excess_tao, abs=2 / RAO), n
