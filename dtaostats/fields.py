"""Function 1 of the module design (gpt-1 T1 e919e0768f31): the direct fields of the decoded snapshot at H.

snapshot_fields reads and decodes nothing: it names the values reads.snapshot decoded.
"""

from .chain.etao import canonical_weights

# Function 1: name -> the snapshot field (storage item) it is, unchanged (rao, or raw fixed-point bits).
DIRECT = {
    "registered_at": "NetworkRegisteredAt",
    "mechanism": "SubnetMechanism",
    "tempo": "Tempo",
    "last_step": "LastMechansimStepBlock",
    "tao_in": "SubnetTAO",
    "alpha_in": "SubnetAlphaIn",
    "alpha_out": "SubnetAlphaOut",
    "alpha_burned": "AlphaAssets.AlphaBurned",
    "alpha_protocol": "SubnetProtocolAlpha",
    "quote": "Swap.SwapBalancer",  # Perquintill parts of 10^18
    "fee_rate": "Swap.FeeRate",
    "tao_reservoir": "Swap.BalancerTaoReservoir",
    "alpha_reservoir": "Swap.BalancerAlphaReservoir",
    "emission_enabled": "SubnetEmissionEnabled",
    "root_prop": "RootProp",  # U96F32 bits, the last hook write
    "moving_price": "SubnetMovingPrice",  # I96F32 bits
    "miner_burned": "MinerBurned",  # U96F32 bits
    "last_pool_tao": "SubnetTaoInEmission",
    "last_pool_alpha": "SubnetAlphaInEmission",
    "last_participant_alpha": "SubnetAlphaOutEmission",
    "last_chain_buy_tao": "SubnetExcessTao",
    "root_sell_tao": "SubnetRootSellTao",
    "pending_server": "PendingServerEmission",
    "pending_validator": "PendingValidatorEmission",
    "pending_root_alpha": "PendingRootAlphaDivs",
    "pending_owner": "PendingOwnerCut",
    "pending_gamma": "PendingGammaEmission",
}


def not_started(snapshot):
    """Netuids with FirstEmissionBlockNumber None AND SubtokenEnabled false: no row, as on the site."""
    return sorted(netuid for netuid, values in snapshot.subnets.items()
                  if values["FirstEmissionBlockNumber"] is None and not values["SubtokenEnabled"])


def subnet_fields(values):
    """One subnet's direct fields at H: its decoded storage values under the names above, plus
    miner_slot = the miner slot of SubnetEmissionWeights in u64::MAX parts (the default vector when absent,
    a short vector zero-padded: subnets/emission_weights.rs:256,284-290)."""
    row = {name: values[field] for name, field in DIRECT.items()}
    weights = values["SubnetEmissionWeights"]
    row["miner_slot"] = (canonical_weights() if weights is None else (tuple(weights) + (0,) * 5)[:5])[4]
    return row


def snapshot_fields(snapshot):
    """Function 1: {netuid: subnet_fields} of the started non-root subnets at H, in netuid order.

    The not-started subnets (not_started) are left out, as on the site. System.Events is not folded:
    the standard-library decoder cannot decode the event enum without the runtime metadata.
    """
    skip = set(not_started(snapshot))
    return {netuid: subnet_fields(values)
            for netuid, values in sorted(snapshot.subnets.items()) if netuid not in skip}
