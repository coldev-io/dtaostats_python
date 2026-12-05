"""Write the storage-schema fixture for one runtime spec, or compare two specs.

    python scripts/storage_schema.py --block 9638800 > tests/fixtures/storage_schema_v498.json
    python scripts/storage_schema.py --block 9638794 --compare 9638800

Reads the runtime metadata at a block from an archive node and keeps, for every
storage item in dtaostats/storage.py, its hashers, modifier and SCALE default (the
fixture tests/test_storage_schema.py checks). --compare also resolves each value
type and prints every item whose hashers, default, modifier or type differ between
the two blocks' runtimes.

Needs scalecodec (pip install scalecodec) to decode the metadata. The backend
itself does not use it.
"""
import argparse
import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from dtaostats import storage as st  # noqa: E402
from dtaostats.rpc import RpcClient  # noqa: E402

# standard FRAME items outside the pallets the fixture covers
SKIP = {"Timestamp.Now", "System.LastRuntimeUpgrade"}


def our_items() -> list[str]:
    items = [*st.GLOBALS.values(), *st.SUBNET_MAPS.values(), *st.DOUBLE_MAPS.values(),
             st.TOTAL_HOTKEY_ALPHA, st.DELEGATES, st.ALPHA_V2, st.TOTAL_HOTKEY_SHARES_V2,
             st.KEYS, st.OWNER, st.AUTO_STAKE_DESTINATION]
    return sorted({f"{i.pallet}.{i.name}" for i in items} - SKIP)


async def fetch_metadata(url: str, block: int) -> tuple[str, int]:
    async with RpcClient(url) as rpc:
        block_hash = await rpc.call("chain_getBlockHash", [block])
        meta = await rpc.call("state_getMetadata", [block_hash])
        spec = (await rpc.call("state_getRuntimeVersion", [block_hash]))["specVersion"]
    return meta, spec


def _default_hex(value) -> str:
    # scalecodec returns Bytes as a str when they happen to be valid UTF-8
    if isinstance(value, str) and value.startswith("0x"):
        return value
    return "0x" + (value.encode() if isinstance(value, str) else bytes(value)).hex()


def _type_name(types: dict, tid: int, depth: int = 0) -> str:
    """A spec-independent description of a type (type ids differ between specs)."""
    t = types[tid]
    path = "::".join(t.get("path") or [])
    d = t["def"]
    kind, body = next(iter(d.items()))
    params = [p["type"] for p in t.get("params") or [] if p.get("type") is not None]
    if depth > 4:
        return path or kind
    if kind == "primitive":
        return body
    if kind == "compact":
        return f"Compact<{_type_name(types, body['type'], depth + 1)}>"
    if kind == "sequence":
        return f"Vec<{_type_name(types, body['type'], depth + 1)}>"
    if kind == "array":
        return f"[{_type_name(types, body['type'], depth + 1)}; {body['len']}]"
    if kind == "tuple":
        return "(" + ", ".join(_type_name(types, x, depth + 1) for x in body) + ")"
    if kind == "composite":
        fields = ", ".join(f"{f.get('name') or ''}:{_type_name(types, f['type'], depth + 1)}"
                           for f in body["fields"])
        return f"{path}{{{fields}}}"
    if kind == "variant":
        if path == "Option" and params:
            return f"Option<{_type_name(types, params[0], depth + 1)}>"
        return f"{path}[{','.join(v['name'] for v in body['variants'])}]"
    return f"{path or kind}"


def extract(meta_hex: str) -> dict:
    from scalecodec.base import RuntimeConfiguration, ScaleBytes
    from scalecodec.type_registry import load_type_registry_preset
    rc = RuntimeConfiguration()
    rc.update_type_registry(load_type_registry_preset("core"))
    md = rc.create_scale_object("MetadataVersioned", data=ScaleBytes(meta_hex))
    md.decode()
    v14 = md.value[1]["V14"]
    types = {t["id"]: t["type"] for t in v14["types"]["types"]}
    out = {}
    for pallet in v14["pallets"]:
        for e in (pallet.get("storage") or {}).get("entries", []):
            name = f"{pallet['name']}.{e['name']}"
            if "Plain" in e["type"]:
                hashers, value = [], e["type"]["Plain"]
            else:
                hashers, value = e["type"]["Map"]["hashers"], e["type"]["Map"]["value"]
            out[name] = {"default": _default_hex(e["default"]), "hashers": hashers,
                         "modifier": e["modifier"], "type": _type_name(types, value)}
    return out


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--block", type=int, required=True)
    p.add_argument("--compare", type=int, metavar="BLOCK2",
                   help="print the differences between the runtimes at --block and BLOCK2")
    p.add_argument("--url", default=os.environ.get("DTAOSTATS_ARCHIVE_URL", "ws://127.0.0.1:9944"),
                   help="archive node (env DTAOSTATS_ARCHIVE_URL; default ws://127.0.0.1:9944)")
    args = p.parse_args(argv)
    names = our_items()
    meta, spec = asyncio.run(fetch_metadata(args.url, args.block))
    a = extract(meta)
    missing = [n for n in names if n not in a]
    if args.compare is None:
        if missing:
            sys.exit(f"not in the spec {spec} metadata: {missing}")
        fixture = {"note": "Excerpt of the runtime metadata (storage hashers and SCALE defaults) "
                           "for the items dtaostats reads.",
                   "spec_version": spec,
                   "storage": {n: {k: v for k, v in a[n].items() if k != "type"} for n in names}}
        json.dump(fixture, sys.stdout, indent=1, sort_keys=True)
        print()
        return
    meta2, spec2 = asyncio.run(fetch_metadata(args.url, args.compare))
    b = extract(meta2)
    changed = 0
    for n in names:
        if a.get(n) != b.get(n):
            changed += 1
            print(f"{n}:\n  spec {spec}: {a.get(n)}\n  spec {spec2}: {b.get(n)}")
    added = sorted(set(b) - set(a))
    removed = sorted(set(a) - set(b))
    print(f"{len(names)} items read by dtaostats: {changed} differ between spec {spec} "
          f"(block {args.block}) and spec {spec2} (block {args.compare})")
    print(f"storage items added in spec {spec2}: {', '.join(added) or 'none'}")
    print(f"storage items removed in spec {spec2}: {', '.join(removed) or 'none'}")


if __name__ == "__main__":
    main()
