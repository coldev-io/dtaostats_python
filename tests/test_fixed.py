from dtaostats.fixed import block_emission_for_issuance
from dtaostats.balancer import calculate_price, PERQUINTILL

def test_block_emission_halving_steps():
    # Below half-supply: 1 TAO/block (1e9 rao). At/above: halves.
    assert block_emission_for_issuance(0) == 1_000_000_000
    assert block_emission_for_issuance(10_000_000_000_000_000) == 1_000_000_000      # <10.5e15
    assert block_emission_for_issuance(11_000_000_000_000_000) == 500_000_000        # >10.5e15 -> halved
    assert block_emission_for_issuance(21_000_000_000_000_000) == 0                  # cap

def test_balancer_price_equal_weights():
    # Equal weights -> price = tao/alpha.
    p = calculate_price(PERQUINTILL // 2, 2_000_000, 1_000_000)   # alpha=2e6, tao=1e6
    assert abs(p / 2**64 - 0.5) < 1e-9
