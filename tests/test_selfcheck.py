import pytest

from dtaostats import reads, selfcheck
from dtaostats.chain.fixed import U64_MAX

from .fakes import SELFCHECK_NETUID


@pytest.fixture
def snap(node, client):
    return reads.snapshot(reads.fetch(client, node.head, (), SELFCHECK_NETUID))


def test_the_golden_block_passes_every_check(snap):
    """9631888: 132 alpha prices (root included), the block emission and SN72's weights all agree."""
    assert len(snap.alpha_prices) == 132
    assert selfcheck.check(snap) == (SELFCHECK_NETUID, [])


def test_the_price_check_is_the_floored_spot():
    values = {"SubnetTAO": 300, "SubnetAlphaIn": 1000, "Swap.SwapBalancer": 4 * 10**17, "SubnetMechanism": 1}
    assert selfcheck.alpha_price(values) == ((3 << 63) * ((300 << 64) // 1000) >> 64) * 10**9 >> 64
    assert selfcheck.alpha_price({**values, "SubnetMechanism": 0}) == 10**9  # a stable pool is 1 TAO
    assert selfcheck.alpha_price({**values, "SubnetTAO": U64_MAX, "SubnetAlphaIn": 1}) == U64_MAX


def test_a_price_off_by_one_rao_is_a_mismatch(snap):
    snap.alpha_prices[5] += 1
    netuid, mismatches = selfcheck.check(snap)
    assert mismatches == [f"alpha_price sn5: api {snap.alpha_prices[5]} computed {snap.alpha_prices[5] - 1}"]


def test_a_missing_or_extra_price_is_a_mismatch(snap):
    del snap.alpha_prices[7]
    snap.alpha_prices[999] = 1
    assert selfcheck.check(snap)[1] == ["alpha_price sn7: api None computed " + str(
        selfcheck.alpha_price(snap.subnets[7])), "alpha_price sn999: api 1 computed None"]


def test_a_block_emission_off_by_one_rao_is_a_mismatch(snap):
    wrong = reads.Snapshot(**{**snap.__dict__, "block_emission": snap.block_emission + 1})
    assert selfcheck.check(wrong)[1] == ["block_emission: api 500000001 computed 500000000"]
