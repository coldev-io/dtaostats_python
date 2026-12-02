"""The stack smoke's check (docker-compose.yml, profile smoke). Standard library only.

It runs on the smoke network (no way out) after backend-smoke wrote its two files from node-standin's golden-2
answers, and asks web-smoke (P1's image, those files at /srv/data) for /healthz, /dtaostats.json and
/dtaostats.csv. It passes when:
- /healthz answers 200;
- both files answer 200 from the mounted folder (X-Data-Source: folder), not from P1's bundled sample;
- the CSV is byte-equal to the golden pin;
- the JSON is byte-equal to the golden pin once the three values a real run takes from its clocks (`time`,
  `meta.http_seconds`, `meta.wall_seconds`) are set to the golden run's (fakes.GOLDEN_CLOCK). The file must
  re-serialize to itself first (json.dumps as the writer does), so no other byte can hide in the swap; and the
  served wall_seconds must be at least the golden run's 16 s of pacing.

    python -m tests.stack_smoke http://web-smoke:8080      exit 0 = pass, 1 = fail
"""

import hashlib
import json
import sys
import urllib.request

from .fakes import GOLDEN_CLOCK, GOLDEN_CSV_SHA256, GOLDEN_JSON_SHA256

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # web-smoke itself, never a proxy


def get(base, path):
    """(status, X-Data-Source, body) of one GET."""
    with OPENER.open(base + path, timeout=10) as answer:
        return answer.status, answer.headers.get("X-Data-Source"), answer.read()


def sha12(data):
    return hashlib.sha256(data).hexdigest()[:12]


def golden_clock(served):
    """(the served JSON with its clock values set to the golden run's, the served clock values); (None, None) if
    the file does not re-serialize to itself."""
    doc = json.loads(served)
    if json.dumps(doc, allow_nan=False).encode() != served:
        return None, None
    clock = {"time": doc["time"], "http_seconds": doc["meta"]["http_seconds"],
             "wall_seconds": doc["meta"]["wall_seconds"]}
    doc["time"] = GOLDEN_CLOCK["time"]
    doc["meta"]["http_seconds"] = GOLDEN_CLOCK["http_seconds"]
    doc["meta"]["wall_seconds"] = GOLDEN_CLOCK["wall_seconds"]
    return json.dumps(doc, allow_nan=False).encode(), clock


def check(health, json_answer, csv_answer):
    """[(name, ok, detail)] for the three answers, each (status, X-Data-Source, body)."""
    results = [("healthz", health[0] == 200, f"status {health[0]} body {health[2][:16]!r}")]
    for name, (status, source, body) in (("dtaostats.json", json_answer), ("dtaostats.csv", csv_answer)):
        results.append((f"{name} from the folder", (status, source) == (200, "folder"),
                        f"status {status} X-Data-Source {source} {len(body):,} B sha12 {sha12(body)}"))
    pinned, clock = golden_clock(json_answer[2])
    json_ok = pinned is not None and hashlib.sha256(pinned).hexdigest() == GOLDEN_JSON_SHA256
    results.append(("dtaostats.json = pin with the golden clock", json_ok,
                    f"sha12 {sha12(pinned) if pinned else 'no re-serialization'} pin {GOLDEN_JSON_SHA256[:12]}"))
    paced = pinned is not None and clock["wall_seconds"] >= GOLDEN_CLOCK["wall_seconds"]
    results.append(("the run's own clock", paced, f"served {clock}" if pinned else "not read"))
    csv_ok = hashlib.sha256(csv_answer[2]).hexdigest() == GOLDEN_CSV_SHA256
    results.append(("dtaostats.csv = pin", csv_ok, f"sha12 {sha12(csv_answer[2])} pin {GOLDEN_CSV_SHA256[:12]}"))
    return results


def main(argv):
    base = argv[1].rstrip("/")
    results = check(get(base, "/healthz"), get(base, "/dtaostats.json"), get(base, "/dtaostats.csv"))
    for name, ok, detail in results:
        print(f"{'ok  ' if ok else 'FAIL'} {name}: {detail}")
    passed = all(ok for _, ok, _ in results)
    print("SMOKE PASS" if passed else "SMOKE FAIL")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
