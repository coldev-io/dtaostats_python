#!/bin/sh
# FF r2: step audit counters on the loop's real parent, one scenario per vCPU, k = 360 1800 7200 in turn.
# Usage: sh ffaudit2.sh <scenario> <cpu>
sc=$1
c=$2
cd /root/p2/ff || exit 1
for k in 360 1800 7200; do
    taskset -c "$c" nice -n 5 unshare -n python3 -I -B tools/ff/ffaudit2.py /root/p2/ff "$sc" 7200,50400,201600 "$k" \
        "/root/out/p2-ff-real/r2-audit-k$k-$sc.json"
done
