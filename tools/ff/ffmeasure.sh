#!/bin/bash
# FF build: fast runs on golden2 at horizons 7200,50400,201600, one queue per CPU, one run per core at a time.
# Each run: <out dir>/p2-ff-<tag>-k<k>-<scenario>.json (p2ref.py format) and .log.
# p2ref.py is NOT in this repository: it is the earlier table's runner (run_scenario on the decoded fixture's captured
# inputs with the add-on's pot balances, see ffparentdiff.py); ffloop.py runs the loop's parent instead. Pass its path.
# Usage: ffmeasure.sh <repo> <tag> <path to p2ref.py> <out dir> "<cpu>:<k>:<scenario> <k>:<scenario> ..." ["<cpu>:..." ...]
REPO=$1
TAG=$2
REF=$3
OUT=$4
[ -f "$REF" ] && [ -d "$OUT" ] || { echo "usage: ffmeasure.sh <repo> <tag> <path to p2ref.py> <out dir> <queue> ..." >&2; exit 2; }
shift 4
for queue in "$@"; do
  cpu=${queue%%:*}
  jobs=${queue#*:}
  (for job in $jobs; do
     k=${job%%:*}
     s=${job#*:}
     taskset -c "$cpu" nice -n 5 unshare -n python3 -I -B "$REF" "$REPO" "$s" 7200,50400,201600 \
       "$OUT/p2-ff-$TAG-k$k-$s.json" "$k" > "$OUT/p2-ff-$TAG-k$k-$s.log" 2>&1
   done) &
done
wait
echo "ALL DONE $(date -u +%TZ)"
