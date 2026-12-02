"""The stack smoke's check (docker-compose.yml, profile smoke). Standard library only.

It runs on the smoke network (no way out) after backend-smoke wrote its two files from node-standin's golden-2
answers, and asks web-smoke (the frontend's image, those files at /srv/data) for /healthz, /dtaostats.json and
/dtaostats.csv. It passes when:
- /healthz answers 200;
- both files answer 200 from the mounted folder (X-Data-Source: folder), not from the frontend's bundled sample;
- the CSV is byte-equal to the golden pin;
- the JSON is byte-equal to the golden pin once the three values a real run takes from its clocks (`time`,
  `meta.http_seconds`, `meta.wall_seconds`) are set to the golden run's (fakes.GOLDEN_CLOCK). The file must
  re-serialize to itself first (json.dumps as the writer does, so no NaN or Infinity), so no other byte can hide
  in the swap;
- the three served values are a real run's: each a finite float (the writer's type: not an int, a bool, null, a
  string or a container), the write time after the golden run's (fakes.WRITE_TIME) and not after the smoke's own
  clock, 16 <= wall_seconds <= 600 (the golden run's pacing; the smoke's timeout) and 0 <= http_seconds <=
  wall_seconds.
A malformed or missing value is a FAIL line, never a traceback.

    python -m tests.stack_smoke http://web-smoke:8080      exit 0 = pass, 1 = fail
"""

import hashlib
import json
import math
import sys
import time
import urllib.request

from .fakes import GOLDEN_CLOCK, GOLDEN_CSV_SHA256, GOLDEN_JSON_SHA256, WRITE_TIME

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # web-smoke itself, never a proxy
WALL_SECONDS = (GOLDEN_CLOCK["wall_seconds"], 600.0)  # at least the golden run's pacing, at most the smoke's timeout


def get(base, path):
    """(status, X-Data-Source, body) of one GET."""
    with OPENER.open(base + path, timeout=10) as answer:
        return answer.status, answer.headers.get("X-Data-Source"), answer.read()


def sha12(data):
    return hashlib.sha256(data).hexdigest()[:12]


def golden_clock(served):
    """(the served JSON with its clock values set to the golden run's, the served clock values); (None, None) if
    it is not the writer's JSON: not JSON, not re-serializing to itself, or without the three clock keys."""
    try:
        doc = json.loads(served)
        if json.dumps(doc, allow_nan=False).encode() != served:
            return None, None
    except (ValueError, RecursionError):  # not JSON, or NaN / Infinity, which the writer never writes
        return None, None
    meta = doc.get("meta") if isinstance(doc, dict) else None
    if not isinstance(meta, dict) or "time" not in doc or not {"http_seconds", "wall_seconds"} <= meta.keys():
        return None, None
    clock = {"time": doc["time"], "http_seconds": meta["http_seconds"], "wall_seconds": meta["wall_seconds"]}
    doc["time"] = GOLDEN_CLOCK["time"]
    meta["http_seconds"] = GOLDEN_CLOCK["http_seconds"]
    meta["wall_seconds"] = GOLDEN_CLOCK["wall_seconds"]
    return json.dumps(doc, allow_nan=False).encode(), clock


def clock_faults(clock, now):
    """What is wrong with the served clock values; [] when they are a real run's. now: the smoke's own clock."""
    faults = [f"{key} {repr(value)[:40]} is not a finite float" for key, value in clock.items()
              if type(value) is not float or not math.isfinite(value)]
    if faults:
        return faults
    if not WRITE_TIME < clock["time"] <= now:
        faults.append(f"time {clock['time']} is not in ({WRITE_TIME}, the smoke's clock {now:.3f}]")
    if not WALL_SECONDS[0] <= clock["wall_seconds"] <= WALL_SECONDS[1]:
        faults.append(f"wall_seconds {clock['wall_seconds']} is not in [{WALL_SECONDS[0]}, {WALL_SECONDS[1]}]")
    if not 0 <= clock["http_seconds"] <= clock["wall_seconds"]:
        faults.append(f"http_seconds {clock['http_seconds']} is not in [0, wall_seconds]")
    return faults


def check(health, json_answer, csv_answer, now=None):
    """[(name, ok, detail)] for the three answers, each (status, X-Data-Source, body). now: the smoke's own clock
    (time.time() when not given)."""
    results = [("healthz", health[0] == 200, f"status {health[0]} body {health[2][:16]!r}")]
    for name, (status, source, body) in (("dtaostats.json", json_answer), ("dtaostats.csv", csv_answer)):
        results.append((f"{name} from the folder", (status, source) == (200, "folder"),
                        f"status {status} X-Data-Source {source} {len(body):,} B sha12 {sha12(body)}"))
    pinned, clock = golden_clock(json_answer[2])
    json_ok = pinned is not None and hashlib.sha256(pinned).hexdigest() == GOLDEN_JSON_SHA256
    served = sha12(pinned) if pinned is not None else "none (not the writer's JSON)"
    results.append(("dtaostats.json = pin with the golden clock", json_ok,
                    f"sha12 {served} pin {GOLDEN_JSON_SHA256[:12]}"))
    faults = clock_faults(clock, time.time() if now is None else now) if pinned is not None else ["not read"]
    results.append(("the run's own clock", not faults, "; ".join(faults) or f"served {clock}"))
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
