"""Compare a Python aggregate replay with a saved full-runtime final state."""

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dtaostats.model import price, simulate
from dtaostats.snapshot import validate


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--final", type=Path, required=True)
    args = parser.parse_args()
    initial, expected = json.loads(args.snapshot.read_text()), json.loads(args.final.read_text())
    validate(initial)
    blocks = expected["source"]["block"] - initial["source"]["block"]
    if blocks <= 0:
        parser.error("The final state must follow the initial block")
    predicted, _ = simulate(initial, blocks, 1)
    by_id = {s["netuid"]: s for s in expected["subnets"]}
    errors = []
    for s in predicted["subnets"]:
        actual = by_id[s["netuid"]]
        row = {"netuid": s["netuid"]}
        for field in ("tao", "alpha_in", "issuance", "moving_price"):
            delta = s[field] - actual[field]
            row[field + "_absolute_error"] = delta
            row[field + "_relative_error"] = delta / actual[field] if actual[field] else None
        row["price_relative_error"] = price(s) / price(actual) - 1 if price(actual) else None
        errors.append(row)
    print(json.dumps({"blocks": blocks, "max_price_relative_error": max(abs(r["price_relative_error"] or 0) for r in errors), "subnets": errors}, indent=2))


if __name__ == "__main__":
    main()
