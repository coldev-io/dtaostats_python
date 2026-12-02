"""Self-checks (r3 section 7.4): the chain's own runtime answers at H against the storage read at H.

Checked: the per-subnet emission weights (get_subnet_emission_weights = the stored
SubnetEmissionWeights, or its v497 default). Read and decoded but not compared yet (no local model):
get_subnet_to_prune, sim_swap_tao_for_alpha, sim_swap_alpha_for_tao.
"""


def check(snapshot):
    """(netuid, [mismatch texts]); each text names the check and both values."""
    mismatches = []
    netuid = snapshot.selfcheck.get("netuid")
    if netuid is not None:
        info = snapshot.selfcheck["emission_weights"]
        stored = snapshot.subnets.get(netuid, {}).get("SubnetEmissionWeights")
        api = None if info is None else tuple(info["weights"])
        if api != stored:
            mismatches.append(f"emission_weights sn{netuid}: api {api} stored {stored}")
    return netuid, mismatches
