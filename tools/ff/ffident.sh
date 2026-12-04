#!/bin/bash
# FF build: k = 1 byte identity of run_scenario output, the p2-pr4 tree (read only, imported with -B) against
# this tree with and without step_k=1. One background chain per CPU; each run writes <out dir>/p2-ff-ident-*.json.
# Usage: ffident.sh <old repo> <new repo> <out dir>
OLD=$1
NEW=$2
OUT=$3
[ -n "$OUT" ] || { echo "usage: ffident.sh <old repo> <new repo> <out dir>" >&2; exit 2; }
T=$NEW/tools/ff/ffident.py
run() { taskset -c "$1" nice -n 5 unshare -n python3 -I -B "$T" "$2" "$3" "$4" "$5" "$OUT/p2-ff-ident-$6.json"; }
(run 18 "$OLD" root 7200 plain old-root-7200; run 18 "$NEW" root 7200 k1 new-root-7200-k1) > "$OUT/p2-ff-ident-cpu18.log" 2>&1 &
(run 19 "$OLD" root_miner 7200 plain old-root_miner-7200; run 19 "$NEW" root_miner 7200 k1 new-root_miner-7200-k1) > "$OUT/p2-ff-ident-cpu19.log" 2>&1 &
(run 20 "$OLD" none 7200 plain old-none-7200; run 20 "$NEW" none 7200 k1 new-none-7200-k1) > "$OUT/p2-ff-ident-cpu20.log" 2>&1 &
(for s in none root root_miner; do
   run 21 "$OLD" $s 720 plain old-$s-720
   run 21 "$NEW" $s 720 plain new-$s-720-plain
   run 21 "$NEW" $s 720 k1 new-$s-720-k1
 done) > "$OUT/p2-ff-ident-cpu21.log" 2>&1 &
wait
