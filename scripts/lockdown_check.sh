#!/bin/sh
# Run the backend image in a network namespace whose firewall lets out only the node's
# IP:port, record every packet from before the start, and report each TCP connection
# attempt, any UDP (DNS) packets and the firewall's drop counter. Needs root, docker,
# iptables, nsenter and tcpdump on the host, and the image built (docker compose build).
#
#   sudo scripts/lockdown_check.sh ws://host.docker.internal:9944 [blocks]
#   sudo scripts/lockdown_check.sh wss://archive.chain.opentensor.ai:443 10
#
# host.docker.internal is the docker host (the node must listen on 0.0.0.0). Any other
# name is resolved here, on the host, and pinned in the container's /etc/hosts, so the
# container needs no DNS.
set -eu
URL=${1:?usage: lockdown_check.sh NODE_URL [BLOCKS]}
BLOCKS=${2:-10}
IMAGE=${DTAOSTATS_IMAGE:-dtaostats-python:local}
HOSTPORT=$(echo "$URL" | sed -E 's#^[a-z]+://([^/@]*@)?([^/]+).*#\2#')
HOST=${HOSTPORT%:*}
PORT=${HOSTPORT##*:}
if [ "$HOST" = host.docker.internal ]; then
    IP=$(docker network inspect bridge -f '{{(index .IPAM.Config 0).Gateway}}')
else
    IP=$(getent ahostsv4 "$HOST" | awk 'NR==1 {print $1}')
fi
WORK=$(mktemp -d)
chmod 777 "$WORK"
NS=dtaostats-lock-ns-$$
RUN=dtaostats-lock-$$
cleanup() { docker rm -f "$RUN" "$NS" >/dev/null 2>&1 || true; kill "$DUMP" 2>/dev/null || true; }
trap cleanup EXIT
echo "node $HOST:$PORT -> $IP:$PORT; output and capture in $WORK"

docker run -d --name "$NS" --add-host "$HOST:$IP" --entrypoint sleep "$IMAGE" infinity >/dev/null
PID=$(docker inspect -f '{{.State.Pid}}' "$NS")
nsenter -t "$PID" -n sh -c "
  iptables -A OUTPUT -o lo -j ACCEPT
  iptables -A OUTPUT -m state --state ESTABLISHED,RELATED -j ACCEPT
  iptables -A OUTPUT -d $IP -p tcp --dport $PORT -j ACCEPT
  iptables -A OUTPUT -j DROP
  ip6tables -P OUTPUT DROP 2>/dev/null || true"
nsenter -t "$PID" -n tcpdump -i any -n -U -w "$WORK/capture.pcap" 2>/dev/null &
DUMP=$!
sleep 1
docker run -d --name "$RUN" --network "container:$NS" --user "$(id -u):$(id -g)" \
    -e DTAOSTATS_URL="$URL" -v "$WORK:/out" "$IMAGE" >/dev/null
until [ "$(docker logs "$RUN" 2>&1 | grep -c 'done in')" -ge "$BLOCKS" ]; do
    if [ "$(docker inspect -f '{{.State.Running}}' "$RUN")" != true ]; then
        docker logs "$RUN"; exit 1
    fi
    sleep 5
done
docker logs "$RUN" 2>&1 | grep -E 'done in|WARN|ERROR'
kill "$DUMP"; sleep 1
echo "--- firewall (the DROP line counts everything else the container tried to send):"
nsenter -t "$PID" -n iptables -L OUTPUT -n -v
echo "--- every TCP connection attempt (SYN) from the start:"
tcpdump -r "$WORK/capture.pcap" -n 'tcp[tcpflags] & tcp-syn != 0 and tcp[tcpflags] & tcp-ack == 0' 2>/dev/null
echo "--- UDP packets (DNS etc.): $(tcpdump -r "$WORK/capture.pcap" -n udp 2>/dev/null | wc -l)"
