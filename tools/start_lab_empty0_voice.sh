#!/usr/bin/env bash
# On the Linux demo host, start the prepared PC2 body and the voice listener.
set -euo pipefail
cd -- "$(dirname -- "$0")/.."

address=192.168.124.162
port=8765
if [[ "$(hostname)" != unitree-a2-pc2 ]]; then
    ssh -n -o BatchMode=yes -o ConnectTimeout=6 "unitree@$address" \
        'cd ~/lhm/A2-dog-lab-empty0-voice && bash tools/start_lab_empty0_voice.sh'
    mkdir -p logs
    exec bash tools/start_demo.sh --host "$address" --port "$port" --video relay
fi

topology="$HOME/dist/files/topoSingle/lab_empty0/data.json"
pcd="$HOME/lab_empty.pcd"
test -s "$topology" && test -s "$pcd"
if [[ -n "$(ss -H -ltn '( sport = :8765 )')" ]]; then
    echo '8765 is already in use. Existing body service was left running.' >&2
    exit 1
fi

mkdir -p logs
log=logs/body-lab-empty0-voice.log
nohup bash tools/run_body.sh --host "$address" --port "$port" \
    --topology "$topology" --pcd "$pcd" --nav-mode 0 \
    --nav-speed 0.30 --max-speed 0.30 --patrol-edge-limit 1.00 \
    </dev/null >>"$log" 2>&1 &
body_pid=$!
for attempt in {1..25}; do
    if [[ "$(ss -H -ltnp '( sport = :8765 )')" == *"pid=$body_pid,"* ]]; then
        echo "lab_empty0 body ready (PID $body_pid)."
        exit 0
    fi
    kill -0 "$body_pid" 2>/dev/null || break
    sleep .2
done
tail -20 "$log" >&2
exit 1
