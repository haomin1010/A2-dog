#!/usr/bin/env bash
# Run from either demo copy after manually placing the robot at point 1.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."

if [[ "$(hostname)" != 'unitree-a2-pc2' ]]; then
  ssh -o BatchMode=yes -o ConnectTimeout=6 unitree@192.168.124.162 \
    'bash ~/lhm/A2-dog-test0-demo/tools/run_test0_demo.sh'
  bash tools/start_demo.sh --host 192.168.124.162 --port 8765 --video relay
  exit 0
fi

topology="$HOME/dist/files/topoSingle/test0/data.json"
pcd="$HOME/lab2.pcd"
nav_args=(--topology "$topology" --pcd "$pcd")

python3 - "$topology" "$pcd" <<'PY'
import sys
from body.topology import TopologyPlaces

places = TopologyPlaces(sys.argv[1])
places.verify_pcd(sys.argv[2])
expected = tuple(f"{number}号点" for number in range(1, 12)) + ("1号点",)
if places.patrol_route() != expected:
    sys.exit("test0 的巡航顺序有误")
PY

listener=$(ss -H -ltnp '( sport = :8765 )')
if [[ -n "$listener" ]]; then
  old_pid=$(sed -nE 's/.*pid=([0-9]+),.*/\1/p' <<< "$listener")
  if [[ ! "$old_pid" =~ ^[0-9]+$ ]]; then
    echo '8765 端口已被占用，请先停止原语音执行服务。' >&2
    exit 1
  fi
  old_args=$(tr '\0' ' ' < "/proc/$old_pid/cmdline")
  if [[ "$old_args" != *' -m body.server '* ]] ||
     [[ "$old_args" != *'/topoSingle/from_lab2/data.json '* && "$old_args" != *'/topoSingle/test0/data.json '* ]]; then
    echo '8765 上运行的是其他服务，请先确认再切换。' >&2
    exit 1
  fi
  kill -TERM "$old_pid"
  for attempt in {1..20}; do
    [[ -z "$(ss -H -ltn '( sport = :8765 )')" ]] && break
    sleep .25
  done
  if [[ -n "$(ss -H -ltn '( sport = :8765 )')" ]]; then
    echo '旧语音执行服务仍在退出，请等它结束后重试。' >&2
    exit 1
  fi
fi

python3 tools/nav_cli.py "${nav_args[@]}" localize-node 1
mkdir -p logs
nohup bash tools/run_body.sh --host 192.168.124.162 --max-speed 0.3 --nav-mode 0 \
  "${nav_args[@]}" </dev/null >>logs/body.log 2>&1 &
body_pid=$!
for attempt in {1..20}; do
  if [[ "$(ss -H -ltnp '( sport = :8765 )')" == *"pid=$body_pid,"* ]]; then
    echo 'test0 执行服务已就绪，等待语音服务连接。'
    exit 0
  fi
  kill -0 "$body_pid" 2>/dev/null || break
  sleep .25
done
tail -15 logs/body.log >&2
exit 1
