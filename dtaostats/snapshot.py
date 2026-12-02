"""Acquire the complete aggregate state needed by the external model."""

import hashlib
import logging
import math
import re
import time

from .storage import decode, prefix, schema, storage_key

LOG = logging.getLogger(__name__)


def acquire(rpc, block=None):
    started = time.monotonic()
    if block is None:
        block_hash = rpc.call("chain_getFinalizedHead", [])
    elif re.fullmatch(r"0x[0-9a-fA-F]{64}", str(block)):
        block_hash = block
    else:
        number = int(block)
        if number < 0:
            raise ValueError("Block must be nonnegative")
        block_hash = rpc.call("chain_getBlockHash", [number])
    if not block_hash:
        raise ValueError("Block not found")
    version, header, genesis = rpc.batch([
        ("state_getRuntimeVersion", [block_hash]), ("chain_getHeader", [block_hash]),
        ("chain_getBlockHash", [0]),
    ])
    spec = schema()
    if version["specName"] != "node-subtensor" or version["specVersion"] != spec["spec_version"]:
        raise ValueError(f"Unsupported runtime {version['specName']}/{version['specVersion']}; update and validate the schema first")
    network_keys = rpc.keys("0x" + prefix("SubtensorModule", "NetworksAdded").hex(), block_hash)
    active = rpc.storage(network_keys, block_hash)
    netuids = sorted(int.from_bytes(bytes.fromhex(key[-4:]), "little")
                     for key in network_keys if active[key] == "0x01" and key[-4:] != "0000")
    if not netuids:
        raise ValueError("No live subnets at this block")
    fields = [(name, field, None) for name, field in spec["globals"].items()]
    fields += [(name, field, netuid) for netuid in netuids for name, field in spec["subnets"].items()]
    keys = list(dict.fromkeys(storage_key(field, netuid) for _, field, netuid in fields if not field.get("constant")))
    raw = rpc.storage(keys, block_hash)
    globals_, subnets = {}, {uid: {"netuid": uid} for uid in netuids}
    for name, field, uid in fields:
        target = globals_ if uid is None else subnets[uid]
        target[name] = field["default"] if field.get("constant") else decode(raw[storage_key(field, uid)], field)
    for subnet in subnets.values():
        # get_alpha_issuance uses reserves + gross outstanding + reservoir, not
        # AlphaAssets.TotalAlphaIssuance (which has a different historical baseline).
        subnet["issuance"] = subnet["alpha_in"] + subnet["alpha_out"] + subnet["alpha_reservoir"]
    snapshot = {
        "schema_version": 1,
        "source": {"block": int(header["number"], 16), "block_hash": block_hash,
                   "genesis_hash": genesis, "spec_version": version["specVersion"],
                   "timestamp": globals_.pop("timestamp") / 1000,
                   "runtime_source": spec["runtime_source"], "finalized_head_requested": block is None},
        "globals": globals_, "subnets": list(subnets.values()),
        "acquisition": {"http_requests": rpc.requests, "response_bytes": rpc.bytes_received,
                        "seconds": round(time.monotonic() - started, 6),
                        "storage_sha256": hashlib.sha256(__import__("json").dumps(raw, sort_keys=True).encode()).hexdigest()},
        "raw_storage": raw,
    }
    validate(snapshot)
    LOG.info("Snapshot block=%s subnets=%s http_requests=%s seconds=%.3f", snapshot["source"]["block"],
             len(netuids), rpc.requests, snapshot["acquisition"]["seconds"])
    return snapshot


def validate(snapshot):
    spec = schema()
    if snapshot.get("schema_version") != 1 or snapshot["source"]["spec_version"] != 497:
        raise ValueError("Unsupported snapshot schema or runtime")
    def finite(value):
        if isinstance(value, dict):
            return all(finite(v) for v in value.values())
        if isinstance(value, list):
            return all(finite(v) for v in value)
        return not isinstance(value, float) or math.isfinite(value)
    if not finite(snapshot):
        raise ValueError("Snapshot contains nonfinite numbers")
    if set(spec["globals"]) - {"timestamp"} - set(snapshot["globals"]):
        raise ValueError("Snapshot is missing global fields")
    seen = set()
    for subnet in snapshot["subnets"]:
        uid = subnet["netuid"]
        if not isinstance(uid, int) or not 1 <= uid <= 65535 or uid in seen:
            raise ValueError("Invalid or duplicate subnet ID")
        seen.add(uid)
        if set(spec["subnets"]) - set(subnet):
            raise ValueError(f"Subnet {uid} is missing fields")
        if len(subnet["weights"]) != 5 or any(w < 0 for w in subnet["weights"]):
            raise ValueError("Invalid emission weights")
        if abs(sum(subnet["weights"]) + sum(x[1] for x in subnet["gamma_shares"]) - 1) > 1e-10:
            raise ValueError("Emission weights and gamma shares must sum to one")
        if not 0.01 <= subnet["quote_weight"] <= 0.99:
            raise ValueError("Invalid Balancer weight")
        for name in ("tao", "alpha_in", "alpha_out", "issuance", "alpha_burned", "tao_reservoir", "alpha_reservoir"):
            if subnet[name] < 0:
                raise ValueError(f"Negative {name}")
        if not 0 <= subnet["miner_burned"] <= 1:
            raise ValueError("Invalid miner burn fraction")
