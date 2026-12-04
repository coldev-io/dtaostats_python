"""Cross-benchmark harness (owner's 12-02 ask: "benchmark against each other... who is wrong?").

Aligns two dtaostats documents by subnet and reports, per shared field, the max/mean relative diff
and where they disagree. The authoritative reference is the chain itself (`python -m dtaostats verify`
is 0 rao on the recorded coinbase items); this compares the *document* fields any P2/P3 emits.

Usage:
  python scripts/benchmark.py ours.json other.json          # two output documents
  python scripts/benchmark.py ours.json --dtaostats-io      # vs the live dtaostats.io JSON
"""
import sys, json, urllib.request

# dtaostats.io legacy key -> our key (subset we both carry)
SHARED = {"price": "price", "trading_price": "trading_price", "tao_in": "tao_in",
          "alpha_in": "alpha_in", "alpha_out": "alpha_out", "root_prop": "root_prop",
          "yield_4wpct": "yield_4wpct"}


def load(path):
    if path == "--dtaostats-io":
        with urllib.request.urlopen("https://dtaostats.io/dtaostats.json", timeout=60) as r:
            return json.loads(r.read()), "dtaostats.io"
    return json.load(open(path)), path


def subnets(doc):
    return {int(k[2:]): v for k, v in doc.items() if k.startswith("sn")}


def main():
    ours, _ = load(sys.argv[1])
    other, name = load(sys.argv[2])
    a, b = subnets(ours), subnets(other)
    common = sorted(set(a) & set(b))
    print(f"ours block {ours.get('block')} vs {name} block {other.get('block')}: {len(common)} shared subnets\n")
    print("%-14s %-8s %-14s %-14s %-10s" % ("field", "n", "max |rel|", "mean |rel|", "worst sn"))
    for ok, tk in SHARED.items():
        diffs = []
        for nu in common:
            ov, tv = b[nu].get(ok), a[nu].get(tk)
            if ov in (None, 0) or tv is None:
                continue
            diffs.append((abs(tv - ov) / abs(ov), nu))
        if not diffs:
            print("%-14s %-8s (no comparable values)" % (tk, 0)); continue
        mx = max(diffs); mean = sum(d for d, _ in diffs) / len(diffs)
        print("%-14s %-8d %-14.3e %-14.3e sn%d" % (tk, len(diffs), mx[0], mean, mx[1]))
    only_ours = [k for k in next(iter(a.values()))] if a else []
    only_other = set(next(iter(b.values()))) - set(only_ours) if b else set()
    print(f"\nfields only in ours (runtime-aware, current dtaostats lacks): "
          f"{sorted(set(only_ours) - set(next(iter(b.values()))))}")


if __name__ == "__main__":
    main()
