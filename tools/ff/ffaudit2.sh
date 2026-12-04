#!/bin/sh
# FF r2: step audit counters on the loop's real parent, one scenario per vCPU, k = 360 1800 7200 in turn.
# Usage: sh ffaudit2.sh <scenario> <cpu> <out dir>   (runs the tree this script is in; <out dir> must exist)
sc=$1
c=$2
[ -n "$3" ] || { echo "usage: sh ffaudit2.sh <scenario> <cpu> <out dir>" >&2; exit 2; }
out=$(cd "$3" && pwd) || exit 1
repo=$(cd "$(dirname "$0")/../.." && pwd) || exit 1
cd "$repo" || exit 1
for k in 360 1800 7200; do
    taskset -c "$c" nice -n 5 unshare -n python3 -I -B tools/ff/ffaudit2.py "$repo" "$sc" 7200,50400,201600 "$k" \
        "$out/r2-audit-k$k-$sc.json"
done
