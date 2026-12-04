# FF build: the loop's parent (adapter.parent of the run's snapshot from the recorded golden-2 answers, tests/fakes.FakeNode
# = what tests/golden_node.py serves) against the decoded fixture block (p2-golden2-pair-9631888-decoded.json), key by
# key: every differing field with counts. Also the run inputs the earlier table (p2ref.py) used that the loop does not.
# Usage: python3 -I -B ffparentdiff.py <repo> <out.json>
import collections
import json
import sys

repo, out = sys.argv[1], sys.argv[2]
sys.path.insert(0, repo)
from dtaostats import reads  # noqa: E402
from dtaostats.chain.capture import captured_inputs  # noqa: E402
from dtaostats.forecast import adapter  # noqa: E402
from dtaostats.rpc import Client  # noqa: E402
from tests.fakes import FIXTURES, GOLDEN_SPACING, SELFCHECK_NETUID, FakeClock, FakeNode  # noqa: E402
from tests.test_closure import load_pair  # noqa: E402

node, clock = FakeNode(), FakeClock()
client = Client("http://node.invalid", spacing=GOLDEN_SPACING, post=node, clock=clock, sleep=clock.sleep)
loop = adapter.parent(reads.snapshot(reads.fetch(client, node.head, (), SELFCHECK_NETUID)))
decoded = json.loads((FIXTURES / "p2-golden2-pair-9631888-decoded.json").read_text())["blocks"]["9631888"]


def diff(a, b):
    """(only in a, only in b, differing values) over two flat dicts."""
    return (sorted(set(a) - set(b)), sorted(set(b) - set(a)),
            sorted(k for k in set(a) & set(b) if a[k] != b[k]))


record = {"top_level": dict(zip(("only_loop", "only_decoded", "differ"), diff(
    {k: None for k in loop}, {k: None for k in decoded})))}
record["top_level"]["differ"] = sorted(k for k in set(loop) & set(decoded)
                                       if k not in ("globals", "subnets") and loop[k] != decoded[k])
g = diff(loop["globals"], decoded["globals"])
record["globals"] = dict(only_loop=g[0], only_decoded=g[1], differ=g[2])
only_loop, only_decoded, differ = collections.Counter(), collections.Counter(), collections.Counter()
values = collections.defaultdict(collections.Counter)
record["subnet_sets"] = dict(only_loop=sorted(set(loop["subnets"]) - set(decoded["subnets"]), key=int),
                             only_decoded=sorted(set(decoded["subnets"]) - set(loop["subnets"]), key=int))
for n in set(loop["subnets"]) & set(decoded["subnets"]):
    a, b = loop["subnets"][n], decoded["subnets"][n]
    x, y, z = diff(a, b)
    only_loop.update(x)
    only_decoded.update(y)
    differ.update(z)
    for k in x:
        values[k][json.dumps(a[k], sort_keys=True)] += 1
record["subnet_fields"] = dict(subnets_compared=len(set(loop["subnets"]) & set(decoded["subnets"])),
                               only_loop=dict(only_loop), only_decoded=dict(only_decoded), differ=dict(differ),
                               only_loop_values={k: dict(v) for k, v in values.items()})
record["null_consensus"] = sorted(int(n) for n, r in loop["subnets"].items()
                                  if r.get("SubtensorModule.SubnetEpochConsensus") == "Null")
record["uge"] = {k: v for k, v in loop.get("uge", {}).items() if k != "entries"} | {
    "entries": len(loop.get("uge", {}).get("entries", []))}
# The earlier table (p2ref.py) ran run_scenario on captured_inputs(decoded, add-on)["parent"] with the add-on's pot
# balances; the loop runs forecast() on this parent, without an add-on: pots from SubnetTAO, no add-on facts.
p, _, addon, _ = load_pair("golden2")
ref = captured_inputs(p, addon)["parent"]
pal = sum(1 for n, r in ref["subnets"].items() if r.get("Swap.PalSwapInitialized") != loop["subnets"][n].get(
    "Swap.PalSwapInitialized"))
pots = addon["pot_free_rao"]
record["vs_earlier_table_inputs"] = dict(
    p2ref_parent_has_PalSwapInitialized_from_addon=pal,
    p2ref_pot_free_from_addon=len(pots),
    loop_pot_free="forecast() without add-on: chain/forecast._opening uses max(500, SubnetTAO) per subnet",
    pot_free_differs_from_SubnetTAO=sum(1 for n, v in pots.items()
                                        if v != max(500, loop["subnets"][n]["SubtensorModule.SubnetTAO"])))
with open(out, "w") as f:
    json.dump(record, f, sort_keys=True, indent=1)
print(json.dumps(record, sort_keys=True))
