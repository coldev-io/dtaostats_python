#!/bin/bash
# FF build: fast runs on golden2 at horizons 7200,50400,201600, one queue per CPU, one run per core at a time.
# Each run: /root/out/p2-ff-<tag>-k<k>-<scenario>.json (p2ref.py format) and .log.
# Usage: ffmeasure.sh <repo> <tag> "<cpu>:<k>:<scenario> <k>:<scenario> ..." ["<cpu>:..." ...]
REPO=$1
TAG=$2
shift 2
for queue in "$@"; do
  cpu=${queue%%:*}
  jobs=${queue#*:}
  (for job in $jobs; do
     k=${job%%:*}
     s=${job#*:}
     taskset -c "$cpu" nice -n 5 unshare -n python3 -I -B /root/p2/tools/p2ref.py "$REPO" "$s" 7200,50400,201600 \
       "/root/out/p2-ff-$TAG-k$k-$s.json" "$k" > "/root/out/p2-ff-$TAG-k$k-$s.log" 2>&1
   done) &
done
wait
echo "ALL DONE $(date -u +%TZ)"
