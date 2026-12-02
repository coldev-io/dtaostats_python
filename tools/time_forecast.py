"""Time one public forecast per scenario on the captured parent at 9,631,888."""

import argparse
import json
from pathlib import Path
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import tests  # R-NET hook, also used by the local replay suite
from dtaostats.chain.forecast import SCENARIOS, forecast


def golden2():
    """p2-golden2-README.md:4-13, UGE summary:2-13. Select only the parent evidence."""
    fixtures = ROOT / "tests" / "fixtures"
    def read(name):
        return json.loads((fixtures / name).read_bytes())
    height = "9631888"
    return read("p2-golden2-pair-9631888-decoded.json")["blocks"][height] | {
        "addon": read("p2-golden2-addon-summary.json")["blocks"][height],
        "escrow": read("p2-golden2-escrow-9631888-summary.json"),
        "uge": read("p2-golden2-uge-9631888-summary.json"),
    }


def main():
    """C0060 §3-4. Exclude fixture I/O and JSON reporting from the forecast wall time."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=SCENARIOS)
    selected = parser.parse_args().scenario
    snapshot = golden2()
    for scenario in ((selected,) if selected else SCENARIOS):
        start = perf_counter()
        result = forecast(snapshot, scenario, (7200,))
        seconds = perf_counter() - start
        print(json.dumps(dict(scenario=scenario, block=result["meta"]["sim_block"], blocks=7200,
                              rows=len(result["rows"]), seconds=round(seconds,3),
                              totals=result.get("totals", {}))), flush=True)


if __name__ == "__main__":
    main()
