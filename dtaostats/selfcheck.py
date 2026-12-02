"""Self-checks (r3 section 7.4): the chain's own runtime answers at H against what this program computes
from the storage read at H, with the chain's integer arithmetic (dtaostats.chain).

Every run: current_alpha_price_all = the floored spot price of every subnet, root included
(chain.amm.spot, runtime/src/lib.rs:2898-2907); get_block_emission = chain.emission.schedule(TotalIssuance)
(coinbase/block_emission.rs:21-80). One subnet a run, in rotation: get_subnet_emission_weights = the stored
SubnetEmissionWeights (or its v497 default). Read and decoded but not compared yet (no local model):
get_subnet_to_prune, sim_swap_tao_for_alpha, sim_swap_alpha_for_tao.
"""

from .chain.amm import Pool, spot
from .chain.emission import schedule
from .chain.fixed import U64_MAX

RAO = 10**9


def alpha_price(values):
    """The chain's current_alpha_price for one subnet: the U64F64 spot x 1e9, floored, capped at u64."""
    return min(U64_MAX, spot_bits(values) * RAO >> 64)


def spot_bits(values):
    """The U64F64 spot price (TAO per alpha) of one subnet's pool, as the chain computes it."""
    pool = Pool(values["SubnetTAO"], values["SubnetAlphaIn"], values["Swap.SwapBalancer"])
    return spot(values["SubnetMechanism"], pool)


def check(snapshot):
    """(netuid of the per-subnet checks, [mismatch texts]); each text names the check and both values."""
    mismatches = []
    pools = {0: snapshot.root, **snapshot.subnets}
    for netuid in sorted(set(snapshot.alpha_prices) | set(pools)):
        api = snapshot.alpha_prices.get(netuid)
        own = alpha_price(pools[netuid]) if netuid in pools else None
        if api != own:
            mismatches.append(f"alpha_price sn{netuid}: api {api} computed {own}")
    own = schedule(snapshot.globals["TotalIssuance"])
    if snapshot.block_emission != own:
        mismatches.append(f"block_emission: api {snapshot.block_emission} computed {own}")
    netuid = snapshot.selfcheck.get("netuid")
    if netuid is not None:
        info = snapshot.selfcheck["emission_weights"]
        stored = snapshot.subnets.get(netuid, {}).get("SubnetEmissionWeights")
        api = None if info is None else tuple(info["weights"])
        if api != stored:
            mismatches.append(f"emission_weights sn{netuid}: api {api} stored {stored}")
    return netuid, mismatches
