#!/usr/bin/env bash
set -eo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
test -z "$(ss -H -ltn '( sport = :8765 )')"
if pgrep -f '^python3 -u tools/run_lab_empty0_once.py' >/dev/null; then
  echo 'A direct patrol is already running.' >&2
  exit 1
fi

source /opt/ros/humble/setup.bash
export RMW_IMPLEMENTATION=rmw_cyclonedds_cpp
export CYCLONEDDS_URI="$HOME/slam_config/cyclonedds_go2_B2_ws/cyclonedds.xml"

run_dir="$PWD/logs/$(date '+%Y%m%dT%H%M%S')-full-lap"
mkdir -p -- "$run_dir"
start=$(date '+%Y-%m-%d %H:%M:%S')
printf 'CAPTURE_DIR=%s\nCAPTURE_START=%s\n' "$run_dir" "$(date -Is)"

ros2 bag record -o "$run_dir/bag" \
  /collision_clouds /pre_collision_clouds /global_map \
  /unitree/slam_relocation/points /unitree/slam_relocation/odom \
  /slam_info /slam_key_info >"$run_dir/recorder.log" 2>&1 &
bag_pid=$!

stop_bag() {
  if kill -0 "$bag_pid" 2>/dev/null; then
    kill -INT "$bag_pid" 2>/dev/null || true
    wait "$bag_pid" || true
  fi
}
trap stop_bag EXIT

required_topics=(/pre_collision_clouds /global_map /slam_info /slam_key_info)
recorder_ready() {
  for topic in "${required_topics[@]}"; do
    grep -aqF "Subscribed to topic '$topic'" "$run_dir/recorder.log" || return 1
  done
}
for attempt in {1..35}; do
  kill -0 "$bag_pid" 2>/dev/null || break
  if recorder_ready; then break; fi
  sleep .2
done
grep -aE 'Subscribed to topic|WARN' "$run_dir/recorder.log" | tail -14 || true
if ! recorder_ready; then
  echo 'Capture did not subscribe to all required topics. Patrol was not started.' >&2
  exit 1
fi

set +e
PYTHONPATH="$PWD" python3 -u tools/run_lab_empty0_once.py --full-lap-trial 2>&1 | tee "$run_dir/patrol.log"
code=${PIPESTATUS[0]}
sleep 1
stop_bag
journalctl -u unitree_slam.service --since "$start" --no-pager -o short-iso >"$run_dir/unitree_slam.log"
ros2 bag info "$run_dir/bag" >"$run_dir/bag-info.txt" 2>&1
cat "$run_dir/bag-info.txt"
printf 'PATROL_EXIT=%s CAPTURE_DIR=%s\n' "$code" "$run_dir"
exit "$code"
