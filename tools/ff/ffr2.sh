#!/bin/sh
# FF r2: stepped runs on the loop's real parent, one scenario per vCPU, k = 360 1800 7200 in turn.
# Usage: sh ffr2.sh <scenario> <cpu>
sc=$1
c=$2
cd /root/p2/ff || exit 1
for k in 360 1800 7200; do
    taskset -c "$c" nice -n 5 unshare -n python3 -I -B tools/ff/ffloop.py /root/p2/ff "$sc" 7200,50400,201600 \
        "/root/out/p2-ff-real/r2-k$k-$sc.json" "$k"
done
